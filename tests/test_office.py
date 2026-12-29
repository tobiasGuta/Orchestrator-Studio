"""Exercise the office projection without loading a CLI or opening a real run."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_office_projection(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for the Agent Office regression test")
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    office = tmp_path / "ui/assets/office"
    office.mkdir(parents=True)
    for name in ("adapter.js", "layout.js", "palette.js", "history.js", "appearance.js", "sprites.js"):
        shutil.copy(root / "ui/assets/office" / name, office)
    (tmp_path / "tests").mkdir()
    shutil.copy(root / "tests/office.mjs", tmp_path / "tests")
    subprocess.run([node, "tests/office.mjs"], cwd=tmp_path, check=True, timeout=10)
