#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
set -- knowledge/*.json
if [ ! -f "$1" ]; then
  echo "Не найдены разделы справки в knowledge/*.json" >&2
  exit 1
fi
for workflow in core index help; do
  if [ ! -s "workflows/emstudio-$workflow.json" ]; then
    echo "В комплекте отсутствует workflows/emstudio-$workflow.json" >&2
    exit 1
  fi
done
docker compose up --build --detach --wait --wait-timeout 240
binding=$(docker compose port n8n 5678)
webhook="http://$binding/webhook/emstudio-help"
attempt=0
while [ "$attempt" -lt 30 ]; do
  status=$(curl -s --max-time 3 -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' -d '{}' "$webhook") || status=000
  [ "$status" != 400 ] || break
  attempt=$((attempt + 1))
  sleep 1
done
if [ "$attempt" -ge 30 ]; then
  echo "Вебхук не прошёл проверку готовности (HTTP $status). Подробности в docker compose logs n8n." >&2
  exit 1
fi
port=${binding##*:}
printf 'Форма вопроса: http://localhost:%s/form/emstudio-ask\nРедактор n8n: http://localhost:%s/\nWebhook POST: %s\n' "$port" "$port" "$webhook"
