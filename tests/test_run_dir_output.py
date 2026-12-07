import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orch.core import run_dir_from_output  # noqa: E402


class RunDirFromOutput(unittest.TestCase):
    def setUp(self):
        self.rd = Path(tempfile.mkdtemp()) / "run"
        self.rd.mkdir()
        (self.rd / "PLAN.md").write_text("# PLAN", encoding="utf-8")

    def test_plain_path(self):
        self.assertEqual(run_dir_from_output(f"{self.rd}\n"), self.rd)

    def test_stderr_warning_after_the_path(self):
        out = f"{self.rd}\nworktree created: X (branch b, base HEAD)\nWARNING: 18 uncommitted change(s) in C:\\r are NOT in the worktree\n"
        self.assertEqual(run_dir_from_output(out), self.rd)

    def test_no_run_dir(self):
        self.assertIsNone(run_dir_from_output("WARNING: nothing here\n"))
        self.assertIsNone(run_dir_from_output(""))


if __name__ == "__main__":
    unittest.main()
