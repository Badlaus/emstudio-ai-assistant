#!/usr/bin/env python3
"""Сборка ZIP плагина ИИ-ассистента и отдельной тестовой версии SDK.

Публичный вариант сохраняет id emstudio.ai-assistant.
Личный вариант получает id bvs.ai-assistant: Studio принимает личные
ZIP только с префиксом владельца.
"""

import argparse
from copy import deepcopy
from hashlib import sha256
import json
import re
from pathlib import Path
import shutil
import tempfile
import zipfile

PLUGIN_DIR = Path(__file__).resolve().parent
SOURCE = PLUGIN_DIR / "emstudio-ai-assistant"
PERSONAL_ID = "bvs.ai-assistant"
SDK = PLUGIN_DIR / "sdk"
VARIANTS = (
    ("public", None, "emstudio-ai-assistant", "emstudio-ai-assistant-v{version_file}.zip"),
    ("personal", PERSONAL_ID, "bvs-ai-assistant", "emstudio-ai-assistant-personal-v{version_file}.zip"),
    ("sdk", "bvs.ai-assistant-sdk", "bvs-ai-assistant-sdk", "bvs-ai-assistant-sdk-v{version_file}.zip"),
)


def add_sdk_panel(root, manifest):
    catalog = json.loads((SDK / "catalog.json").read_text(encoding="utf-8"))
    methods = []
    seen = set()
    for name, permission, label, params in catalog:
        if name in seen or not re.fullmatch(r"[a-z][a-z0-9]*\.[a-zA-Z]+", name):
            raise ValueError(f"Недопустимый или повторный метод SDK {name}")
        seen.add(name)
        # Явные вызовы позволяют штатному проверяющему SDK сверить разрешения.
        fields = json.dumps([name, permission, label, params], ensure_ascii=False)
        methods.append(f'{fields[:-1]}, args => mom3d.call("{name}", args)]')
    manifest["permissions"] = sorted({row[1] for row in catalog if row[1]})
    title = {"ru": "ИИ-ассистент · Тест SDK", "en": "AI assistant · SDK test"}
    window = manifest["windows"][0]
    manifest["name"] = window["title"] = manifest["commands"][0]["title"] = title
    window["scripts"].append("ui/sdk.js")
    window["styles"].append("ui/sdk.css")
    ui = root / "ui"
    shutil.copy2(SDK / "sdk.css", ui)
    shutil.copy2(SDK / "README.md", root)
    script = (SDK / "sdk.js").read_text(encoding="utf-8")
    (ui / "sdk.js").write_text(script.replace("/* SDK_METHODS */", ",\n".join(methods)), encoding="utf-8")
    html = (ui / "index.html").read_text(encoding="utf-8")
    panel = (SDK / "panel.html").read_text(encoding="utf-8")
    button = (f'<button type="button" id="sdk-open" data-version="{manifest["version"]}" '
              'class="secondary">Инструменты SDK</button>')
    html = html.replace("<header class=\"top\">", '<header class="top">' + button)
    (ui / "index.html").write_text(html.replace("</body>", panel + "</body>"), encoding="utf-8")


def build(out_dir, only=None):
    manifest = json.loads((SOURCE / "plugin.json").read_text(encoding="utf-8"))
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for kind, plugin_id, folder, name in VARIANTS:
        if kind not in (only or ("public", "personal")):
            continue
        data = deepcopy(manifest)
        if kind == "sdk":
            data["version"] = "0.3.0"
        version = data["version"]
        if plugin_id:
            data["id"] = plugin_id
        archive = out_dir / name.format(version_file=version.replace(".", "_"))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / folder
            shutil.copytree(SOURCE / "ui", root / "ui")
            shutil.copy2(SOURCE / "README.md", root / "README.md")
            if kind == "sdk":
                add_sdk_panel(root, data)
            (root / "plugin.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as package:
                for path in sorted(root.rglob("*")):
                    if path.is_file():
                        package.write(path, path.relative_to(root.parent).as_posix())
        digest = sha256(archive.read_bytes()).hexdigest()
        results.append((kind, archive, digest, archive.stat().st_size))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=str(PLUGIN_DIR / "dist"))
    parser.add_argument("--only", choices=[item[0] for item in VARIANTS], action="append")
    args = parser.parse_args()
    for kind, archive, digest, size in build(args.out_dir, args.only):
        print(f"{kind}: {archive} ({size} байт) sha256={digest}")


if __name__ == "__main__":
    main()
