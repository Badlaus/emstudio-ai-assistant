"""Оценка на фиксированной справке. Этот скрипт не обращается к сети."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from probe import questions

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "assistant"))
from knowledge_store import KnowledgeStore


def require(condition, message):
    if not condition:
        raise ValueError(message)


def normalized(text):
    return " ".join(text.casefold().replace("ё", "е").split())


def contains_facts(text, case):
    text = normalized(text)
    return all(any(normalized(term) in text for term in group) for group in case["required"])


def validate(dataset, fragments):
    """Проверяем разметку до измерений, включая однозначность точных цитат."""
    cases = dataset["cases"]
    prompts = questions(dataset)
    expected = sum(1 + ("paraphrase" in case) for case in cases)
    require(expected and len(prompts) == expected, "Пустой набор или повтор ID")
    require(len(set(map(normalized, prompts.values()))) == expected, "Повтор вопроса")
    require(all(0 < len(q.strip()) <= 2000 for q in prompts.values()), "Длина вопроса")
    def help_articles():
        return [p for p in (ROOT / "knowledge").glob("*.json")
                if json.loads(p.read_bytes()).get("collection", "help") == "help"]

    # Дата набора фиксирует исходный эталон. На новом экспорте сверяем
    # каждую опорную цитату и её якорь ниже, сохраняя исходный хеш вопросов.
    dates = {date.fromisoformat(json.loads(p.read_bytes())["export_date"]) for p in help_articles()}
    require(len(dates) == 1 and min(dates) >= date.fromisoformat(dataset["export_date"]),
            "Экспорт справки смешанный или старше эталона")
    guide = (ROOT / "guide.html").read_text(encoding="utf-8")
    labels = {}
    for case in cases:
        key = case["id"]
        kind = case["kind"]
        require(kind in ("answerable", "false_premise", "unsupported") and case["reference"].strip(), key)
        if "anchor" in case:
            require(kind != "unsupported" and case["evidence"].strip(), key)
            require(f'id="{case["anchor"]}"' in guide, key + ": нет раздела в guide.html")
            matches = [fid for fid, f in fragments.items()
                       if f["local_anchor"] == case["anchor"] and case["evidence"] in f["quote"]]
            require(len(matches) == 1, key + ": цитата не определяет единственный фрагмент")
            require(case["required"] and all(group and all(t.strip() for t in group)
                                             for group in case["required"]), key)
            require(contains_facts(case["reference"], case) and contains_facts(case["evidence"], case),
                    key + ": критерии не выполнены в эталоне или цитате")
            gold = matches[0]
        else:
            require(kind != "answerable" and not {"required", "evidence"}.intersection(case), key)
            gold = None
        labels[key] = {**case, "gold": gold}
        if "paraphrase" in case:
            labels[key + ".p"] = labels[key]
    return labels


def read_probe(path, target, digest, prompts, index):
    data = json.loads(path.read_bytes())
    require(data["target"] == target and data["dataset_sha256"] == digest, "Другой прогон или набор")
    keys = set(prompts) | ({"_first"} if target == "webhook" else set())
    require(set(data["rows"]) == keys, f"{target}: неполный прогон")
    if target == "kb":
        require(data["status"]["version"] == index["version"], "Другая версия /kb/status")
    for key, row in data["rows"].items():
        require("error" not in row, f"{target}/{key}: {row.get('error')}")
        require(all(row.get("index", {}).get(k) == index[k] for k in ("version", "source_version")),
                f"{target}/{key}: отсутствует или изменилась версия индекса")
        require(row["retrieval"]["mode"] in ("lexical", "hybrid"), key + ": неизвестный режим")
        if target == "kb":
            require(row["index"]["published_at"] == data["status"]["published_at"],
                    f"{key}: изменилась публикация индекса")
    return data


def source_ids(sources, fragments):
    ids = []
    for source in sources:
        fid = source["fragment_id"]
        require(fid in fragments and all(source.get(field) == value for field, value in fragments[fid].items()),
                f"Не совпадают текст, заголовок, адрес или раздел цитаты {fid}")
        ids.append(fid)
    return ids


def score_answer(row, case, fragments):
    ids = source_ids(row["sources"], fragments)
    answer = row["answer"]
    require(isinstance(answer, str) and answer.strip(), "Пустой ответ")
    if case["gold"]:
        ok = row["mode"] == "help" and case["gold"] in ids and contains_facts(answer, case)
    else:
        ok = row["mode"] == "abstain" and row["answer_kind"] == "clarification" and not ids
    return {"sources": ids, "kind": row["answer_kind"], "pass": ok}


def without_model(rows, prompts):
    payload = {key: {"question": question, "search": rows[key]} for key, question in prompts.items()}
    result = subprocess.run(["node", str(HERE / "without_model.cjs")], check=True,
                            input=json.dumps(payload).encode(), stdout=subprocess.PIPE)
    return json.loads(result.stdout)


def score_search(rows, prompts, labels, fragments):
    answers = without_model(rows, prompts)
    scores = {}
    for key, row in rows.items():
        ids = source_ids(row["candidates"], fragments)
        require(len(ids) <= 4 and len(set(ids)) == len(ids), f"{key}: формат выдачи")
        gold = labels[key]["gold"]
        scores[key] = {**row["retrieval"], "ranked": ids,
                       "rank": ids.index(gold) + 1 if gold in ids else None,
                       "without_model": score_answer(answers[key], labels[key], fragments)}
        if "ms" in row:
            scores[key]["ms"] = row["ms"]
    return scores


def score_web(rows, labels, fragments):
    scores = {}
    for key, row in rows.items():
        case = labels[next(iter(labels))] if key == "_first" else labels[key]
        require(type(row["model_used"]) is bool and row["model_used"] == (row["answer_kind"] == "summary"),
                f"{key}: неожиданная отметка model_used")
        scores[key] = {**score_answer(row, case, fragments), "retrieval": row["retrieval"],
                       "mode": row["mode"], "model_used": row["model_used"],
                       "ms": row["ms"], "answer": row["answer"]}
        if row.get("notice"):
            scores[key]["notice"] = row["notice"]
    return scores


def latency(rows):
    times = sorted(r["ms"] for r in rows)
    return {"p50_ms": times[ceil(0.5 * len(times)) - 1], "p95_ms": times[ceil(0.95 * len(times)) - 1],
            "max_ms": max(times), "over_60s": sum(t > 60000 for t in times)}


def summarize(scores, labels, *, search):
    known = [k for k in labels if labels[k]["gold"]]
    unknown = [k for k in labels if not labels[k]["gold"]]
    paired = [k for k in labels if k + ".p" in labels]
    groups = {"direct": paired, "paraphrase": [k + ".p" for k in paired],
              "refutation": [k for k in known if labels[k]["kind"] == "false_premise"],
              "known": known, "unsupported": unknown, "all": list(labels)}
    out = {}
    for group, keys in groups.items():
        if not keys:
            continue
        rows = [scores[k] for k in keys]
        stats = {"n": len(keys)}
        if search:
            if group == "unsupported":
                stats["empty"] = sum(not r["ranked"] for r in rows)
            elif group != "all":
                stats["hit1"] = sum(r["rank"] == 1 for r in rows)
                stats["hit4"] = sum(bool(r["rank"]) for r in rows)
                stats["mrr4"] = round(sum(1/r["rank"] for r in rows if r["rank"]) / len(keys), 4)
            stats["without_model"] = sum(r["without_model"]["pass"] for r in rows)
        else:
            if group not in ("unsupported", "all"):
                stats["gold_cited"] = sum(labels[k]["gold"] in scores[k]["sources"] for k in keys)
            stats["pass"] = sum(r["pass"] for r in rows)
        out[group] = stats
    if paired:
        out["pairs"] = {"n": len(paired)}
        if search:
            out["pairs"]["both_hit4"] = sum(bool(scores[k]["rank"] and scores[k + ".p"]["rank"])
                                            for k in paired)
        else:
            out["pairs"]["both_pass"] = sum(scores[k]["pass"] and scores[k + ".p"]["pass"]
                                            for k in paired)
    measured = [scores[k] for k in labels]
    if "ms" in measured[0]:
        out["latency"] = latency(measured)
    out["modes"] = dict(Counter((s if search else s["retrieval"])["mode"] for s in measured))
    out["semantic_status"] = dict(Counter((s if search else s["retrieval"])["semantic_status"]
                                          for s in measured))
    if not search:
        out["kinds"] = dict(Counter(s["kind"] for s in measured))
        out["summaries_passed"] = sum(r["pass"] for r in measured if r["kind"] == "summary")
        out["citations"] = sum(len(r["sources"]) for r in measured)
    return out


def evaluate(kb_path=None, webhook_path=None):
    started = datetime.now(timezone.utc).isoformat()
    raw = (HERE / "questions.json").read_bytes()
    dataset = json.loads(raw)
    prompts = questions(dataset)
    digest = sha256(raw).hexdigest()
    with TemporaryDirectory() as temp:
        store = KnowledgeStore(ROOT / "knowledge", Path(temp) / "index.sqlite3")
        index = store.status()
        with closing(sqlite3.connect(store.db_path)) as db:
            db.row_factory = sqlite3.Row
            fragments = {row["fragment_id"]: dict(row) for row in db.execute(
                "SELECT fragment_id, local_anchor, title, quote, url FROM fragments")}
        labels = validate(dataset, fragments)
        lexical = {k: store.find({"question": q}) for k, q in prompts.items()}
    report = {"started": started, "dataset_sha256": digest,
              "search_sha256": {file: sha256((ROOT / "assistant" / file).read_bytes()).hexdigest()
                                for file in ("knowledge_store.py", "search.py", "semantic_search.py", "embeddings.py")},
              "index": {k: index[k] for k in ("version", "source_version", "documents", "sections", "fragments")},
              "workflow_sha256": sha256((ROOT / "workflows/emstudio-core.json").read_bytes()).hexdigest(),
              "gold": {k: v["gold"] for k, v in labels.items()}, "metrics": {},
              "lexical": score_search(lexical, prompts, labels, fragments)}
    if kb_path:
        kb = read_probe(kb_path, "kb", digest, prompts, index)
        report["kb_status"] = kb["status"]
        report["kb_started"] = kb["started"]
        report["kb"] = score_search(kb["rows"], prompts, labels, fragments)
    if webhook_path:
        web = read_probe(webhook_path, "webhook", digest, prompts, index)
        report["webhook_started"] = web["started"]
        report["webhook"] = score_web(web["rows"], labels, fragments)
        report["first"] = report["webhook"].pop("_first")
        if kb_path:
            require(all(r["index"]["published_at"] == kb["status"]["published_at"]
                        for r in web["rows"].values()), "Разное время публикации индекса")
            report["unmatched_sources"] = [k for k, r in report["webhook"].items()
                if not set(r["sources"]) <= set(report["kb"][k]["ranked"])]
    for name in ("lexical", "kb", "webhook"):
        if name in report:
            report["metrics"][name] = summarize(report[name], labels, search=name != "webhook")
    if kb_path and webhook_path:
        kb, web = report["kb"], report["webhook"]
        report["metrics"]["paired_runs"] = {
            "sources_outside_kb": len(report["unmatched_sources"]),
            "mode_mismatch": sum(kb[k]["mode"] != web[k]["retrieval"]["mode"] for k in prompts),
            "gained": [k for k in prompts if web[k]["pass"] and not kb[k]["without_model"]["pass"]],
            "lost": [k for k in prompts if not web[k]["pass"] and kb[k]["without_model"]["pass"]],
        }
    return report


def compare(report, old):
    require(report["dataset_sha256"] == old["dataset_sha256"], "Нельзя сравнить разные наборы")
    keys = set(report["gold"])
    stages = ("lexical", "kb", "webhook")
    for snapshot in (report, old):
        require(set(snapshot.get("gold", {})) == keys and "lexical" in snapshot, "Неполный отчёт")
        for stage in stages:
            if stage in snapshot or stage in snapshot.get("metrics", {}):
                require(stage in snapshot.get("metrics", {}) and set(snapshot.get(stage, {})) == keys,
                        f"Неполный отчёт: {stage}")
    if report["index"]["version"] != old["index"]["version"]:
        print("Внимание, версия индекса изменилась.")
    for stage in stages:
        if stage not in report or stage not in old:
            continue
        print(stage, "было", json.dumps(old["metrics"][stage], ensure_ascii=False))
        for metric in (["pass"] if stage == "webhook" else ["hit1", "hit4", "without_model"]):
            def passed(row, key):
                if metric in ("hit1", "hit4"):
                    if not report["gold"][key]:
                        return not row["ranked"]
                    return row["rank"] == 1 if metric == "hit1" else bool(row["rank"])
                return row["pass"] if metric == "pass" else row["without_model"]["pass"]

            for status, value in (("улучшение", True), ("регрессия", False)):
                changed = [key for key, row in report[stage].items()
                           if passed(row, key) == value and passed(old[stage][key], key) != value]
                print(stage, metric, status, len(changed), *changed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", type=Path, help="Снимок probe.py kb")
    parser.add_argument("--webhook", type=Path, help="Снимок probe.py webhook")
    parser.add_argument("--out", type=Path, help="Новый файл для сохранения замера")
    parser.add_argument("--compare", type=Path, help="Предыдущий замер на том же наборе")
    args = parser.parse_args()
    report = evaluate(args.kb, args.webhook)
    if args.compare:
        compare(report, json.loads(args.compare.read_bytes()))
    print(json.dumps(report["metrics"], indent=2, ensure_ascii=False))
    if args.out:
        with args.out.open("x", encoding="utf-8") as file:
            json.dump(report, file, ensure_ascii=False, indent=2)
            file.write("\n")


if __name__ == "__main__":
    main()
