"""Embeddings from the operator-configured Ollama instance."""

from array import array
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPException
import json
from math import hypot, isfinite
import os
import sys
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


MAX_BATCH_SIZE = 64
MAX_DIMENSIONS = 4096
MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class EmbeddingError(RuntimeError):
    """Ollama could not provide usable embeddings."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class EmbeddingClient:
    endpoint: str
    model: str
    timeout: float = 30.0

    @classmethod
    def from_environment(cls) -> "EmbeddingClient | None":
        base = os.environ.get("EMBEDDING_BASE_URL", "").strip()
        model = os.environ.get("EMBEDDING_MODEL", "").strip()
        if not base and not model:
            return None
        if not base or not model:
            raise ValueError("Укажите EMBEDDING_BASE_URL и EMBEDDING_MODEL вместе.")

        try:
            url = urlsplit(base)
            port = url.port
        except ValueError:
            raise ValueError("Проверьте адрес и порт EMBEDDING_BASE_URL.") from None
        if (url.scheme not in {"http", "https"} or not url.hostname or port == 0
                or url.username is not None or url.password is not None
                or "?" in base or "#" in base or "\\" in base
                or any(char.isspace() or ord(char) < 32 for char in base)):
            raise ValueError("EMBEDDING_BASE_URL должен быть адресом HTTP(S) без пароля и параметров запроса.")
        return cls(base.rstrip("/") + "/api/embed", model)

    @property
    def identity(self) -> str:
        key = json.dumps([self.endpoint, self.model], separators=(",", ":"))
        return sha256(key.encode("utf-8")).hexdigest()

    def embed(self, texts: list[str], *, timeout: float | None = None) -> list[array]:
        if (not isinstance(texts, list) or not 1 <= len(texts) <= MAX_BATCH_SIZE
                or any(not isinstance(text, str) or not text.strip() for text in texts)):
            raise EmbeddingError("Ожидается от 1 до 64 непустых текстов для эмбеддингов.")

        try:
            payload = json.dumps({"model": self.model, "input": texts, "truncate": False}, ensure_ascii=False).encode("utf-8")
            if len(payload) > MAX_REQUEST_BYTES:
                raise EmbeddingError("Слишком большой запрос эмбеддингов.")
            request = Request(self.endpoint, data=payload, headers={"Content-Type": "application/json"})
            opener = build_opener(ProxyHandler({}), _NoRedirect())
            with opener.open(request, timeout=self.timeout if timeout is None else timeout) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise EmbeddingError("Слишком большой ответ Ollama.")
            result = json.loads(body)
        except (OSError, HTTPException, ValueError, RecursionError) as error:
            raise EmbeddingError("Не удалось получить эмбеддинги от Ollama.") from error

        vectors = result.get("embeddings") if isinstance(result, dict) else None
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise EmbeddingError("Ollama вернул неверное количество эмбеддингов.")
        embeddings = [_normalize(vector) for vector in vectors]
        if any(len(vector) != len(embeddings[0]) for vector in embeddings):
            raise EmbeddingError("Размерности эмбеддингов в ответе Ollama различаются.")
        return embeddings


def _normalize(raw: list) -> array:
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_DIMENSIONS:
        raise EmbeddingError("Эмбеддинг Ollama имеет неверную размерность.")
    if any(type(value) not in (int, float) for value in raw):
        raise EmbeddingError("Эмбеддинг Ollama должен состоять из действительных чисел.")
    try:
        values = [float(value) for value in raw]
    except OverflowError as error:
        raise EmbeddingError("Эмбеддинг Ollama содержит недопустимое число.") from error
    if not all(map(isfinite, values)):
        raise EmbeddingError("Эмбеддинг Ollama содержит недопустимое число.")
    magnitude = hypot(*values)
    if not isfinite(magnitude) or magnitude == 0:
        raise EmbeddingError("Эмбеддинг Ollama имеет недопустимую длину.")
    return array("f", (value / magnitude for value in values))


def pack_embedding(vector: array) -> bytes:
    if sys.byteorder != "little":
        vector = array("f", vector)
        vector.byteswap()
    return vector.tobytes()


def unpack_embedding(blob: bytes) -> array:
    vector = array("f")
    vector.frombytes(blob)
    if sys.byteorder != "little":
        vector.byteswap()
    return vector
