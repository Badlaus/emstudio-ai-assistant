from array import array
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest

from embeddings import EmbeddingError
from knowledge_store import KnowledgeStore, flatten


TOUCHSTONE_QUESTION = {"question": "Как загрузить s2p?"}
TOUCHSTONE_ARTICLE = "Файл можно открыть в свойствах S-блока. Укажите путь к файлу Touchstone."


class FakeEmbeddings:
    identity = "test-model:v1"

    def __init__(self, index_hook=None, *, fail_query=False):
        self.index_hook = index_hook
        self.fail_query = fail_query
        self.indexed = []
        self.queries = []

    def embed(self, texts, *, timeout=None):
        if timeout is None:
            self.indexed.extend(texts)
            if self.index_hook is not None:
                self.index_hook(texts)
        else:
            self.queries.extend(texts)
            if self.fail_query:
                raise EmbeddingError("test embedding timeout")
        return [array("f", [1, 0] if "Touchstone" in text and "Старая" not in text else [0, 1]) for text in texts]


class SemanticSearchTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.files = Path(tmp.name) / "knowledge"
        self.files.mkdir()
        self.db = self.files.parent / "index.sqlite3"
        self.write_article(TOUCHSTONE_ARTICLE)

    def write_article(self, text):
        (self.files / "example.json").write_text(json.dumps({
            "title": "Схемы", "url": "https://example.org/manual", "sections": [
                {"title": "S-блок", "text": text, "local_anchor": "s-block"},
                {"title": "Диагностика", "local_anchor": "diagnostics", "text":
                    "Признак | Проверка и исправление\nРассчитать недоступна | Прочтите строку состояния."},
            ],
        }, ensure_ascii=False), encoding="utf-8")

    def ready(self, store):
        version = store.status()["version"]
        deadline = monotonic() + 5
        while store.semantic_status(version) != "ready" and monotonic() < deadline:
            sleep(0.01)
        self.assertEqual(store.semantic_status(version), "ready")

    def test_background_generation_and_persisted_cache(self):
        build_started, resume_build = Event(), Event()

        def block_build(_):
            build_started.set()
            if not resume_build.wait(5):
                raise EmbeddingError("test did not release index build")

        first = FakeEmbeddings(block_build)
        with closing(KnowledgeStore(self.files, self.db, embedding_client=first)) as store:
            try:
                self.assertTrue(build_started.wait(5))
                pending = store.find(TOUCHSTONE_QUESTION)
                self.assertEqual(pending["retrieval"], {"mode": "lexical", "semantic_status": "indexing"})
                self.assertEqual(pending["candidates"], [])
            finally:
                resume_build.set()
            self.ready(store)
            result = store.find(TOUCHSTONE_QUESTION)
            self.assertEqual(result["retrieval"], {"mode": "hybrid", "semantic_status": "ready"})
            self.assertEqual(result["candidates"][0]["match"], "semantic")
            self.assertEqual(result["candidates"][0]["quote"], TOUCHSTONE_ARTICLE)
            self.assertEqual(len(first.indexed), result["index"]["fragments"])
            self.assertEqual(first.queries, ["Как загрузить файл Touchstone?"])

        restarted = FakeEmbeddings()
        with closing(KnowledgeStore(self.files, self.db, embedding_client=restarted)) as store:
            self.ready(store)
            self.assertEqual(store.find(TOUCHSTONE_QUESTION), result)
            self.assertEqual(restarted.indexed, [])

    def test_concurrent_publication_rejects_vectors_for_the_old_snapshot(self):
        old_started, release_old = Event(), Event()
        new_started, release_new = Event(), Event()
        self.write_article("Старая инструкция. " + TOUCHSTONE_ARTICLE)

        def block_build(texts):
            started, release = (old_started, release_old) if "Старая" in texts[0] else (new_started, release_new)
            started.set()
            if not release.wait(5):
                raise EmbeddingError("test did not release index build")

        with closing(KnowledgeStore(self.files, self.db, embedding_client=FakeEmbeddings(block_build))) as store:
            try:
                self.assertTrue(old_started.wait(5))
                old_version = store.status()["version"]
                self.write_article("Новая инструкция. " + TOUCHSTONE_ARTICLE)
                docs = store.documents()
                update = store.prepare({"source_version": docs["source_version"], "sections": flatten(docs["documents"])})
                new_version = store.publish(update)["version"]
                self.assertNotEqual(old_version, new_version)
                release_old.set()
                self.assertTrue(new_started.wait(5))
                with closing(sqlite3.connect(self.db)) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM semantic_vectors").fetchone()[0], 0)
                pending = store.find(TOUCHSTONE_QUESTION)
                self.assertEqual(pending["index"]["version"], new_version)
                self.assertEqual(pending["retrieval"], {"mode": "lexical", "semantic_status": "indexing"})
                self.assertEqual(pending["candidates"], [])
            finally:
                release_old.set()
                release_new.set()
            self.ready(store)
            result = store.find(TOUCHSTONE_QUESTION)
            self.assertEqual(result["index"]["version"], new_version)
            self.assertEqual(result["candidates"][0]["quote"], "Новая инструкция. " + TOUCHSTONE_ARTICLE)

    def test_query_failure_falls_back_to_lexical(self):
        with closing(KnowledgeStore(self.files, self.db, embedding_client=FakeEmbeddings(fail_query=True))) as store:
            self.ready(store)
            result = store.find({"question": "Как открыть файл Touchstone?"})
        self.assertEqual(result["retrieval"], {"mode": "lexical", "semantic_status": "unavailable"})
        self.assertEqual(result["candidates"][0]["match"], "lexical")
        self.assertEqual(result["candidates"][0]["quote"], TOUCHSTONE_ARTICLE)

    def test_exact_diagnostic_skips_embedding_the_question(self):
        client = FakeEmbeddings(fail_query=True)
        with closing(KnowledgeStore(self.files, self.db, embedding_client=client)) as store:
            self.ready(store)
            result = store.find({"question": "Почему кнопка «Рассчитать» недоступна?"})
        self.assertEqual(result["direct_answer"]["text"], "Прочтите строку состояния.")
        self.assertEqual(result["retrieval"], {"mode": "lexical", "semantic_status": "ready"})
        self.assertEqual(client.queries, [])
