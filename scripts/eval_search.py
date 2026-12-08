"""Compare the first SQLite search result with 25 labeled Russian questions."""

import argparse
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


# Question, expected guide anchor (None means abstain), required text if specified.
CASES = [
    ("Как добавить маркер на график?", "markers-2", "щелчок по кривой"),
    ("Почему кнопка «Рассчитать» недоступна?", "problems-1", "строку состояния"),
    ("Как запустить расчёт?", "runs-6", "Ctrl+Enter"),
    ("Как проверить ёмкость изолированной сферы?", "sphere-3", "111.27"),
    ("Как проверить сходимость сетки?", "mesh-6", ""),
    ("Что значат устаревшие результаты?", "results-4", ""),
    ("Как удалить переменную?", "variables-3", "Удаление переменной"),
    ("Как переименовать переменную?", "variables-3", "Переименован"),
    ("Как импортировать STEP?", "geometry-11", "кнопку импорта"),
    ("Как импортировать Touchstone?", "circuit-9", "Touchstone"),
    ("Как сохранить проект?", "files-2", ""),
    ("Почему кнопка «Расчитать» недоступна?", "problems-1", "строку состояния"),
    ("Как остановить расчёт?", "runs-6", "Остановить"),
    ("Как поставить маркер на диаграмму Смита?", "markers-6", ""),
    ("Как мне включить тёмную тему?", "start-7", ""),
    ("Как испечь банановый пирог?", None, ""),
    ("Сколько колёс у велосипеда?", None, ""),
    ("Как добавить маркер в PowerPoint?", None, ""),
    ("Как сохранить проект в Photoshop?", None, ""),
    ("Как экспортировать STL?", "geometry-11", "Сцену можно выгрузить"),
    ("Как импортировать файл STEP?", "geometry-11", "кнопку импорта"),
    ("Где кнопка импорта STEP?", "geometry-11", "кнопку импорта"),
    ("Как происходит переименование переменной?", "variables-3", "Переименован"),
    ("Как удалить маркер из проекта PowerPoint?", None, ""),
    ("Как запустить ядерный синтез?", None, ""),
]


def main():
    parser = argparse.ArgumentParser(description="Проверить поиск на временной копии индекса SQLite.")
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[1],
                        help="Каталог с папками assistant и knowledge (по умолчанию проект скрипта).")
    project = parser.parse_args().project.resolve()
    if not (project / "assistant" / "knowledge_store.py").is_file() or not (project / "knowledge").is_dir():
        parser.error(f"В {project} не найдены сервис и справка.")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(project / "assistant"))
    from knowledge_store import KnowledgeStore

    failures = []
    with TemporaryDirectory() as directory:
        store = KnowledgeStore(project / "knowledge", Path(directory) / "index.sqlite3")
        for question, anchor, text in CASES:
            candidates = store.find({"question": question})["candidates"]
            first = candidates[0] if candidates else {}
            if anchor is None:
                correct = not candidates
            else:
                correct = first.get("local_anchor") == anchor and text.casefold() in first["quote"].casefold()
            if not correct:
                expected = anchor or "пустая выдача"
                if text:
                    expected += f" со словами «{text}»"
                actual = first.get("fragment_id", "пустая выдача")
                failures.append(f"  «{question}» — ожидалось {expected}, получено {actual}.")
    print(f"Поиск SQLite: {len(CASES) - len(failures)}/{len(CASES)}.")
    for failure in failures:
        print(failure)


if __name__ == "__main__":
    main()
