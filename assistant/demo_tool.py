"""Local fixture returned by GET /tools/demo/last-run."""

import json
from pathlib import Path


def read_demo_run():
    return json.loads(Path(__file__).with_name("demo-run.json").read_text(encoding="utf-8"))
