"""Persistent SQLite index. Readers see one complete published generation."""

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
import math
from pathlib import Path
import re
import sqlite3

from search import Passage, excerpts, rank, source_url, terms
from semantic_search import SemanticIndex, combine_rankings


INDEX_FORMAT_VERSION = 2
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_DOCUMENTS = 256
MAX_SECTIONS = 4096
MAX_FRAGMENTS = 12000

SCHEMA = """
CREATE TABLE IF NOT EXISTS current_index (singleton INTEGER PRIMARY KEY CHECK(singleton=1), status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS prepared (
  singleton INTEGER PRIMARY KEY CHECK(singleton=1), source_version TEXT NOT NULL, digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fragments (
  id INTEGER PRIMARY KEY, fragment_id TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
  url TEXT NOT NULL, local_anchor TEXT NOT NULL, quote TEXT NOT NULL,
  heading_terms TEXT NOT NULL, body_terms TEXT NOT NULL,
  collection TEXT NOT NULL DEFAULT 'help', page INTEGER
);
CREATE TABLE IF NOT EXISTS postings (
  term TEXT NOT NULL, fragment INTEGER NOT NULL, PRIMARY KEY(term, fragment)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS weights (term TEXT PRIMARY KEY, weight REAL NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS diagnostics (
  fragment_id TEXT PRIMARY KEY, symptom TEXT NOT NULL, action TEXT NOT NULL, match_key TEXT
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS diagnostics_match ON diagnostics(match_key);
"""


def annotated_excerpts(text):
    """Only a full row below the diagnostic header supplies an authored instruction."""
    for paragraph in re.split(r"\n\s*\n", text):
        rows = paragraph.splitlines()
        if not rows or rows[0].strip() != "Признак | Проверка и исправление" or not all(" | " in row for row in rows):
            for quote in excerpts(paragraph):
                yield quote, None
            continue
        for index, row in enumerate(rows):
            cells = [cell.strip() for cell in row.split(" | ")]
            for quote in excerpts(row):
                diagnostic = None
                if index > 0 and len(cells) == 2 and all(cells) and quote == row.strip():
                    diagnostic = {"symptom": cells[0], "action": cells[1]}
                yield quote, diagnostic


def symptom_key(text):
    # Permit the common framing of a support question. Keep qualifiers such as
    # the screen, model type or a second symptom out of an exact FAQ match.
    phrase = re.sub(r"\bчто\s+делать\b", "", text.casefold().replace("ё", "е"))
    words = terms(phrase) - terms("кнопка")
    if len(words) < 2:
        return None
    # Lexical retrieval drops negations. For a direct answer even moving «не»
    # to another word can reverse the meaning; require the same construction.
    tokens = re.findall(r"\w+", phrase)
    qualifiers = [(token, tokens[i + 1] if i + 1 < len(tokens) else "")
                  for i, token in enumerate(tokens) if token in {"не", "нет", "ни", "без", "только", "до", "после"}]
    return json.dumps([sorted(words), qualifiers], ensure_ascii=False)


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(encoded).hexdigest()


def flatten(documents):
    rows = []
    for doc in documents:
        collection = doc.get("collection", "help")
        for number, section in enumerate(doc["sections"], 1):
            title = section["title"].strip()
            rows.append({
                "document_id": doc["id"], "ordinal": number,
                "title": title if title.startswith(doc["title"]) else f"{doc['title']} — {title}",
                "heading": title, "url": section.get("url") or doc["url"],
                "local_anchor": section.get("local_anchor", ""), "text": section["text"],
                "collection": collection, "page": section.get("page"),
            })
    return rows


def question_text(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("question"), str):
        raise ValueError("Ожидается поле question со строкой.")
    question = payload["question"].strip()
    if not 1 <= len(question) <= 2000:
        raise ValueError("Вопрос должен содержать от 1 до 2000 символов.")
    return question


