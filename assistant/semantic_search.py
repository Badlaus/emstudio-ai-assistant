"""Optional local semantic search over the published SQLite fragments."""

from contextlib import closing
from dataclasses import dataclass
from heapq import nlargest
from hashlib import sha256
import json
import logging
from operator import mul
from pathlib import Path
import re
import sqlite3
from threading import Event, Thread

from embeddings import EmbeddingError, pack_embedding, unpack_embedding
from search import Passage, terms


SCHEMA = """
CREATE TABLE IF NOT EXISTS semantic_state (
  singleton INTEGER PRIMARY KEY CHECK(singleton=1), cache_key TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS semantic_vectors (
  fragment INTEGER PRIMARY KEY, vector BLOB NOT NULL
);
"""
BATCH_SIZE = 32
RETRY_SECONDS = 30
SEARCH_TIMEOUT = 2.5
MIN_SIMILARITY = 0.56
TOUCHSTONE_EXTENSION = re.compile(r"(?<![\w])\.?[syz](?:[1-9]\d*|n)p(?![\w])", re.IGNORECASE)


@dataclass(frozen=True)
class Snapshot:
    version: str
    entries: tuple
    dimensions: int
    passages_by_id: dict[str, Passage]


def semantic_question(question):
    # The manual often uses .sNp for the entire family of Touchstone files.
    question = TOUCHSTONE_EXTENSION.sub("Touchstone", question)
    if "touchstone" in terms(question) and not terms("файл") & terms(question):
        question = re.sub(r"\btouchstone\b", "файл Touchstone", question, flags=re.IGNORECASE)
    return question


def semantic_rank(question, entries, vector, limit, collection="all"):
    query_terms = terms(question)
    identifiers = {term for term in query_terms if re.fullmatch(r"[a-z][a-z0-9]+", term)}
    hits = []
    for passage, stored in entries:
        if collection in {"help", "domain"} and passage.collection != collection:
            continue
        passage_terms = passage.heading_terms | passage.body_terms
        if not identifiers.issubset(passage_terms) or not query_terms & passage.body_terms:
            continue
        similarity = sum(map(mul, stored, vector))
        if similarity >= MIN_SIMILARITY:
            hits.append((passage, similarity))
    return nlargest(limit, hits, key=lambda hit: hit[1])


def combine_rankings(question, lexical, semantic, continuation, limit):
    """Fuse ranks with a preference for exact lexical matches."""
    lexical_scores = {passage.fragment_id: score for passage, score in lexical}
    semantic_scores = {passage.fragment_id: score for passage, score in semantic}
    passages = {}
    positions = {}
    for ranking, weight in ((lexical, 1.0), (semantic, 0.85)):
        for rank, (passage, _) in enumerate(ranking, 1):
            key = passage.fragment_id
            passages[key] = passage
            positions[key] = positions.get(key, 0.0) + weight / (5 + rank)
    ordered = sorted(positions, key=positions.__getitem__, reverse=True)
    if lexical:
        first = lexical[0][0]
        if terms(question).issubset(first.heading_terms | first.body_terms):
            ordered.remove(first.fragment_id)
            ordered.insert(0, first.fragment_id)
    if ordered and ordered[0] in semantic_scores:
        following = continuation(passages[ordered[0]])
        if following and following.fragment_id not in ordered[:limit]:
            key = following.fragment_id
            if key in ordered:
                ordered.remove(key)
            passages[key] = following
            ordered.insert(1, key)
    return [(passages[key], lexical_scores.get(key), semantic_scores.get(key)) for key in ordered[:limit]]


