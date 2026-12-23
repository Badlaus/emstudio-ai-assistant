#!/usr/bin/env python3
"""Сборка документов методичек (PDF) в JSON для индексации ассистентом.

Каждый PDF превращается в статью коллекции `domain`: разделы с номером, текстом
и страницей. Файлы пишутся в каталог базы знаний как `domain-<slug>.json` и
индексируются вместе с официальной справкой.

Для работы нужны poppler-utils (`pdftotext`, `pdfinfo`).
"""

import argparse
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "assistant"))
import pdf_docs  # noqa: E402


def slug(text: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return value or "document"


def build(pdf: Path, title: str | None) -> dict:
    document = pdf_docs.parse(pdf, title)
    sections = []
    for section in document["sections"]:
        heading = f"{section['number']} {section['title']}".strip()
        sections.append({
            "title": heading,
            "text": section["text"],
            "local_anchor": section["number"],
            "page": section["page"],
        })
    return {"title": document["title"], "collection": "domain", "sections": sections}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", nargs="+", help="Файлы PDF методичек")
    parser.add_argument("--title", action="append", help="Название (по одному на каждый PDF)")
    parser.add_argument("--out-dir", default="knowledge", help="Каталог для JSON (по умолчанию knowledge)")
    args = parser.parse_args()
    titles = args.title or []
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for index, path in enumerate(args.pdf):
        title = titles[index] if index < len(titles) else None
        document = build(Path(path), title)
        name = f"domain-{slug(Path(path).stem)}.json"
        target = out_dir / name
        target.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        total = sum(len(section["text"]) for section in document["sections"])
        print(f"{name}: {len(document['sections'])} разделов, {total} символов")


if __name__ == "__main__":
    main()
