"""Small, deterministic Russian-language index for versioned help excerpts."""

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import json
import math
import re
from urllib.parse import urlparse


TOKEN = re.compile(r"[a-zа-яё0-9]+", re.I)
STOPWORDS = set("""
    а без бы был была были было в вам ваш ваши весь во вот все где да даже для до
    его ее если еще же за зачем и из или им имею их к как какая какие каким какой
    каком какую когда который ли либо мне могу может можно мой моя мы на над надо
    найти нам наш не него нее нет но ну нужен нужна нужны нужно о об однако он она
    они от ответ по под пожалуйста подскажи покажи помоги почему при про расскажи
    расскажите с сам себя скольких со справка такое так там тебя тем то того тоже
    только том тут ты у уже уметь узнать чем через что чтобы чью эта эти этих это
    этот я emstudio сапр система системе программе программа объясни расскажите
    работает работают устроен называется the a is how to in
""".split())

# Normalize common action nouns and common queries phrased with an infinitive.
ALIASES = {
    "создан": "созд", "создав": "созд", "созда": "созд",
    "рассчит": "расчет",
    "проверк": "провер", "неактивн": "недоступн", "недоступен": "недоступн",
    "построен": "постро", "построит": "постро",
    "настройк": "настро", "настроит": "настро",
    "добавлен": "добав", "добавит": "добав",
    "постав": "добав", "запуст": "запуск",
    "открыт": "откр", "открыва": "откр", "открывающ": "откр",
    "сохранен": "сохран", "сохранит": "сохран",
    "удален": "удал", "переименован": "переименов",
    "импортиров": "импорт", "экспортиров": "экспорт",
    "расчит": "расчет",
}
RU_ENDINGS = sorted("""
    иями ями ами иях ах ях ого его ему ому ими ыми ая яя ое ее ые ие
    ых их ую юю ий ый ой ать ять ить ыть еть
    ите ить ся сь ам ям ом ем ов ев ей ью ию ия ья а я о е и ы у ю ь
""".split(), key=len, reverse=True)


@lru_cache(maxsize=8192)
def stem(word):
    if len(word) <= 3 or not re.fullmatch(r"[а-я]+", word):
        return word
    for ending in RU_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            word = word[:-len(ending)]
            break
    return ALIASES.get(word, word)


def terms(text):
    text = text.lower().replace("ё", "е")
    for phrase, abbreviation in TECHNICAL_PHRASES:
        text = phrase.sub(abbreviation, text)
    words = TOKEN.findall(text)
    return {stem(word) for word in words if word not in STOPWORDS and len(word) > 1}


TECHNICAL_PHRASES = [
    (re.compile(r"\bметод\w*\s+момент\w*"), "mom"),
    (re.compile(r"\bметод\w*\s+конечн\w*\s+элемент\w*"), "мкэ"),
    (re.compile(r"\bметод\w*\s+граничн\w*\s+элемент\w*"), "мгэ"),
]


@dataclass(frozen=True)
class Passage:
    title: str
    url: str
    quote: str
    local_anchor: str
    heading_terms: set
    body_terms: set
    fragment_id: str = ""
    collection: str = "help"
    page: int | None = None

    def source(self):
        source = {"title": self.title, "url": self.url, "quote": self.quote}
        if self.local_anchor:
            source["local_anchor"] = self.local_anchor
        if self.collection and self.collection != "help":
            source["collection"] = self.collection
        if self.page is not None:
            source["page"] = self.page
        return source


def excerpts(text, limit=520):
    # Every output is an exact contiguous substring (no rewritten values or units).
    # Long sections get several candidates so a late paragraph can still be cited.
    blocks = []
    for paragraph in re.split(r"\n\s*\n", text):
        lines = paragraph.splitlines()
        if lines and all(" | " in line for line in lines):
            blocks.extend(lines)
        else:
            blocks.append(paragraph)
    for paragraph in blocks:
        rest = paragraph.strip()
        while len(rest) > limit:
            breaks = list(re.finditer(r"\n+", rest[:limit]))
            if not breaks:
                breaks = list(re.finditer(r"(?<=[.!?])\s+", rest[:limit]))
            end = breaks[-1].start() if breaks else rest.rfind(" ", 0, limit)
            if end <= 0:
                end = limit
            yield rest[:end].strip()
            rest = rest[end:].strip()
        if rest:
            yield rest


