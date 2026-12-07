import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orch import swarm as sw  # noqa: E402
from app.orch.core import gate_had_real_failures  # noqa: E402

RV = {"diff_lines": 10**6, "diff_files": 10**6}


class FakeRunner:
    def changed(self, tree, paths):
        return []

    def diff_lines(self, tree, paths):
        return 0, 0


def score(**kw):
    pt = SimpleNamespace(paths=["x/"], body="plain", qa=False)
    return sw.risk_score(pt, Path("."), FakeRunner(), False, False, RV, **kw)


class RiskScore(unittest.TestCase):
    def test_clean_task_is_zero(self):
        self.assertEqual(score(), (0, []))

    def test_each_retry_adds_one_capped_at_two(self):
        self.assertEqual(score(auto_retries=1)[0], 1)
        self.assertEqual(score(auto_retries=2)[0], 2)
        self.assertEqual(score(auto_retries=5)[0], 2)

    def test_real_test_failures_add_one(self):
        s, why = score(auto_retries=2, real_test_failures=True)
        self.assertEqual(s, 3)
        self.assertTrue(any("регресс" in w for w in why))


class GateRealFailures(unittest.TestCase):
    def setUp(self):
        self.rd = Path(tempfile.mkdtemp())
        (self.rd / "reports" / "history" / "task-4-round-2").mkdir(parents=True)

    def test_no_reports(self):
        self.assertFalse(gate_had_real_failures(self.rd, 4))

    def test_flaky_and_known_failing_do_not_count(self):
        (self.rd / "reports" / "gate-4.md").write_text("    FLAKY (passed on rerun, ignored): A\n    KNOWN-FAILING on the base commit (ignored): B\n", encoding="utf-8")
        self.assertFalse(gate_had_real_failures(self.rd, 4))

    def test_failed_line_in_history_counts(self):
        (self.rd / "reports" / "history" / "task-4-round-2" / "gate-4.md").write_text("    FAILED: Ns.C.M\n", encoding="utf-8")
        self.assertTrue(gate_had_real_failures(self.rd, 4))
        self.assertFalse(gate_had_real_failures(self.rd, 3))


if __name__ == "__main__":
    unittest.main()
