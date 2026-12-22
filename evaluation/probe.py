"""Последовательные измерения. Ввод — questions.json, вывод — JSON без адреса стенда."""

from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPException
import json
import os
import sys
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def questions(dataset):
    result = {}
    for case in dataset["cases"]:
        key = case["id"]
        if not isinstance(key, str) or not key.strip() or key != key.strip():
            raise ValueError("Пустой ID или пробелы по краям ID")
        if key in result or key == "_first" or key.endswith(".p"):
            raise ValueError("Повтор или зарезервированный ID: " + key)
        result[key] = case["question"]
        if "paraphrase" in case:
            result[key + ".p"] = case["paraphrase"]
    return result


def query(base, path, question=None):
    data = None if question is None else json.dumps({"question": question}).encode()
    req = Request(base + path, data=data, headers={"Content-Type": "application/json"})
    with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=180) as response:
        return json.load(response)


def measure(target, raw):
    kb = target == "kb"
    base = os.environ.get("EMSTUDIO_BASE", "http://127.0.0.1:" + ("8000" if kb else "5689")).rstrip("/")
    path = "/kb/search" if kb else "/webhook/emstudio-help"
    items = list(questions(json.loads(raw)).items())
    if not kb:
        # Keep the first call separate. The scored run starts with the same question.
        items.insert(0, ("_first", items[0][1]))
    report = {"target": target, "started": datetime.now(timezone.utc).isoformat(),
              "dataset_sha256": sha256(raw).hexdigest(), "rows": {}}
    if kb:
        report["status"] = query(base, "/kb/status")
    for key, question in items:
        start = time.monotonic()
        try:
            body = query(base, path, question)
            fields = ("index", "retrieval", "candidates", "direct_answer") if kb else (
                "mode", "answer_kind", "model_used", "answer", "index", "retrieval", "sources", "notice")
            row = {k: body[k] for k in fields if k in body}
        except HTTPError as exc:
            row = {"error": f"HTTP {exc.code}"}
        except (OSError, ValueError, HTTPException, TypeError) as exc:
            row = {"error": type(exc).__name__}
        row["ms"] = round((time.monotonic() - start) * 1000)
        report["rows"][key] = row
        if row.get("error"):
            print(key, row["error"], file=sys.stderr)
    return report


if __name__ == "__main__":
    if sys.argv[1:] not in (["kb"], ["webhook"]):
        sys.exit("probe.py kb|webhook < questions.json")
    result = measure(sys.argv[1], sys.stdin.buffer.read())
    print(json.dumps(result, ensure_ascii=False))
    if any("error" in row for row in result["rows"].values()):
        sys.exit(1)
