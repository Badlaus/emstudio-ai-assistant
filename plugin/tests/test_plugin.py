"""Проверки манифеста и окна плагина ИИ-ассистента EMStudio."""

import json
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parent.parent / "emstudio-ai-assistant"
HERE = Path(__file__).resolve().parent


class ManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))

    def test_identity(self):
        manifest = self.manifest
        self.assertEqual(manifest["mom3d_plugin"], 1)
        self.assertEqual(manifest["id"], "emstudio.ai-assistant")
        self.assertRegex(manifest["id"], r"^[a-z0-9][a-z0-9-]*\.[a-z0-9][a-z0-9-]*$")
        self.assertLessEqual(len(manifest["id"]), 64)
        self.assertEqual(manifest["version"], "0.2.1")
        self.assertEqual(manifest["api"], ">=0.1,<0.2")
        self.assertEqual(manifest["tier"], "A")

    def test_names_and_localization(self):
        for value in (self.manifest["name"], self.manifest["windows"][0]["title"]):
            self.assertEqual(set(value), {"ru", "en"})
            for text in value.values():
                self.assertTrue(text.strip())
                self.assertLessEqual(len(text), 80)
        self.assertEqual(self.manifest["commands"][0]["title"], self.manifest["name"])

    def test_permissions_minimal(self):
        self.assertEqual(self.manifest["permissions"], ["n8n.post"])

    def test_window_files_and_order(self):
        windows = self.manifest["windows"]
        self.assertEqual(len(windows), 1)
        window = windows[0]
        self.assertEqual(window["id"], "main")
        self.assertEqual(self.manifest["commands"][0]["window"], "main")
        self.assertEqual(window["scripts"][0], "ui/mom3d-plugin.js")
        self.assertEqual(window["scripts"][1], "ui/app.js")
        total = 0
        for relative in [window["html"], *window["styles"], *window["scripts"]]:
            path = ROOT / relative
            self.assertTrue(path.is_file(), relative)
            self.assertNotIn("..", Path(relative).parts)
            total += path.stat().st_size
        width, height = window["size"]
        self.assertTrue(240 <= width <= 2000 and 240 <= height <= 2000)
        self.assertLess(total, 5 * 1024 * 1024)

    def test_window_has_no_inline_code_or_network_access(self):
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertNotRegex(html, r"<script\b")
        self.assertNotRegex(html, r"<form\b")
        self.assertNotRegex(html, r"<style\b")
        self.assertNotRegex(html, r"\son[a-z]+\s*=")
        app = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
        for pattern in (
            r"\bfetch\s*\(", r"XMLHttpRequest", r"WebSocket", r"EventSource",
            r"localStorage", r"sessionStorage", r"indexedDB", r"document\.cookie",
            r"window\.open", r"\blocation\b", r"\beval\s*\(", r"innerHTML", r"insertAdjacentHTML",
            r"<script", r"https?://",
        ):
            self.assertNotRegex(app, pattern)
        self.assertNotIn("192.168.223.245", app)
        self.assertNotIn("MOM3D_N8N_WEBHOOK_URL", app)

    def test_sdk_client_is_official_copy(self):
        sdk = (ROOT / "ui" / "mom3d-plugin.js").read_text(encoding="utf-8")
        self.assertTrue(sdk.startswith("/*! mom3d-plugin.js 0.4.0 |"))
        self.assertIn('var API_VERSION = "0.1";', sdk)

    def test_javascript_syntax(self):
        paths = [ROOT / script for script in self.manifest["windows"][0]["scripts"]]
        paths.append(HERE / "test_ui.cjs")
        for path in paths:
            result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_build_packages(self):
        import tempfile
        import zipfile
        with tempfile.TemporaryDirectory() as temporary:
            result = subprocess.run(
                ["python3", "-B", str(HERE.parent / "build.py"), "--out-dir", temporary],
                capture_output=True, text=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            archives = sorted(Path(temporary).glob("*.zip"))
            self.assertEqual(len(archives), 2)
            ids = {}
            for archive in archives:
                self.assertLess(archive.stat().st_size, 8 * 1024 * 1024)
                with zipfile.ZipFile(archive) as package:
                    names = package.namelist()
                    manifest_name = next(name for name in names if name.endswith("/plugin.json"))
                    manifest = json.loads(package.read(manifest_name).decode("utf-8"))
                    ids[archive.name] = manifest["id"]
                    self.assertTrue(any(name.endswith("/ui/mom3d-plugin.js") for name in names))
                    self.assertTrue(any(name.endswith("/ui/app.js") for name in names))
                    self.assertTrue(any(name.endswith("/README.md") for name in names))
            self.assertEqual(ids["emstudio-ai-assistant-v0_2_1.zip"], "emstudio.ai-assistant")
            self.assertEqual(ids["emstudio-ai-assistant-personal-v0_2_1.zip"], "bvs.ai-assistant")

    def test_sdk_package(self):
        import tempfile
        import zipfile
        catalog = json.loads((HERE.parent / "sdk/catalog.json").read_text(encoding="utf-8"))
        self.assertEqual(len({row[0] for row in catalog}), 107)
        with tempfile.TemporaryDirectory() as temporary:
            subprocess.run(["python3", "-B", str(HERE.parent / "build.py"),
                            "--only", "sdk", "--out-dir", temporary], check=True, capture_output=True)
            archive, = Path(temporary).glob("*.zip")
            with zipfile.ZipFile(archive) as package:
                self.assertIsNone(package.testzip())
                package.extractall(temporary)
            root = Path(temporary) / "bvs-ai-assistant-sdk"
            manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["id"], "bvs.ai-assistant-sdk")
            self.assertEqual(len(manifest["permissions"]), 13)
            self.assertEqual(set(manifest["permissions"]), {r[1] for r in catalog if r[1]})
            window = manifest["windows"][0]
            for path in [*window["styles"], *window["scripts"]]:
                self.assertTrue((root / path).is_file())
            html = (root / window["html"]).read_text(encoding="utf-8")
            self.assertIn('id="sdk-open"', html)
            self.assertIn('id="sdk"', html)
            subprocess.run(["node", str(HERE / "test_sdk.cjs"), str(root / "ui/sdk.js")], check=True)

    def test_ui_behaviour(self):
        result = subprocess.run(
            ["node", str(HERE / "test_ui.cjs")], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ok testReadyAndSuccess", result.stdout)
        self.assertIn("ok testNoBridge", result.stdout)


if __name__ == "__main__":
    unittest.main()
