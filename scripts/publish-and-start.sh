#!/bin/sh
set -eu
cd /opt/emstudio
public=/home/node/.cache/n8n/public/static
mkdir -p "$public"
cp guide.html "$public/emstudio-guide.html"
state=/home/node/.n8n/emstudio-package
mkdir -p "$state"
manifest=$(sha256sum emstudio-core.json emstudio-index.json emstudio-help.json)
digest=$(printf '%s\n' "$manifest" | sha256sum | cut -d' ' -f1)

publish() {
  file=$1
  id=$2
  hash=$(sha256sum "$file" | cut -d' ' -f1)
  if [ -f "$state/$id" ] && [ "$(cat "$state/$id")" = "$hash" ]; then
    return
  fi
  n8n import:workflow --input="$file"
  n8n publish:workflow --id="$id"
  echo "$hash" > "$state/$id.tmp"
  mv "$state/$id.tmp" "$state/$id"
}

if [ ! -f "$state/manifest" ] || [ "$(cat "$state/manifest")" != "$digest" ]; then
  publish emstudio-core.json emstudioCore1
  publish emstudio-index.json emstudioIndex1
  publish emstudio-help.json emstudioHelpLocal1
  echo "$digest" > "$state/manifest.tmp"
  mv "$state/manifest.tmp" "$state/manifest"
fi
exec /docker-entrypoint.sh start
