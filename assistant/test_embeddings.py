from array import array
from io import BytesIO
import json
import os
from struct import pack
from urllib.error import URLError
import unittest
from unittest.mock import patch

from embeddings import EmbeddingClient, EmbeddingError, pack_embedding, unpack_embedding


class EmbeddingClientTest(unittest.TestCase):
    def setUp(self):
        self.client = EmbeddingClient("http://localhost:11434/api/embed", "bge-m3:latest")
        self.patcher = patch("embeddings.build_opener")
        self.opener_factory = self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.open = self.opener_factory.return_value.open

    def fake_response(self, body):
        self.open.return_value = BytesIO(body)

    def test_environment_disables_and_validates_the_provider(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(EmbeddingClient.from_environment())
        with patch.dict(os.environ, {"EMBEDDING_MODEL": "bge-m3"}, clear=True):
            with self.assertRaises(ValueError):
                EmbeddingClient.from_environment()
        for url in ("file:///tmp/model", "http://user@example.test", "http://host/?", "http://host:99999"):
            with self.subTest(url=url), patch.dict(os.environ, {
                "EMBEDDING_BASE_URL": url, "EMBEDDING_MODEL": "bge-m3",
            }, clear=True):
                with self.assertRaises(ValueError):
                    EmbeddingClient.from_environment()
        with patch.dict(os.environ, {
            "EMBEDDING_BASE_URL": "http://localhost:11434/", "EMBEDDING_MODEL": "bge-m3:latest",
        }, clear=True):
            configured = EmbeddingClient.from_environment()
        self.assertEqual(configured, self.client)
        self.assertEqual(configured.identity, self.client.identity)
        self.assertNotEqual(configured.identity, EmbeddingClient(configured.endpoint, "bge-m3:other").identity)

    def test_posts_text_batch_and_normalizes_float32_result(self):
        self.fake_response(b'{"embeddings":[[3,4],[-5,0]]}')
        vectors = self.client.embed(["Как загрузить s2p?", "Touchstone"], timeout=2.5)
        request = self.open.call_args.args[0]
        self.assertEqual(self.open.call_args.kwargs["timeout"], 2.5)
        self.assertEqual(request.full_url, self.client.endpoint)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), {
            "model": self.client.model, "input": ["Как загрузить s2p?", "Touchstone"], "truncate": False,
        })
        self.assertAlmostEqual(vectors[0][0], 0.6)
        self.assertAlmostEqual(vectors[0][1], 0.8)
        self.assertEqual(vectors[1], array("f", [-1, 0]))
        redirect_handler = self.opener_factory.call_args.args[1]
        self.assertIsNone(redirect_handler.redirect_request(None, None, 307, "", {}, "https://other.test"))

    def test_invalid_vectors_and_http_failure_raise_embedding_error(self):
        for vectors in ([], [[0, 0], [1, 0]], [[1, 0], [1]], [[float("nan"), 1], [1, 0]], [[1, 0], [True, 0]]):
            with self.subTest(vectors=vectors):
                self.fake_response(json.dumps({"embeddings": vectors}).encode())
                with self.assertRaises(EmbeddingError):
                    self.client.embed(["Вопрос", "Контекст"])
        self.open.side_effect = URLError("not listening")
        with self.assertRaises(EmbeddingError):
            self.client.embed(["Вопрос"])

    def test_limits_requested_batch_and_read(self):
        for texts in ("text", [], [" "], ["OK"] * 65):
            with self.subTest(texts=texts):
                with self.assertRaises(EmbeddingError):
                    self.client.embed(texts)
        self.open.assert_not_called()
        with patch("embeddings.MAX_RESPONSE_BYTES", 10):
            self.fake_response(b'{"embeddings":[[1,0]]}')
            with self.assertRaisesRegex(EmbeddingError, "Слишком большой ответ"):
                self.client.embed(["Вопрос"])

    def test_vector_bytes_are_portable(self):
        expected = pack("<2f", 0.5, -1.0)
        vector = array("f", [0.5, -1.0])
        self.assertEqual(pack_embedding(vector), expected)
        self.assertEqual(unpack_embedding(expected), vector)
