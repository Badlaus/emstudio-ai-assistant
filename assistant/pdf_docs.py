"""Разбор PDF методичек на разделы с номерами страниц.

Извлекает текст по страницам через pdftotext (poppler-utils) и разбивает его на
разделы по нумерованным заголовкам вида «1.1 Название» и главам вида
«1 НАЗВАНИЕ». Каждый раздел получает номер, заголовок, физическую страницу (1-based)
и текст. Цитата строится как «название методички — раздел N.M, стр. K».

Формулы из Word-объектов могут извлекаться с мусором; это учитывается
эвристиками ниже и не мешает тексту разделов.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
import subprocess
from pathlib import Path


SUBSECTION_RE = re.compile(r"^([1-9]\d*\.[1-9]\d*)\s*(.+)$")
CHAPTER_RE = re.compile(r"^([1-9]\d{0,2})\s*(.+)$")
TOC_MARKERS = ("СОДЕРЖАНИЕ", "ОГЛАВЛЕНИЕ", "Содержание", "Оглавление")


@dataclass(frozen=True)
class Section:
    number: str
    title: str
    page: int
    text: str


def extract_pages(path) -> list[str]:
    """Возвращает текст каждой страницы через `pdftotext -layout`."""
    result = subprocess.run(
        ["pdftotext", "-layout", str(path), "-"],
        capture_output=True,
        check=True,
    )
    text = result.stdout.decode("utf-8", errors="replace")
    return [page for page in text.split("\f") if page.strip()]


def document_title(path) -> str:
    """Название документа из метаданных PDF, с запасным вариантом из имени файла."""
    try:
        result = subprocess.run(
            ["pdfinfo", str(path)], capture_output=True, check=True, text=True
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        return _clean_stem(Path(path))
    for line in result.stdout.splitlines():
        if line.startswith("Title:"):
            title = line.split(":", 1)[1].strip()
            if title and "_" not in title:
                return title
    return _clean_stem(Path(path))


def _clean_stem(path: Path) -> str:
    stem = path.stem.replace("_", " ").strip()
    return stem or path.name


def _is_title_candidate(title: str) -> bool:
    """Заголовок начинается с заглавной буквы и содержит хотя бы три буквы."""
    if not title or not title[0].isalpha() or not title[0].isupper():
        return False
    letters = sum(1 for char in title if char.isalpha())
    return letters >= 3


def _heading(line: str):
    """Возвращает (номер, заголовок), если строка — заголовок раздела/главы."""
    text = line.strip()
    if not text or "…" in text:
        return None
    match = SUBSECTION_RE.match(text) or CHAPTER_RE.match(text)
    if not match:
        return None
    number, title = match.group(1), match.group(2).strip()
    if ".." in title:
        return None
    if not _is_title_candidate(title):
        return None
    return number, title


def split_sections(pages: list[str]) -> list[Section]:
    """Разбивает страницы на разделы по заголовкам. Страницы оглавления пропускаются."""
    sections: list[Section] = []
    current: list | None = None  # [number, title, page, lines]
    for page_index, page in enumerate(pages, start=1):
        if any(marker in page for marker in TOC_MARKERS):
            continue
        for line in page.splitlines():
            heading = _heading(line)
            if heading:
                if current and "".join(current[3]).strip():
                    sections.append(Section(current[0], current[1], current[2],
                                            "\n".join(current[3]).strip()))
                current = [heading[0], heading[1], page_index, []]
            elif current is not None:
                current[3].append(line)
    if current and "".join(current[3]).strip():
        sections.append(Section(current[0], current[1], current[2],
                                "\n".join(current[3]).strip()))
    return sections


def parse(path, title: str | None = None) -> dict:
    """Возвращает документ в виде {title, sections:[{number,title,page,text}]}."""
    pages = extract_pages(path)
    sections = split_sections(pages)
    return {
        "title": title or document_title(path),
        "sections": [
            {"number": section.number, "title": section.title,
             "page": section.page, "text": section.text}
            for section in sections
        ],
    }


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", nargs="+", help="Файлы PDF")
    parser.add_argument("--title", action="append", help="Название (по одному на каждый PDF)")
    args = parser.parse_args()
    titles = args.title or []
    documents = []
    for index, path in enumerate(args.pdf):
        title = titles[index] if index < len(titles) else None
        documents.append(parse(path, title))
    print(json.dumps(documents, ensure_ascii=False, indent=2))
