from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from knowledge_store import INDEX_FORMAT_VERSION, KnowledgeStore, flatten


class KnowledgeStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.files = self.root / "knowledge"
        self.files.mkdir()
        self.path = self.files / "example.json"
        self.write_source("Красный маркер виден на графике.")
        self.db = self.root / "vol" / "help.sqlite3"
        self.store = KnowledgeStore(self.files, self.db)

    def write_source(self, text):
        self.path.write_text(json.dumps({
            "title": "Графики", "url": "https://example.org/guide", "sections": [
                {"title": "Маркеры", "text": text, "local_anchor": "marker-1"},
                {"title": "Ось", "text": "Укажите единицу измерения горизонтальной оси."},
            ],
        }, ensure_ascii=False))

    def plan(self):
        docs = self.store.documents()
        return self.store.prepare({"source_version": docs["source_version"], "sections": flatten(docs["documents"])})

    def test_queries_use_persisted_index_after_restart_without_sources(self):
        self.path.unlink()
        again = KnowledgeStore(self.files, self.db)
        result = again.find({"question": "красный маркер"})
        self.assertIn("Красный маркер", result["candidates"][0]["quote"])
        self.assertEqual(result["candidates"][0]["fragment_id"], "example.json:1:1")
        self.assertEqual(result["index"]["origin"], "bootstrap")
        self.assertEqual(result["index"]["documents"], 1)
        self.assertEqual(result["index"]["sections"], 2)
        self.assertEqual(result["index"]["fragments"], 2)

    def write_domain_source(self):
        (self.files / "resonator.json").write_text(json.dumps({
            "title": "Исследование объёмного резонатора", "collection": "domain",
            "sections": [
                {"title": "Добротность объёмного резонатора",
                 "text": "Добротность определяется отношением запасённой энергии к потерям.",
                 "local_anchor": "1.5", "page": 8},
            ],
        }, ensure_ascii=False))

    def test_collection_filtering_and_page(self):
        self.write_domain_source()
        docs = self.store.documents()
        plan = self.store.prepare({"source_version": docs["source_version"],
                                   "sections": flatten(docs["documents"])})
        self.store.publish(plan)

        domain = self.store.find({"question": "добротность резонатора", "collection": "domain"})
        self.assertEqual(len(domain["candidates"]), 1)
        self.assertEqual(domain["candidates"][0]["collection"], "domain")
        self.assertEqual(domain["candidates"][0]["page"], 8)
        self.assertEqual(domain["candidates"][0]["local_anchor"], "1.5")
        self.assertEqual(domain["candidates"][0]["url"], "")

        self.assertEqual(self.store.find({"question": "добротность резонатора", "collection": "help"})["candidates"], [])
        self.assertEqual(self.store.find({"question": "красный маркер", "collection": "domain"})["candidates"], [])
        self.assertEqual(self.store.find({"question": "красный маркер", "collection": "help"})["candidates"][0]["local_anchor"], "marker-1")
        self.assertEqual(self.store.find({"question": "добротность резонатора"})["candidates"][0]["collection"], "domain")

    def test_index_workflow_preserves_collection_and_page(self):
        self.write_domain_source()
        batch = self.store.documents()
        workflow = Path(__file__).resolve().parents[1] / "workflows/emstudio-index.json"
        nodes = json.loads(workflow.read_text(encoding="utf-8"))["nodes"]
        split, collect = [n["parameters"]["jsCode"] for n in nodes if n["type"] == "n8n-nodes-base.code"]
        script = """
          const batch = JSON.parse(require("fs").readFileSync(0, "utf8"));
          const rows = (function ($input) { %s })({first: () => ({json: batch})});
          const result = (function ($input) { %s })({all: () => rows});
          console.log(JSON.stringify(result[0].json));
        """ % (split, collect)
        payload = subprocess.check_output(["node", "-e", script], input=json.dumps(batch), text=True)
        plan = self.store.prepare(json.loads(payload))
        self.assertTrue(any(f["collection"] == "domain" and f["page"] == 8 for f in plan["fragments"]))

    def test_incomplete_prepare_or_publish_keeps_the_old_index(self):
        original = self.store.status()
        docs = self.store.documents()
        rows = flatten(docs["documents"])
        with self.assertRaises(ValueError):
            self.store.prepare({"source_version": docs["source_version"], "sections": rows[:-1]})
        plan = self.plan()
        plan["fragments"][0]["quote"] = "Отсутствующий в справке текст"
        with self.assertRaises(ValueError):
            self.store.publish(plan)
        self.assertEqual(self.store.status(), original)
        self.assertEqual(self.store.search("красный маркер")[0].quote, rows[0]["text"])

    def test_full_diagnostic_match_preserves_action_and_requires_leading_source(self):
        self.write_source("Признак | Проверка и исправление\n"
                          "Рассчитать недоступна | Прочтите строку состояния или подсказку кнопки.")
        self.store.publish(self.plan())
        for question in ("Почему кнопка «Рассчитать» недоступна?", "Что делать, если Рассчитать недоступна?"):
            result = self.store.find({"question": question})
            first = result["candidates"][0]
            self.assertEqual(result["direct_answer"], {"fragment_id": first["fragment_id"],
                                                       "text": first["quote"].split(" | ")[1]})
        for question in ("Недоступна", "Как рассчитать?", "Рассчитать недоступна после обновления",
                         "Рассчитать не «недоступна»", "Кнопка Рассчитать недоступна или нет?"):
            with self.subTest(question=question):
                self.assertNotIn("direct_answer", self.store.find({"question": question}))
        doc = json.loads(self.path.read_text())
        other = "Рассчитать недоступна | Пример названия команды."
        doc["sections"].append({"title": "Рассчитать недоступна", "text": "Команда | Описание\n" + other})
        self.path.write_text(json.dumps(doc))
        self.store.publish(self.plan())
        competing = self.store.find({"question": "Рассчитать недоступна"})
        self.assertEqual(competing["candidates"][0]["quote"], other)
        self.assertNotIn("direct_answer", competing)

    def test_other_tables_partial_rows_and_duplicate_symptoms_are_not_direct_answers(self):
        symptom = "Рассчитать недоступна"
        self.write_source("Элемент | Описание\n" + symptom + " | Откройте окно.\n\n"
                          "Признак | Проверка и исправление\n" + symptom + " | " + "Важная деталь. " * 50)
        status = self.store.publish(self.plan())
        self.assertEqual(status["diagnostic_rows"], 0)
        self.assertNotIn("direct_answer", self.store.find({"question": symptom}))
        self.write_source("Признак | Проверка и исправление\n" + symptom + " | Первый совет.\n"
                          + symptom + " | Другой совет.")
        self.assertEqual(self.store.publish(self.plan())["diagnostic_rows"], 2)
        self.assertNotIn("direct_answer", self.store.find({"question": symptom}))

    def mark_as_legacy(self):
        status = self.store.status()
        status.pop("format_version")
        status.pop("diagnostic_rows")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DROP TABLE diagnostics")
            db.execute("UPDATE current_index SET status=?", (json.dumps(status),))
        return status

    def test_same_source_is_migrated_once_even_with_parallel_starts(self):
        question = {"question": "Рассчитать недоступна"}
        self.write_source("Признак | Проверка и исправление\nРассчитать недоступна | Изучите причину.")
        self.store.publish(self.plan())
        old = self.mark_as_legacy()
        with ThreadPoolExecutor(4) as pool:
            starts = [pool.submit(KnowledgeStore, self.files, self.db) for _ in range(4)]
            statuses = [task.result().status() for task in starts]
        migrated = self.store.status()
        self.assertEqual(migrated["format_version"], INDEX_FORMAT_VERSION)
        self.assertEqual(migrated["origin"], "migration")
        self.assertEqual(migrated["source_version"], old["source_version"])
        self.assertTrue(all(status == migrated for status in statuses))
        self.assertEqual(self.store.find(question)["direct_answer"]["text"], "Изучите причину.")
        self.assertEqual(KnowledgeStore(self.files, self.db).status(), migrated)
        self.write_source("Рассчитать недоступна. Проверьте модель.")
        self.store.publish(self.plan())
        self.assertNotIn("direct_answer", self.store.find(question))

    def test_changed_missing_and_malformed_sources_leave_legacy_index_usable(self):
        old = self.mark_as_legacy()
        self.write_source("Это новая статья, её ещё не публиковали.")
        for contents in (self.path.read_text(), None, "{invalid"):
            with self.subTest(contents=contents):
                if contents is None:
                    self.path.unlink()
                else:
                    self.path.write_text(contents)
                restarted = KnowledgeStore(self.files, self.db)
                self.assertEqual(restarted.status(), old)
                self.assertIn("Красный", restarted.search("красный маркер")[0].quote)

    def test_migration_does_not_overwrite_concurrent_publication(self):
        publisher = KnowledgeStore(self.files, self.db)
        self.mark_as_legacy()
        saved = self.path.read_bytes()
        build = self.store._build

        def publish_before_migration_commit(sections, version):
            migration_plan = build(sections, version)
            self.write_source("Зелёный маркер виден на графике.")
            snapshot = publisher.documents()
            newer = publisher.prepare({"source_version": snapshot["source_version"],
                                       "sections": flatten(snapshot["documents"])})
            publisher.publish(newer)
            # The disk snapshot matches the old one again. Only checking the
            # live published version under the write lock keeps the new index.
            self.path.write_bytes(saved)
            return migration_plan

        with patch.object(publisher, "_build", build), patch.object(
            KnowledgeStore, "_build", side_effect=publish_before_migration_commit
        ):
            self.store = KnowledgeStore(self.files, self.db)
        self.assertEqual(self.store.status()["origin"], "workflow")
        self.assertIn("Зелёный", self.store.search("маркер")[0].quote)

    def test_failed_diagnostic_write_preserves_the_published_answer_and_version(self):
        question = {"question": "Рассчитать недоступна"}
        self.write_source("Признак | Проверка и исправление\nРассчитать недоступна | Старая инструкция.")
        self.store.publish(self.plan())
        original = self.store.find(question)
        self.write_source("Признак | Проверка и исправление\nРассчитать недоступна | Новая инструкция.")
        update = self.plan()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""CREATE TRIGGER fail_write BEFORE INSERT ON diagnostics
                          BEGIN SELECT RAISE(ABORT, 'test abort during publish'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.publish(update)
        self.assertEqual(self.store.find(question), original)

    def test_malformed_files_report_errors_without_damaging_existing_search(self):
        base = json.loads(self.path.read_text())
        for broken in (
            None, [], {"title": "Тема", "url": "https://example.org"},
            {**base, "sections": None}, {**base, "sections": [None]},
            {**base, "url": None}, {**base, "sections": [{"title": None, "text": 3}]},
        ):
            with self.subTest(broken=broken):
                self.path.write_text(json.dumps(broken))
                with self.assertRaises(ValueError):
                    self.store.documents()
                self.assertIn("Красный", self.store.search("маркер")[0].quote)

    def test_change_with_parallel_readers_and_repeated_writers(self):
        old = self.store.status()
        old_plan = self.plan()
        self.write_source("Зелёный маркер виден на графике.")
        with self.assertRaises(ValueError):
            self.store.publish(old_plan)
        self.assertEqual(self.store.status(), old)
        new_plan = self.plan()

        def read():
            return self.store.find({"question": "маркер"})

        with ThreadPoolExecutor(8) as pool:
            reads = [pool.submit(read) for _ in range(8)]
            writes = [pool.submit(self.store.publish, new_plan) for _ in range(4)]
            reads.extend(pool.submit(read) for _ in range(20))
            results = [r.result() for r in reads]
            statuses = [w.result() for w in writes]
        self.assertEqual(len({s["version"] for s in statuses}), 1)
        new = self.store.status()
        self.assertEqual(new["origin"], "workflow")
        self.assertNotEqual(new["version"], old["version"])
        for result in results:
            quote = result["candidates"][0]["quote"]
            expected = "Красный" if result["index"]["version"] == old["version"] else "Зелёный"
            self.assertIn(expected, quote)
        self.assertIn("Зелёный", read()["candidates"][0]["quote"])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM fragments").fetchone()[0], 2)
            self.assertGreater(db.execute("SELECT count(*) FROM postings").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
