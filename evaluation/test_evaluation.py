"""Офлайн-тесты оценщика EMStudio."""

import copy
import csv
from contextlib import closing, redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


EVALUATION_DIR = Path(__file__).resolve().parent
if str(EVALUATION_DIR) not in sys.path:
    sys.path.insert(0, str(EVALUATION_DIR))

import evaluate
import probe


def make_fragment(fragment_id, quote, *, anchor="plugins-2", title="EMStudio — Раздел"):
    return {
        "fragment_id": fragment_id,
        "local_anchor": anchor,
        "title": title,
        "quote": quote,
        "url": "fixture://doc",
    }


class EvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = json.loads((EVALUATION_DIR / "questions.json").read_bytes())
        cls.baseline = json.loads((EVALUATION_DIR / "baseline.json").read_bytes())
        cls.prompts = probe.questions(cls.dataset)

        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        store = evaluate.KnowledgeStore(evaluate.ROOT / "knowledge", Path(temp.name) / "index.sqlite3")
        with closing(sqlite3.connect(store.db_path)) as db:
            db.row_factory = sqlite3.Row
            cls.fragments = {
                row["fragment_id"]: dict(row)
                for row in db.execute("SELECT fragment_id, local_anchor, title, quote, url FROM fragments")
            }

    @staticmethod
    def source(fragments, fragment_id):
        return dict(fragments[fragment_id])

    def labels_from_gold(self, gold):
        kinds = {}
        for case in self.dataset["cases"]:
            kinds[case["id"]] = case["kind"]
            if "paraphrase" in case:
                kinds[case["id"] + ".p"] = case["kind"]
        return {key: {"gold": value, "kind": kinds[key]} for key, value in gold.items()}

    def test_validate_references_paraphrases_and_exact_section_quote(self):
        labels = evaluate.validate(self.dataset, self.fragments)
        self.assertEqual(set(labels), set(self.prompts))
        self.assertTrue(any("paraphrase" in case for case in self.dataset["cases"]))
        for case in self.dataset["cases"]:
            if "paraphrase" in case:
                base = labels[case["id"]]
                paraphrase = labels[case["id"] + ".p"]
                self.assertEqual(paraphrase["gold"], base["gold"])
                self.assertEqual(paraphrase["reference"], base["reference"])
                self.assertEqual(paraphrase["required"], base["required"])

        duplicate = copy.deepcopy(self.dataset)
        duplicate["cases"][0]["paraphrase"] = duplicate["cases"][0]["question"]
        with self.assertRaisesRegex(ValueError, "Повтор вопроса"):
            evaluate.validate(duplicate, self.fragments)

        empty_paraphrase = copy.deepcopy(self.dataset)
        empty_paraphrase["cases"][0]["paraphrase"] = "   "
        with self.assertRaisesRegex(ValueError, "Длина вопроса"):
            evaluate.validate(empty_paraphrase, self.fragments)

        bad_reference = copy.deepcopy(self.dataset)
        bad_reference["cases"][0]["reference"] = "Нет нужных признаков"
        with self.assertRaisesRegex(ValueError, "критерии не выполнены"):
            evaluate.validate(bad_reference, self.fragments)

        section_fragments = {
            "doc.json:1:1": {
                "local_anchor": "plugins-2",
                "quote": "Настройки → Плагины. Нажмите «Открыть».",
            },
            "doc.json:1:2": {
                "local_anchor": "plugins-2",
                "quote": "Другой абзац того же раздела про плагины.",
            },
        }
        case = {
            "id": "exact-quote",
            "kind": "answerable",
            "question": "Где открыть список плагинов?",
            "anchor": "plugins-2",
            "evidence": "Настройки → Плагины",
            "reference": "Откройте Настройки → Плагины.",
            "required": [["настройки"], ["плагины"]],
        }
        dataset = {"export_date": self.dataset["export_date"], "cases": [case]}
        picked = evaluate.validate(dataset, section_fragments)
        self.assertEqual(picked["exact-quote"]["gold"], "doc.json:1:1")

        section_fragments["doc.json:1:2"]["quote"] = "Настройки → Плагины. Похожий фрагмент."
        with self.assertRaisesRegex(ValueError, "единственный фрагмент"):
            evaluate.validate(dataset, section_fragments)

    def test_score_answer_rejects_sibling_fragment_and_spoofed_quote(self):
        fragments = {
            "doc.json:1:1": make_fragment("doc.json:1:1", "Нажмите «Открыть», чтобы запустить расчёт."),
            "doc.json:1:2": make_fragment("doc.json:1:2", "После расчёта откройте отчёт."),
        }
        case = {
            "gold": "doc.json:1:1",
            "kind": "answerable",
            "required": [["открыть"], ["расчёт"]],
        }
        row = {
            "mode": "help",
            "answer_kind": "excerpt",
            "answer": "Нажмите «Открыть», чтобы запустить расчёт.",
            "sources": [self.source(fragments, "doc.json:1:1")],
        }
        exact = evaluate.score_answer(row, case, fragments)
        self.assertTrue(exact["pass"])
        self.assertEqual(exact["sources"], ["doc.json:1:1"])

        wrong_fragment = copy.deepcopy(row)
        wrong_fragment["sources"] = [self.source(fragments, "doc.json:1:2")]
        self.assertFalse(evaluate.score_answer(wrong_fragment, case, fragments)["pass"])

        spoofed = copy.deepcopy(row)
        spoofed["sources"][0]["quote"] = fragments["doc.json:1:2"]["quote"]
        with self.assertRaisesRegex(ValueError, "Не совпадают"):
            evaluate.score_answer(spoofed, case, fragments)

    def test_search_metrics_top1_top4_mrr_and_refusals(self):
        quotes = {
            1: "Нажмите «Открыть», чтобы запустить расчёт.",
            2: "Отчёт не поддерживается.",
            3: "Другие сведения.",
            4: "Ещё один абзац.",
            5: "Последний абзац.",
        }
        fragments = {
            f"doc.json:1:{number}": make_fragment(f"doc.json:1:{number}", quote)
            for number, quote in quotes.items()
        }
        first = "doc.json:1:1"
        second = "doc.json:1:2"
        labels = {
            "a": {"gold": first, "kind": "answerable", "required": [["открыть"]]},
            "a.p": {"gold": first, "kind": "answerable", "required": [["открыть"]]},
            "b": {"gold": second, "kind": "answerable", "required": [["отчёт"]]},
            "refute": {"gold": second, "kind": "false_premise", "required": [["не поддержив"]]},
            "u": {"gold": None, "kind": "unsupported"},
        }
        prompts = {key: f"Вопрос {key}" for key in labels}

        def search_row(fragment_ids):
            return {
                "candidates": [self.source(fragments, fragment_id) for fragment_id in fragment_ids],
                "retrieval": {"mode": "hybrid", "semantic_status": "ready"},
            }

        rows = {
            "a": search_row([first]),
            "a.p": search_row(["doc.json:1:3", first]),
            "b": search_row(["doc.json:1:3", "doc.json:1:4", "doc.json:1:5", second]),
            "refute": search_row(["doc.json:1:4", second]),
            "u": search_row([]),
        }
        answers = {
            "a": {"mode": "help", "answer_kind": "excerpt", "answer": "Нажмите «Открыть»",
                  "sources": [self.source(fragments, first)]},
            "a.p": {"mode": "help", "answer_kind": "excerpt", "answer": "Нажмите «Открыть»",
                    "sources": [self.source(fragments, first)]},
            "b": {"mode": "help", "answer_kind": "excerpt", "answer": "Нет сведений",
                  "sources": [self.source(fragments, "doc.json:1:3")]},
            "refute": {"mode": "help", "answer_kind": "excerpt", "answer": "Отчёт не поддерживается.",
                       "sources": [self.source(fragments, second)]},
            "u": {"mode": "abstain", "answer_kind": "clarification", "answer": "Уточните запрос.",
                  "sources": []},
        }

        with patch.object(evaluate, "without_model", return_value=answers):
            scores = evaluate.score_search(rows, prompts, labels, fragments)

        self.assertEqual(
            {key: row["rank"] for key, row in scores.items()},
            {"a": 1, "a.p": 2, "b": 4, "refute": 2, "u": None},
        )
        metrics = evaluate.summarize(scores, labels, search=True)
        self.assertEqual(metrics["direct"], {"n": 1, "hit1": 1, "hit4": 1, "mrr4": 1.0, "without_model": 1})
        self.assertEqual(metrics["paraphrase"], {"n": 1, "hit1": 0, "hit4": 1, "mrr4": 0.5, "without_model": 1})
        self.assertEqual(metrics["refutation"], {"n": 1, "hit1": 0, "hit4": 1, "mrr4": 0.5, "without_model": 1})
        self.assertEqual(
            metrics["known"],
            {"n": 4, "hit1": 1, "hit4": 4, "mrr4": 0.5625, "without_model": 3},
        )
        self.assertEqual(metrics["unsupported"], {"n": 1, "empty": 1, "without_model": 1})
        self.assertEqual(metrics["all"], {"n": 5, "without_model": 4})
        self.assertEqual(metrics["pairs"], {"n": 1, "both_hit4": 1})
        self.assertEqual(metrics["modes"], {"hybrid": 5})
        self.assertEqual(metrics["semantic_status"], {"ready": 5})

    def test_webhook_summary_excerpt_and_abstention_are_separate(self):
        fragment = make_fragment("doc.json:1:1", "Нажмите «Открыть», чтобы запустить расчёт.")
        fragments = {"doc.json:1:1": fragment}
        labels = {
            "summary": {"gold": "doc.json:1:1", "kind": "answerable", "required": [["открыть"]]},
            "excerpt": {"gold": "doc.json:1:1", "kind": "answerable", "required": [["открыть"]]},
            "unknown": {"gold": None, "kind": "unsupported"},
        }
        retrieval = {"mode": "hybrid", "semantic_status": "ready"}
        rows = {
            "summary": {"mode": "help", "answer_kind": "summary", "model_used": True,
                        "answer": "Нажмите «Открыть».", "sources": [fragment], "retrieval": retrieval, "ms": 10},
            "excerpt": {"mode": "help", "answer_kind": "excerpt", "model_used": False,
                        "answer": "«Нажмите «Открыть».»", "sources": [fragment], "retrieval": retrieval, "ms": 20},
            "unknown": {"mode": "abstain", "answer_kind": "clarification", "model_used": False,
                        "answer": "Уточните запрос.", "sources": [], "retrieval": retrieval, "ms": 30},
        }

        scores = evaluate.score_web(rows, labels, fragments)
        self.assertTrue(all(row["pass"] for row in scores.values()))
        metrics = evaluate.summarize(scores, labels, search=False)
        self.assertEqual(metrics["kinds"], {"summary": 1, "excerpt": 1, "clarification": 1})
        self.assertEqual(metrics["summaries_passed"], 1)
        self.assertEqual(metrics["citations"], 2)
        self.assertEqual(metrics["known"], {"n": 2, "gold_cited": 2, "pass": 2})
        self.assertEqual(metrics["unsupported"], {"n": 1, "pass": 1})
        self.assertEqual(metrics["all"], {"n": 3, "pass": 3})

        for key, model_used in (("summary", False), ("excerpt", True), ("summary", 1)):
            bad = copy.deepcopy(rows)
            bad[key]["model_used"] = model_used
            with self.subTest(key=key, model_used=model_used):
                with self.assertRaisesRegex(ValueError, "model_used"):
                    evaluate.score_web(bad, labels, fragments)

    def test_saved_probe_snapshot_validation_and_version_errors(self):
        prompts = {"q1": "Первый вопрос", "q2": "Второй вопрос"}
        digest = "d" * 64
        index = {
            "version": "idx-1",
            "source_version": "src-1",
            "published_at": "2026-01-01T00:00:00+00:00",
        }

        def row():
            return {
                "index": dict(index),
                "retrieval": {"mode": "hybrid", "semantic_status": "ready"},
                "candidates": [],
                "ms": 1,
            }

        kb = {
            "target": "kb",
            "started": "2026-01-01T00:00:00+00:00",
            "dataset_sha256": digest,
            "status": dict(index),
            "rows": {key: row() for key in prompts},
        }
        webhook = {
            "target": "webhook",
            "started": "2026-01-01T00:00:01+00:00",
            "dataset_sha256": digest,
            "rows": {"_first": row(), **{key: row() for key in prompts}},
        }

        with TemporaryDirectory() as temp:
            path = Path(temp) / "probe.json"
            for payload, target in ((kb, "kb"), (webhook, "webhook")):
                with self.subTest(target=target, valid=True):
                    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                    self.assertEqual(evaluate.read_probe(path, target, digest, prompts, index), payload)

            bad_cases = []
            bad = copy.deepcopy(kb)
            bad["target"] = "webhook"
            bad_cases.append((bad, "kb", "Другой прогон или набор"))
            bad = copy.deepcopy(kb)
            bad["dataset_sha256"] = "0" * 64
            bad_cases.append((bad, "kb", "Другой прогон или набор"))
            bad = copy.deepcopy(kb)
            del bad["rows"]["q2"]
            bad_cases.append((bad, "kb", "неполный прогон"))
            bad = copy.deepcopy(kb)
            bad["rows"]["q1"] = {"error": "HTTP 500"}
            bad_cases.append((bad, "kb", "HTTP 500"))
            bad = copy.deepcopy(kb)
            bad["status"]["version"] = "idx-2"
            bad_cases.append((bad, "kb", "Другая версия /kb/status"))
            bad = copy.deepcopy(kb)
            bad["rows"]["q1"]["index"]["version"] = "idx-2"
            bad_cases.append((bad, "kb", "изменилась версия индекса"))
            bad = copy.deepcopy(kb)
            bad["rows"]["q1"]["index"]["source_version"] = "src-0"
            bad_cases.append((bad, "kb", "изменилась версия индекса"))
            bad = copy.deepcopy(kb)
            bad["rows"]["q1"]["index"]["published_at"] = "2026-01-02T00:00:00+00:00"
            bad_cases.append((bad, "kb", "изменилась публикация индекса"))
            bad = copy.deepcopy(kb)
            bad["rows"]["q1"]["retrieval"]["mode"] = "unknown"
            bad_cases.append((bad, "kb", "неизвестный режим"))
            bad = copy.deepcopy(webhook)
            del bad["rows"]["_first"]
            bad_cases.append((bad, "webhook", "неполный прогон"))

            for payload, target, message in bad_cases:
                with self.subTest(target=target, message=message):
                    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, message):
                        evaluate.read_probe(path, target, digest, prompts, index)

    def test_saved_baseline_metrics_are_recoverable(self):
        raw = (EVALUATION_DIR / "questions.json").read_bytes()
        self.assertEqual(self.baseline["dataset_sha256"], sha256(raw).hexdigest())
        keys = set(self.prompts)
        self.assertEqual(set(self.baseline["gold"]), keys)
        for stage in ("lexical", "kb", "webhook"):
            self.assertEqual(set(self.baseline[stage]), keys)
        self.assertEqual(self.baseline["kb_status"]["version"], self.baseline["index"]["version"])
        self.assertEqual(self.baseline["kb_status"]["source_version"], self.baseline["index"]["source_version"])

        labels = self.labels_from_gold(self.baseline["gold"])
        for stage in ("lexical", "kb", "webhook"):
            with self.subTest(stage=stage):
                rebuilt = evaluate.summarize(self.baseline[stage], labels, search=stage != "webhook")
                self.assertEqual(rebuilt, self.baseline["metrics"][stage])

        for stage in ("lexical", "kb"):
            for key, row in self.baseline[stage].items():
                gold = self.baseline["gold"][key]
                expected_rank = row["ranked"].index(gold) + 1 if gold in row["ranked"] else None
                with self.subTest(stage=stage, key=key):
                    self.assertEqual(row["rank"], expected_rank)

        self.assertEqual(
            self.baseline["metrics"]["paired_runs"]["sources_outside_kb"],
            len(self.baseline["unmatched_sources"]),
        )

    def test_local_run_and_compare_do_not_pin_search_quality(self):
        report = evaluate.evaluate()
        self.assertEqual(report["dataset_sha256"], self.baseline["dataset_sha256"])
        self.assertEqual(set(report["lexical"]), set(self.prompts))
        self.assertEqual(set(report["metrics"]), {"lexical"})
        for row in report["lexical"].values():
            self.assertIn("rank", row)
            self.assertIn("without_model", row)

        before = copy.deepcopy(self.baseline)
        output = io.StringIO()
        with redirect_stdout(output):
            evaluate.compare(report, self.baseline)
        self.assertEqual(self.baseline, before)
        self.assertIn("lexical было", output.getvalue())
        self.assertIn("lexical hit1", output.getvalue())

    def test_invalid_ids_rejected_before_collection(self):
        for key in ("", "  ", " id", "_first", "id.p", None):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "ID"):
                probe.questions({"cases": [{"id": key, "question": "Вопрос?"}]})

    def test_compare_rejects_missing_rows_and_stages(self):
        for stage in ("lexical", "kb", "webhook"):
            old = copy.deepcopy(self.baseline)
            del old[stage][next(iter(self.prompts))]
            with self.subTest(stage=stage), self.assertRaisesRegex(ValueError, "Неполный отчёт"):
                evaluate.compare(self.baseline, old)
            del old[stage]
            with self.assertRaisesRegex(ValueError, "Неполный отчёт"):
                evaluate.compare(self.baseline, old)

    def test_review_tsv_matches_dataset_and_baseline(self):
        with (EVALUATION_DIR / "review.tsv").open(encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            self.assertEqual(reader.fieldnames, ["id", "verdict", "support", "note"])
            rows = list(reader)

        ids = [row["id"] for row in rows]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(set(ids), set(self.prompts))
        for row in rows:
            with self.subTest(id=row["id"]):
                self.assertIn(row["verdict"], {"ok", "partial", "wrong", "miss"})
                self.assertIn(row["support"], {"yes", "no", "na"})
                self.assertTrue(row["note"].strip())
                if row["verdict"] == "miss":
                    self.assertEqual(row["support"], "na")
                sources = self.baseline["webhook"][row["id"]]["sources"]
                self.assertEqual(row["support"] == "na", not sources)


if __name__ == "__main__":
    unittest.main()
