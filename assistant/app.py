"""Internal data access for the three n8n workflows. No conversation state is kept here."""

from dataclasses import dataclass
from http import HTTPStatus
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import sqlite3
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, HTTPRedirectHandler, build_opener

from demo_tool import read_demo_run
from embeddings import EmbeddingClient
from knowledge_store import KnowledgeStore


INDEX_BODY_LIMIT = 8 * 1024 * 1024
QUESTION_BODY_LIMIT = 64 * 1024
PROXY_PATH = "/llm/chat/completions"


class NoRedirect(HTTPRedirectHandler):
    """Keep the upstream key on the single origin configured by the operator."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class ModelSettings:
    endpoint: str
    model: str
    timeout: float
    key: str

    @classmethod
    def from_environment(cls):
        base = os.environ.get("LLM_BASE_URL", "").strip().rstrip("/")
        model = os.environ.get("LLM_MODEL", "").strip()
        if bool(base) != bool(model):
            raise ValueError("Укажите LLM_BASE_URL и LLM_MODEL вместе.")
        if base:
            url = urlsplit(base)
            if (url.scheme not in {"http", "https"} or not url.hostname
                    or url.username is not None or url.password is not None or url.query or url.fragment):
                raise ValueError("LLM_BASE_URL должен быть адресом HTTP(S) без пароля и параметров запроса.")
        timeout = float(os.environ.get("LLM_TIMEOUT_SECONDS", "90"))
        if not 1 <= timeout <= 160:
            raise ValueError("LLM_TIMEOUT_SECONDS должен быть в диапазоне 1–160.")
        return cls(base + "/chat/completions" if base else "", model, timeout,
                   os.environ.get("LLM_API_KEY", ""))

    def public_config(self):
        configured = bool(self.endpoint)
        transport = "authenticated_proxy" if self.key else "direct"
        endpoint = "http://assistant:8000" + PROXY_PATH if self.key else self.endpoint
        return {"enabled": configured, "model": self.model, "timeout_ms": int(self.timeout * 1000),
                "transport": transport if configured else "disabled",
                "endpoint": endpoint if configured else None}

    def forward(self, payload):
        if not self.key or not self.endpoint:
            raise ValueError("Транспорт с серверным ключом не настроен.")
        if payload.get("model") != self.model or not isinstance(payload.get("messages"), list):
            raise ValueError("Укажите настроенную модель и массив messages.")
        request = Request(self.endpoint, data=json.dumps(payload).encode(), headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + self.key,
        })
        with build_opener(NoRedirect()).open(request, timeout=self.timeout) as response:
            body = response.read(1024 * 1024 + 1)
        if len(body) > 1024 * 1024:
            raise ValueError("Слишком большой ответ модели.")
        return json.loads(body)


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, value):
        body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        store = self.server.store
        try:
            if self.path == "/health":
                data = {"status": "ok", **store.status()}
            elif self.path == "/kb/status":
                status = store.status()
                data = {**status, "semantic_status": store.semantic_status(status["version"])}
            elif self.path == "/kb/documents":
                data = store.documents()
            elif self.path == "/config":
                data = self.server.model_settings.public_config()
            elif self.path == "/tools/demo/last-run":
                data = read_demo_run()
            else:
                return self.send_json(404, {"error": "Неизвестный путь."})
        except (OSError, sqlite3.Error, ValueError) as error:
            logging.warning("Data read failed on %s (%s)", self.path, type(error).__name__)
            return self.send_json(503, {"error": "Не удалось прочитать локальные данные."})
        self.send_json(200, data)

    def do_POST(self):
        store = self.server.store
        routes = {"/kb/prepare": store.prepare, "/kb/publish": store.publish,
                  "/kb/search": store.find, PROXY_PATH: self.server.model_settings.forward}
        if self.path not in routes:
            return self.send_json(404, {"error": "Неизвестный путь."})
        if self.headers.get_content_type() != "application/json":
            return self.send_json(415, {"error": "Ожидается application/json."})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            limit = INDEX_BODY_LIMIT if self.path in {"/kb/prepare", "/kb/publish"} else QUESTION_BODY_LIMIT
            if size > limit:
                return self.send_json(413, {"error": "Слишком большой запрос."})
            if size <= 0:
                raise ValueError("Ожидается непустое тело запроса.")
            payload = json.loads(self.rfile.read(size).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Ожидается объект JSON.")
        except (UnicodeError, ValueError):
            return self.send_json(400, {"error": "Ожидается непустой объект JSON в UTF-8."})
        try:
            result = routes[self.path](payload)
        except (ValueError, TypeError, KeyError) as error:
            if self.path == PROXY_PATH:
                return self.send_json(502, {"error": "Модель не вернула ожидаемый JSON."})
            return self.send_json(400, {"error": str(error)})
        except (OSError, sqlite3.Error, HTTPException, URLError) as error:
            logging.warning("Request failed on %s (%s)", self.path, type(error).__name__)
            return self.send_json(503, {"error": "Источник данных временно недоступен."})
        self.send_json(HTTPStatus.OK, result)


def main():
    source = os.environ.get("KNOWLEDGE_DIR", Path(__file__).resolve().parent.parent / "knowledge")
    database = os.environ.get("KB_DB_PATH", "/data/knowledge.sqlite3")
    try:
        embedding_client = EmbeddingClient.from_environment()
    except ValueError as error:
        logging.warning("Invalid embedding settings; using lexical search: %s", error)
        embedding_client = None
    with ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 8000))), Handler) as server:
        server.model_settings = ModelSettings.from_environment()
        server.store = KnowledgeStore(source, database, embedding_client=embedding_client)
        try:
            server.serve_forever()
        finally:
            server.store.close()


if __name__ == "__main__":
    main()
