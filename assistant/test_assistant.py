"""Checks for the data service used by the n8n workflows."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app import ModelSettings
from demo_tool import read_demo_run
from knowledge_store import KnowledgeStore
from search import Passage, rank, terms


ROOT = Path(__file__).resolve().parent.parent


class DataServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.store = KnowledgeStore(ROOT / "knowledge", Path(cls.temp.name) / "index.sqlite3")

    def test_useful_citations_are_in_the_source_file(self):
        for question, anchor, needle in (
            ("Как проверить ёмкость изолированной сферы?", "sphere-3", "111.27 фФ"),
            ("Почему кнопка «Рассчитать» недоступна?", "problems-1", "подсказку самой кнопки"),
            ("Как добавить маркер на график?", "markers-2", "щелчок по кривой"),
            ("Как запустить расчёт?", "runs-6", "Ctrl+Enter"),
        ):
            with self.subTest(question=question):
                result = self.store.find({"question": question})
                source = result["candidates"][0]
                self.assertEqual(source["local_anchor"], anchor)
                self.assertIn(needle, source["quote"])
                doc = json.loads((ROOT / "knowledge" / source["fragment_id"].split(":")[0]).read_text())
                section = next(s for s in doc["sections"] if s["local_anchor"] == anchor)
                self.assertIn(source["quote"], section["text"])

    def test_technical_aliases_and_empty_matches(self):
        self.assertEqual(terms("методом моментов"), terms("MoM"))
        self.assertEqual(terms("ёмкости"), terms("емкость"))
        self.assertEqual(self.store.find({"question": "Как испечь банановый пирог?"})["candidates"], [])

    def test_action_queries_return_the_instruction_for_the_requested_operation(self):
        for question, anchor, instruction in (
            ("Как удалить переменную?", "variables-3", "крестик строки"),
            ("Как переименовать переменную?", "variables-3", "Переименование строки"),
            ("Как импортировать файл STEP?", "geometry-11", "кнопку импорта"),
            ("Как экспортировать STL?", "geometry-11", "Сцена, STL"),
            ("Как сохранить проект?", "files-2", "Ctrl+S"),
            ("Почему кнопка Расчитать недоступна?", "problems-1", "строку состояния"),
        ):
            with self.subTest(question=question):
                source = self.store.find({"question": question})["candidates"][0]
                self.assertEqual(source["local_anchor"], anchor)
                self.assertIn(instruction, source["quote"])

    def test_foreign_programs_and_unrelated_file_operations_are_not_matched(self):
        for question in ("Как добавить маркер в PowerPoint?", "Как сохранить проект в Photoshop?"):
            with self.subTest(question=question):
                self.assertEqual(self.store.find({"question": question})["candidates"], [])
        text = "Импорт STL. Экспорт CSV."
        passage = Passage("Файлы", "", text, "", terms("Файлы"), terms(text))
        weights = {term: 1 for term in passage.body_terms | passage.heading_terms}
        self.assertEqual(rank("Как импортировать CSV?", [passage], weights, 4), [])
        self.assertEqual(rank("Как экспортировать CSV?", [passage], weights, 4)[0][0], passage)

    def test_direct_authenticated_and_offline_configuration(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(ModelSettings.from_environment().public_config()["enabled"])
            os.environ.update(LLM_BASE_URL="http://llm:8080/v1", LLM_MODEL="qwen")
            config = ModelSettings.from_environment().public_config()
            self.assertEqual(config["transport"], "direct")
            self.assertEqual(config["endpoint"], "http://llm:8080/v1/chat/completions")
            os.environ["LLM_API_KEY"] = "fixture-value"
            config = ModelSettings.from_environment().public_config()
            self.assertEqual(config["transport"], "authenticated_proxy")
            self.assertNotIn("fixture-value", json.dumps(config))
            self.assertEqual(config["endpoint"], "http://assistant:8000/llm/chat/completions")
            os.environ["LLM_BASE_URL"] += "?private=example"
            with self.assertRaises(ValueError):
                ModelSettings.from_environment()

    def test_adapter_returns_raw_revisions_for_the_workflow(self):
        record = read_demo_run()
        self.assertEqual(record["project_id"], "demo")
        self.assertNotEqual(record["project_revision"], record["run"]["project_revision"])
        self.assertNotIn("is_stale", record)


if __name__ == "__main__":
    unittest.main()
