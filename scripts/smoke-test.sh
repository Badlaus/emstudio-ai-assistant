#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
binding=$(docker compose port n8n 5678)
python3 - "http://$binding" <<'PY'
import json
import os
import re
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

base = sys.argv[1]
endpoint = base + "/webhook/emstudio-help"

with urlopen(base + "/form/emstudio-ask", timeout=10) as form:
    if b"<form" not in form.read().lower():
        sys.exit("Форма вопроса не загрузилась")
print("OK  Форма вопроса")


def ask(label, payload, expected_status=200, mode=None):
    request = Request(endpoint, data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
    try:
        response = urlopen(request, timeout=190)
    except HTTPError as error:
        response = error
    with response:
        result = json.load(response)
        if response.status != expected_status:
            sys.exit(f"{label}: HTTP {response.status}, ожидался {expected_status}: {result}")
    if mode and (result.get("mode") != mode or not result.get("answer")):
        sys.exit(f"{label}: ожидался ответ в режиме {mode}: {result}")
    if expected_status == 400 and not result.get("error"):
        sys.exit(f"{label}: отсутствует описание ошибки")
    print(f"OK  {label}")
    return result


help_answer = ask("Справка", {"question": "Какая эталонная ёмкость сферы радиусом 1 мм в вакууме?"}, mode="help")
if not any(source.get("url") and source.get("quote") and "сфер" in source.get("title", "").lower()
           for source in help_answer.get("sources", [])):
    sys.exit("Ответ по справке не содержит цитаты и ссылки на раздел о сфере")
if not re.search(r"(?:111[.,]27\s*фФ|0[.,]1113\s*пФ)", help_answer["answer"], re.I):
    sys.exit("В ответе отсутствует контрольная ёмкость 111,27 фФ из справки")

button = ask("Причина недоступности расчёта", {"question": "Почему кнопка «Рассчитать» недоступна?"}, mode="help")
if button.get("answer_kind") != "instruction" or button.get("model_used") is not False:
    sys.exit("Точная инструкция из таблицы не дошла до пользователя")
button_sources = button.get("sources", [])
if len(button_sources) != 1 or button_sources[0].get("local_anchor") != "problems-1":
    sys.exit("У инструкции по кнопке должен быть один источник из раздела диагностики")
action = button_sources[0].get("quote", "").partition(" | ")[2].strip()
if button["answer"] != action or not button["answer"].startswith("Прочтите строку состояния или подсказку самой кнопки"):
    sys.exit("В тексте самого ответа пропущено либо изменено первое действие из справки")

marker = ask("Маркер на графике", {"question": "Как поставить маркер на график?"}, mode="help")
expected_kind = "summary" if marker.get("model_used") else "excerpt"
if marker.get("answer_kind") != expected_kind or not any(
    item.get("local_anchor") == "markers-2" for item in marker.get("sources", [])
):
    sys.exit("Вопрос о маркере должен пройти по обычной справочной ветке со ссылкой на источник")

source = next((item for item in help_answer["sources"] if "сфер" in item["title"].lower()), {})
if not source.get("fragment_id", "").startswith("sphere.json:") or not source.get("local_anchor"):
    sys.exit("У результата нет идентификатора фрагмента или якоря источника")
if not help_answer.get("index", {}).get("version") or not help_answer["index"].get("published_at"):
    sys.exit("Нет версии и времени публикации поисковой базы")
with urlopen(base + "/static/emstudio-guide.html", timeout=10) as guide:
    anchor = ('id="' + source["local_anchor"] + '"').encode()
    if anchor not in guide.read():
        sys.exit("Якорь ответа не найден в опубликованной локальной справке")
print("OK  Трассировка ответа до версии SQLite и статьи")
question = "Что показал последний расчёт?"
demo = ask("Демонстрационный результат", {"question": question, "project": "demo"}, mode="demo")
if "демонстрацион" not in demo["answer"].lower():
    sys.exit("В ответе отсутствует маркировка демонстрационных данных")
record = demo.get("tool", {}).get("data", {})
if not (record.get("is_demo") and record.get("is_stale") and record["run"]["result"]["unit"] == "фФ"):
    sys.exit("Демо не вернуло данные инструмента с единицей и признаком устаревания")
ask("Результат без выбранного проекта", {"question": question}, mode="abstain")
ask("Посторонний вопрос", {"question": "Как испечь банановый пирог?"}, mode="abstain")
ask("Пустой вопрос", {"question": " "}, expected_status=400)
ask("Недоступный проект", {"question": question, "project": "private"}, expected_status=400)

if os.environ.get("EXPECT_SEMANTIC") == "1":
    reply = ask("Загрузка .s2p в S-блок", {"question": "Как загрузить .s2p в S-блок схемы?"}, mode="help")
    if reply.get("retrieval") != {"mode": "hybrid", "semantic_status": "ready"}:
        sys.exit("Гибридный поиск не готов. Проверьте настройки Ollama и состояние индекса.")
    if not any(item.get("local_anchor") == "circuit-9" for item in reply["sources"]):
        sys.exit("Не найден источник по S-блоку")
    if "с этого компьютера" not in reply["answer"].casefold():
        sys.exit("Пропущена команда выбора файла с компьютера")
PY
