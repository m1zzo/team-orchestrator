"""Merge precheck must not see CRLF-vs-LF as a conflict, and the lead's RESULT.md is never a task file.
Found in the A/B run of 22.11.2026 (3 false E8 + 1 false E2): python -m unittest tests.test_isolation_eol"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from orch import isolation as iso  # noqa: E402
from orch.runner import ScriptRunner  # noqa: E402
from test_isolation import make_repo  # noqa: E402

LF = b"def add(a, b):\n    return a + b\n\n\n# tail\n"
EDITED_CRLF = b"def add(a, b):\r\n    return a + b\r\n\r\n\r\ndef mul(a, b):\r\n    return a * b\r\n# tail\r\n"


class EolMergeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _wt(self, main: Path):
        wt = self.base / "wt"
        code, out = ScriptRunner(Path("."), sys.executable).worktree_add(main, wt)
        self.assertEqual(code, 0, out)
        return wt, iso.snapshot(main, wt, self.base / "wt.base")

    def test_crlf_worktree_vs_lf_tree_is_not_a_conflict(self):
        main = make_repo(self.base / "main", autocrlf="true")
        (main / "calc.py").write_bytes(LF)  # working tree kept LF while the checkout filter says CRLF
        wt, snap = self._wt(main)
        (wt / "calc.py").write_bytes(EDITED_CRLF)
        plan = iso.plan_merge(main, wt, self.base / "wt.base", snap)
        self.assertEqual(plan["conflicts"], [], plan)
        self.assertEqual([f for f, _ in plan["writes"]], ["calc.py"])
        written = dict(plan["writes"])["calc.py"]
        self.assertNotIn(b"\r\n", written)  # carried over with the tree's own line endings
        self.assertIn(b"def mul", written)

    def test_untouched_file_with_other_line_endings_is_not_a_task_change(self):
        main = make_repo(self.base / "main", autocrlf="true")
        wt, snap = self._wt(main)
        (wt / "other.py").write_bytes(b"x = 1\r\n")  # same text, other line endings
        plan = iso.plan_merge(main, wt, self.base / "wt.base", snap)
        self.assertEqual(plan["files"], [])

    def test_merge3_keeps_tree_line_endings(self):
        main = make_repo(self.base / "main")
        (main / "calc.py").write_bytes(LF)
        wt, snap = self._wt(main)
        (wt / "calc.py").write_bytes(LF.replace(b"# tail", b"# tail by task"))
        (main / "calc.py").write_bytes(b"# head by other\n" + LF)  # tree moved on elsewhere
        plan = iso.plan_merge(main, wt, self.base / "wt.base", snap)
        self.assertEqual(plan["conflicts"], [], plan)
        merged = dict(plan["writes"])["calc.py"]
        self.assertTrue(merged.startswith(b"# head by other\n") and b"# tail by task" in merged)

    def test_lead_result_md_is_not_snapshotted_or_merged(self):
        main = make_repo(self.base / "main")
        (main / "RESULT.md").write_text("lead notes\n", encoding="utf-8")
        wt, snap = self._wt(main)
        self.assertNotIn("RESULT.md", snap["copied"])
        self.assertFalse((wt / "RESULT.md").exists())
        (wt / "RESULT.md").write_text("coder wrote this\n", encoding="utf-8")
        (main / "RESULT.md").write_text("lead notes, updated\n", encoding="utf-8")
        plan = iso.plan_merge(main, wt, self.base / "wt.base", snap)
        self.assertEqual((plan["files"], plan["conflicts"], plan["writes"]), ([], [], []))
        self.assertTrue(iso.is_lead_file("result.md") and not iso.is_lead_file("docs/RESULT.md"))


if __name__ == "__main__":
    unittest.main()
