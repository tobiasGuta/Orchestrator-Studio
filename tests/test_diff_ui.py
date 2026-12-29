"""Exercise the dashboard's actual diff renderer without starting live providers."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_diff_displays_invisible_characters_and_approval_warning():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for the dashboard regression test")
    source = (Path(__file__).parents[1] / "ui/index.html").read_text(encoding="utf-8")
    escape = source[source.index("function esc(") : source.index("let folder =")]
    renderer = source[source.index("function visibleDiffText(") : source.index("function renderYaml(")]
    harness = r"""
    const assert = require("node:assert/strict");
    const state = {activeRunId: "run"};
    const box = {append(...items) { this.items = items; }};
    const $ = () => box;
    const document = {createTextNode: text => text, createElement: () => ({})};
    let data, dialog;
    const api = async () => data;
    const confirm = text => { dialog = text; return false; };
    const patch = "+++ file\u200b.py\n@@ -1 +1 @@\n-old\u202e\n+<test>\u200c\u200d\u2066\u2069\ufeff\u061c";
    const expected = ["200B", "202E", "200C", "200D", "2066", "2069", "FEFF", "061C"];
    const check = text => {
        for (const code of expected) {
            assert.ok(text.includes("[U+" + code + "]"));
            assert.ok(!text.includes(String.fromCodePoint(parseInt(code, 16))));
        }
    };
    (async () => {
        check(splitDiff(patch));
        data = {diff: patch, stat: "ok\u200e", warnings: [{review_truncated: true, message: "Review incomplete"}],
                verification: {step_id: "t1", sha: "123456", command: "pytest"}};
        await loadDiff("run");
        check(box.innerHTML);
        assert.ok(box.innerHTML.includes("[U+200E]"));
        assert.ok(box.innerHTML.includes("&lt;test&gt;"));
        assert.ok(box.innerHTML.includes('role="alert"'));
        await box.items[1].onclick();
        assert.ok(dialog.includes("Review incomplete") && dialog.includes("Unicode"));
        data = {diff: patch + "x".repeat(750001)};
        await loadDiff("run");
        check(box.items[0]);
        assert.ok(box.innerHTML.includes('role="alert"'));
        data = {diff: "ordinary text שלום"};
        await loadDiff("run");
        assert.ok(box.innerHTML.includes("שלום") && !box.innerHTML.includes('role="alert"'));
    })().catch(err => { console.error(err); process.exitCode = 1; });
    """
    subprocess.run([node, "-"], input=escape + renderer + harness, text=True, check=True, timeout=10)