def source_url(value):
    if not isinstance(value, str):
        raise ValueError("Для документа и подраздела нужна строковая ссылка.")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Ссылки в базе знаний должны быть абсолютными HTTP(S) URL")
    return value


@lru_cache(maxsize=4096)
def subsection_terms(title):
    return frozenset(terms(title.rsplit(" / ", 1)[-1]))


class HelpIndex:
    def __init__(self, directory):
        self.passages = []
        self.sections = 0
        frequency = Counter()
        for path in sorted(Path(directory).glob("*.json")):
            doc = json.loads(path.read_text(encoding="utf-8"))
            for section in doc["sections"]:
                title = section["title"].strip()
                full_title = title if title.startswith(doc["title"]) else f"{doc['title']} — {title}"
                url = source_url(section.get("url") or doc["url"])
                heading_terms = terms(title)
                words = set(heading_terms)
                for quote in excerpts(section["text"]):
                    body_terms = terms(quote)
                    words.update(body_terms)
                    self.passages.append(Passage(
                        full_title, url, quote, section.get("local_anchor", ""), heading_terms, body_terms
                    ))
                self.sections += 1
                frequency.update(words)
        if not self.passages:
            raise ValueError(f"Нет материалов для поиска в {directory}")
        self.weight = {
            term: 1 + math.log((self.sections + 1) / (count + 1))
            for term, count in frequency.items()
        }

    def search(self, question, limit=4):
        return [p for p, _ in rank(question, self.passages, self.weight, limit)]


def rank(question, passages, weights, limit):
    query = terms(question)
    if not query:
        return []
    words = TOKEN.findall(question.lower().replace("ё", "е"))
    phrases = [
        re.compile(r"(?<!\w)" + re.escape(a) + r"[\W_]+" + re.escape(b) + r"(?!\w)")
        for a, b in zip(words, words[1:])
        if a not in STOPWORDS and b not in STOPWORDS
    ]
    # A Russian question naming a program or file format needs evidence about it.
    identifiers = set()
    if re.search(r"[а-яё]", question, re.I):
        identifiers = {term for term in query if re.fullmatch(r"[a-z][a-z0-9]+", term)}
    file_operation = query & {"импорт", "экспорт"}
    operation_and_format = file_operation | identifiers if file_operation and identifiers else set()
    ranked = []
    for position, passage in enumerate(passages):
        heading_hits = query & passage.heading_terms
        body_hits = query & passage.body_terms
        hits = heading_hits | body_hits
        if not identifiers.issubset(hits) or len(hits) < math.ceil(0.5 * len(query)):
            continue
        if len(query) >= 2 and len(hits) == 1 and not heading_hits:
            continue
        subsection = subsection_terms(passage.title)
        # Tables can describe importing one format and exporting another.
        if operation_and_format and not operation_and_format.issubset(subsection):
            clauses = re.split(r"[.!?](?:\s|$)|[;\n]", passage.quote)
            if not any(operation_and_format.issubset(terms(clause)) for clause in clauses):
                continue
        score = sum(weights[t] for t in sorted(hits)) + sum(
            1.8 * weights[t] for t in sorted(heading_hits)
        ) + 0.2 * len(body_hits)
        if subsection and subsection.issubset(heading_hits):
            score += 1.8 * sum(weights[t] for t in sorted(subsection))
        elif "провер" in heading_hits and "провер" in subsection:
            # Вопрос о проверке требует раздела проверки, даже если название
            # примера в пошаговой инструкции совпадает дословно.
            score += 1.8 * weights["провер"]
        literal = passage.quote.lower().replace("ё", "е")
        score += 2.5 * sum(bool(phrase.search(literal)) for phrase in phrases)
        if " | " in literal and "\n" not in literal:
            label_terms = terms(literal.split(" | ", 1)[0])
            label_hits = label_terms & body_hits
            if len(label_hits) >= 2:
                label_coverage = len(label_hits) / len(label_terms)
                score += 1.8 * label_coverage * sum(weights[t] for t in sorted(label_hits))
        ranked.append((-score, position, passage))
    ranked.sort()
    if not ranked:
        return []
    minimum_score = -ranked[0][0] * 0.65
    return [(passage, -negative) for negative, _, passage in ranked[:limit] if -negative >= minimum_score]