class KnowledgeStore:
    def __init__(self, directory, db_path, *, embedding_client=None):
        self.directory = Path(directory)
        self.db_path = Path(db_path)
        self.semantic = None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            self._ensure_columns(db)
            initialized = db.execute("SELECT status FROM current_index").fetchone()
        if not initialized:
            batch = self.documents()
            plan = self.prepare({"source_version": batch["source_version"], "sections": flatten(batch["documents"])})
            self.publish(plan, origin="bootstrap")
        else:
            status = json.loads(initialized[0])
            if status.get("format_version", 1) < INDEX_FORMAT_VERSION:
                self._migrate(status["source_version"])
        if embedding_client:
            self.semantic = SemanticIndex(self.db_path, embedding_client)
            self.semantic.start()

    def close(self):
        if self.semantic:
            self.semantic.close()

    def _migrate(self, published_source):
        # Working installations can run without the original files. Upgrade
        # only the representation of exactly the source already in service.
        try:
            snapshot = self.documents()
            if snapshot["source_version"] != published_source:
                return
            plan = self._build(flatten(snapshot["documents"]), published_source)
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                live = self._status(db)
                if live.get("format_version", 1) >= INDEX_FORMAT_VERSION or live["source_version"] != published_source:
                    return
                if self.documents()["source_version"] == published_source:
                    self._replace(db, plan, digest(plan), origin="migration")
        except (OSError, ValueError, RecursionError, sqlite3.Error) as error:
            logging.warning("Keeping published index; format upgrade deferred (%s)", type(error).__name__)

    def _connect(self):
        return sqlite3.connect(str(self.db_path), timeout=30)

    @staticmethod
    def _ensure_columns(db):
        columns = {row[1] for row in db.execute("PRAGMA table_info(fragments)")}
        if "collection" not in columns:
            db.execute("ALTER TABLE fragments ADD COLUMN collection TEXT NOT NULL DEFAULT 'help'")
        if "page" not in columns:
            db.execute("ALTER TABLE fragments ADD COLUMN page INTEGER")

    def documents(self):
        # The API lists imports from this one directory. Input cannot select a path.
        files = sorted(p for p in self.directory.glob("*.json") if p.is_file() and not p.is_symlink())
        if not 1 <= len(files) <= MAX_DOCUMENTS:
            raise ValueError("Не найден допустимый набор файлов справки.")
        total_bytes = 0
        total_sections = 0
        documents = []
        for path in files:
            with path.open("rb") as stream:
                raw = stream.read(MAX_SOURCE_BYTES - total_bytes + 1)
            total_bytes += len(raw)
            if total_bytes > MAX_SOURCE_BYTES:
                raise ValueError("Файлы базы знаний превышают допустимый размер.")
            doc = json.loads(raw.decode("utf-8"))
            if not isinstance(doc, dict) or not isinstance(doc.get("title"), str) or not doc["title"].strip():
                raise ValueError(f"Не указан строковый заголовок статьи в {path.name}")
            collection = doc.get("collection", "help")
            if collection not in {"help", "domain"}:
                raise ValueError(f"Недопустимая коллекция {collection!r} в {path.name}")
            if collection == "domain":
                url = ""
            else:
                url = source_url(doc.get("url"))
            sections = doc.get("sections")
            if not isinstance(sections, list) or not sections or total_sections + len(sections) > MAX_SECTIONS:
                raise ValueError(f"Некорректное количество подразделов в {path.name}")
            total_sections += len(sections)
            cleaned = []
            for section in sections:
                if not isinstance(section, dict):
                    raise ValueError(f"Некорректный подраздел в {path.name}")
                title, text = section.get("title"), section.get("text")
                if not isinstance(title, str) or not title.strip() or not isinstance(text, str) or not text.strip():
                    raise ValueError(f"Пустой заголовок или текст в {path.name}")
                anchor = section.get("local_anchor", "")
                if not isinstance(anchor, str):
                    raise ValueError(f"Некорректный якорь подраздела в {path.name}")
                if collection == "domain":
                    section_url = ""
                else:
                    section_url = source_url(section.get("url") or url)
                page = section.get("page")
                if page is not None and (not isinstance(page, int) or isinstance(page, bool)):
                    raise ValueError(f"Некорректный номер страницы в {path.name}")
                cleaned.append({
                    "title": title, "text": text, "url": section_url,
                    "local_anchor": anchor, "page": page,
                })
            documents.append({"id": path.name, "title": doc["title"], "url": url,
                              "collection": collection, "sections": cleaned})
        return {"documents": documents, "source_version": digest(flatten(documents))}

    def prepare(self, payload):
        if not isinstance(payload, dict) or not isinstance(payload.get("sections"), list):
            raise ValueError("Ожидается массив sections.")
        sections = payload["sections"]
        if not 1 <= len(sections) <= MAX_SECTIONS:
            raise ValueError("Некорректное количество подразделов.")
        version = self.documents()["source_version"]
        if payload.get("source_version") != version or digest(sections) != version:
            raise ValueError("Набор подразделов не совпадает с текущими файлами. Начните индексацию заново.")

        build = self._build(sections, version)
        # Register the exact complete manifest before n8n transfers it to publish.
        with closing(self._connect()) as db, db:
            db.execute("REPLACE INTO prepared VALUES(1, ?, ?)", (version, digest(build)))
        return build

    @staticmethod
    def _build(sections, version):
        fragments = []
        for section in sections:
            headings = sorted(terms(section["heading"]))
            for number, (quote, diagnostic) in enumerate(annotated_excerpts(section["text"]), 1):
                fragment = {
                    "fragment_id": f"{section['document_id']}:{section['ordinal']}:{number}",
                    "section_id": f"{section['document_id']}:{section['ordinal']}",
                    "title": section["title"], "url": section["url"], "local_anchor": section["local_anchor"],
                    "quote": quote, "heading_terms": headings, "body_terms": sorted(terms(quote)),
                    "collection": section.get("collection", "help"), "page": section.get("page"),
                }
                if diagnostic:
                    fragment["diagnostic"] = diagnostic
                fragments.append(fragment)
        if not 1 <= len(fragments) <= MAX_FRAGMENTS:
            raise ValueError("Некорректное количество фрагментов.")
        return {
            "format_version": INDEX_FORMAT_VERSION, "source_version": version,
            "documents": len({s["document_id"] for s in sections}), "sections": len(sections), "fragments": fragments,
        }

    def publish(self, payload, *, origin="workflow"):
        if not isinstance(payload, dict) or not isinstance(payload.get("fragments"), list):
            raise ValueError("Ожидается подготовленный индекс с массивом fragments.")
        if payload.get("format_version") != INDEX_FORMAT_VERSION:
            raise ValueError("Формат индекса изменился. Начните индексацию заново.")
        if not 1 <= len(payload["fragments"]) <= MAX_FRAGMENTS:
            raise ValueError("Некорректное количество фрагментов.")
        version = digest(payload)
        with closing(self._connect()) as db, db:
            # The single write transaction includes the manifest check, all tables
            # and activation. WAL lets searches continue using their old snapshot.
            db.execute("BEGIN IMMEDIATE")
            if origin == "bootstrap" and db.execute("SELECT 1 FROM current_index").fetchone():
                return self._status(db)
            expected = db.execute("SELECT source_version, digest FROM prepared WHERE singleton=1").fetchone()
            if expected != (payload.get("source_version"), version):
                raise ValueError("Передан неполный или неподготовленный индекс.")
            if self.documents()["source_version"] != expected[0]:
                raise ValueError("Справка изменилась после подготовки. Начните индексацию заново.")
            status = self._replace(db, payload, version, origin)
        if self.semantic:
            self.semantic.request_refresh()
        return status

    @staticmethod
    def _replace(db, payload, version, origin):
        fragments = payload["fragments"]
        for table in ("diagnostics", "postings", "weights", "fragments"):
            db.execute(f"DELETE FROM {table}")
        section_terms = {}
        diagnostic_rows = 0
        for position, row in enumerate(fragments, 1):
            db.execute("INSERT INTO fragments VALUES(?,?,?,?,?,?,?,?,?,?)", (
                position, row["fragment_id"], row["title"], row["url"], row["local_anchor"], row["quote"],
                json.dumps(row["heading_terms"], ensure_ascii=False), json.dumps(row["body_terms"], ensure_ascii=False),
                row.get("collection", "help"), row.get("page"),
            ))
            tokens = set(row["heading_terms"]) | set(row["body_terms"])
            db.executemany("INSERT INTO postings VALUES(?,?)", ((term, position) for term in tokens))
            section_terms.setdefault(row["section_id"], set()).update(tokens)
            if diagnostic := row.get("diagnostic"):
                symptom = diagnostic["symptom"]
                db.execute("INSERT INTO diagnostics VALUES(?,?,?,?)", (
                    row["fragment_id"], symptom, diagnostic["action"], symptom_key(symptom),
                ))
                diagnostic_rows += 1
        frequency = Counter(term for words in section_terms.values() for term in words)
        db.executemany("INSERT INTO weights VALUES(?,?)", (
            (term, 1 + math.log((payload["sections"] + 1) / (count + 1))) for term, count in frequency.items()
        ))
        status = {
            "documents": payload["documents"], "sections": payload["sections"], "fragments": len(fragments),
            "format_version": INDEX_FORMAT_VERSION, "diagnostic_rows": diagnostic_rows,
            "version": version, "source_version": payload["source_version"], "origin": origin,
            "published_at": datetime.now(timezone.utc).isoformat(),
        }
        db.execute("REPLACE INTO current_index VALUES(1,?)", (json.dumps(status),))
        return status

    @staticmethod
    def _status(db):
        return json.loads(db.execute("SELECT status FROM current_index WHERE singleton=1").fetchone()[0])

    def status(self):
        with closing(self._connect()) as db:
            return self._status(db)

    def semantic_status(self, version):
        return self.semantic.status(version) if self.semantic else "disabled"

    @property
    def sections(self):
        return self.status()["sections"]

    def _ranked(self, question, limit, collection="all"):
        tokens = sorted(terms(question))
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            status = self._status(db)
            if not tokens:
                return [], status, None
            marks = ",".join("?" for _ in tokens)
            weights = dict(db.execute(f"SELECT term, weight FROM weights WHERE term IN ({marks})", tokens))
            collection_filter = " AND collection = ?" if collection in {"help", "domain"} else ""
            rows = db.execute(f"""
                SELECT title, url, quote, local_anchor, heading_terms, body_terms, fragment_id, collection, page
                FROM fragments WHERE id IN (SELECT fragment FROM postings WHERE term IN ({marks}))
                {collection_filter}
                ORDER BY id
            """, tokens + ([collection] if collection_filter else []))
            passages = (Passage(title, url, quote, anchor, set(json.loads(heading)), set(json.loads(body)),
                                fid, collection, page)
                        for title, url, quote, anchor, heading, body, fid, collection, page in rows)
            ranked = rank(question, passages, weights, limit)
            direct = None
            if ranked and (len(ranked) == 1 or ranked[0][1] > ranked[1][1]) and (key := symptom_key(question)):
                # Even if a duplicate fell outside the top four candidates it
                # must prevent automatic selection of one of the instructions.
                matches = db.execute(
                    "SELECT fragment_id, action FROM diagnostics WHERE match_key=? LIMIT 2", (key,),
                ).fetchall()
                if len(matches) == 1 and matches[0][0] == ranked[0][0].fragment_id:
                    direct = {"fragment_id": matches[0][0], "text": matches[0][1]}
            return ranked, status, direct

    def search(self, question, limit=4):
        return [p for p, _ in self._ranked(question_text({"question": question}), limit)[0]]

    def find(self, payload):
        question = question_text(payload)
        collection = payload.get("collection", "all") if isinstance(payload, dict) else "all"
        if collection not in {"help", "domain", "all"}:
            collection = "all"
        limit = 4
        lexical, status, direct = self._ranked(question, limit, collection)
        semantic_status = self.semantic_status(status["version"])
        mode = "lexical"
        ranked = [(passage, score, None) for passage, score in lexical]
        if self.semantic and not direct and terms(question) and semantic_status == "ready":
            semantic_status, semantic = self.semantic.find(question, status["version"], limit * 2, collection)
            if semantic_status == "ready":
                mode = "hybrid"
                ranked = combine_rankings(
                    question, lexical, semantic,
                    lambda passage: self.semantic.continuation(passage, status["version"]), limit,
                )

        candidates = []
        for pos, (passage, score, similarity) in enumerate(ranked, 1):
            candidate = {**passage.source(), "id": pos, "fragment_id": passage.fragment_id}
            if score is not None:
                candidate["score"] = round(score, 4)
            if similarity is not None:
                candidate["semantic_score"] = round(similarity, 4)
            match = "semantic" if score is None else ("hybrid" if similarity is not None else "lexical")
            candidates.append({**candidate, "match": match})
        result = {"index": status, "candidates": candidates,
                  "retrieval": {"mode": mode, "semantic_status": semantic_status}}
        if direct:
            result["direct_answer"] = direct
        return result