class SemanticIndex:
    def __init__(self, db_path: Path, client):
        self._db_path = db_path
        self._client = client
        self._snapshot = None
        self._building_state = "indexing"
        self._refresh_requested = Event()
        self._stop_requested = Event()
        self._worker = Thread(target=self._refresh_loop, name="semantic-index", daemon=True)
        with closing(self._connect()) as db:
            db.executescript(SCHEMA)

    def start(self):
        self._worker.start()

    def close(self):
        self._stop_requested.set()
        self._refresh_requested.set()
        self._worker.join()

    def request_refresh(self):
        self._building_state = "indexing"
        self._refresh_requested.set()

    def status(self, version):
        snapshot = self._snapshot
        return "ready" if snapshot and snapshot.version == version else self._building_state

    def find(self, question, version, limit, collection="all"):
        snapshot = self._snapshot
        if not snapshot or snapshot.version != version:
            return self._building_state, []
        query = semantic_question(question)
        try:
            vector, = self._client.embed([query], timeout=SEARCH_TIMEOUT)
        except EmbeddingError:
            return "unavailable", []
        if len(vector) != snapshot.dimensions:
            return "unavailable", []
        return "ready", semantic_rank(query, snapshot.entries, vector, limit, collection)

    def continuation(self, passage, version):
        # Include the first step when an excerpt ends by introducing a list.
        snapshot = self._snapshot
        if not snapshot or snapshot.version != version or not passage.quote.endswith(":"):
            return None
        section, _, number = passage.fragment_id.rpartition(":")
        following = snapshot.passages_by_id.get(f"{section}:{int(number) + 1}")
        if following and following.quote.startswith(("• ", "- ", "1. ")):
            return following
        return None

    def _connect(self):
        return sqlite3.connect(str(self._db_path), timeout=5)

    @staticmethod
    def _current_version(db):
        return json.loads(db.execute("SELECT status FROM current_index WHERE singleton=1").fetchone()[0])["version"]

    def _refresh_loop(self):
        while not self._stop_requested.is_set():
            try:
                self._refresh()
            except (EmbeddingError, OSError, ValueError, sqlite3.Error) as error:
                if self._building_state != "unavailable":
                    logging.warning("Semantic index unavailable (%s); using lexical search", type(error).__name__)
                self._building_state = "unavailable"
            self._refresh_requested.wait(RETRY_SECONDS)
            self._refresh_requested.clear()

    def _refresh(self):
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            version = self._current_version(db)
            if self._snapshot and self._snapshot.version == version:
                return
            cache_key = sha256(f"1\n{self._client.identity}\n{version}".encode()).hexdigest()
            rows = db.execute("""
                SELECT id, title, url, quote, local_anchor, heading_terms, body_terms, fragment_id, collection, page
                FROM fragments ORDER BY id
            """).fetchall()
            stored = db.execute("SELECT cache_key FROM semantic_state WHERE singleton=1").fetchone()
            cached = db.execute("SELECT fragment, vector FROM semantic_vectors ORDER BY fragment").fetchall() if (
                stored == (cache_key,)
            ) else []
        vectors = self._read_cache(rows, cached)
        if vectors is None:
            self._building_state = "indexing"
            vectors = self._build(rows, version)
            if vectors is None or not self._publish(rows, vectors, version, cache_key):
                return
        entries = tuple(
            (Passage(title, url, quote, anchor, set(json.loads(heading)), set(json.loads(body)),
                     fragment_id, collection, page), vector)
            for (_, title, url, quote, anchor, heading, body, fragment_id, collection, page), vector in zip(rows, vectors)
        )
        self._snapshot = Snapshot(version, entries, len(vectors[0]), {p.fragment_id: p for p, _ in entries})
        self._building_state = "indexing"
        logging.info("Semantic index ready: %s fragments", len(entries))

    @staticmethod
    def _read_cache(rows, cached):
        if not cached or [row[0] for row in rows] != [row[0] for row in cached]:
            return None
        try:
            vectors = [unpack_embedding(blob) for _, blob in cached]
        except ValueError:
            return None
        return vectors if vectors[0] and all(len(v) == len(vectors[0]) for v in vectors) else None

    def _build(self, rows, version):
        vectors = []
        with closing(self._connect()) as db:
            for start in range(0, len(rows), BATCH_SIZE):
                if self._stop_requested.is_set() or self._current_version(db) != version:
                    return None
                batch = rows[start:start + BATCH_SIZE]
                vectors.extend(self._client.embed([f"{row[1]}\n{row[3]}" for row in batch]))
                if len(vectors[-1]) != len(vectors[0]):
                    raise EmbeddingError("Размерность векторов изменилась при индексации.")
        return vectors or None

    def _publish(self, rows, vectors, version, cache_key):
        packed = [(row[0], pack_embedding(vector)) for row, vector in zip(rows, vectors)]
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self._current_version(db) != version:
                return False
            db.execute("DELETE FROM semantic_vectors")
            db.executemany("INSERT INTO semantic_vectors VALUES (?, ?)", packed)
            db.execute("REPLACE INTO semantic_state VALUES (1, ?)", (cache_key,))
        return True
