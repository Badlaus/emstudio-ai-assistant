#!/usr/bin/env python3
"""Сборка ZIP плагина ИИ-ассистента: публичный и личный варианты.

Публичный вариант сохраняет id emstudio.ai-assistant.
Личный вариант получает id bvs.ai-assistant: Studio принимает личные
ZIP только с префиксом владельца.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import tempfile
import zipfile

PLUGIN_DIR = Path(__file__).resolve().parent
SOURCE = PLUGIN_DIR / "emstudio-ai-assistant"
PERSONAL_ID = "bvs.ai-assistant"
VARIANTS = (
    ("public", None, "emstudio-ai-assistant", "emstudio-ai-assistant-v{version_file}.zip"),
    ("personal", PERSONAL_ID, "bvs-ai-assistant", "emstudio-ai-assistant-personal-v{version_file}.zip"),
)


def build(out_dir, only=None):
    manifest = json.loads((SOURCE / "plugin.json").read_text(encoding="utf-8"))
    version = manifest["version"]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for kind, plugin_id, folder, name in VARIANTS:
        if only and kind not in only:
            continue
        data = dict(manifest)
        if plugin_id:
            data["id"] = plugin_id
        archive = out_dir / name.format(version_file=version.replace(".", "_"))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / folder
            shutil.copytree(SOURCE / "ui", root / "ui")
            shutil.copy2(SOURCE / "README.md", root / "README.md")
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
    parser.add_argument("--only", choices=["public", "personal"], action="append")
    args = parser.parse_args()
    for kind, archive, digest, size in build(args.out_dir, args.only):
        print(f"{kind}: {archive} ({size} байт) sha256={digest}")


if __name__ == "__main__":
    main()
