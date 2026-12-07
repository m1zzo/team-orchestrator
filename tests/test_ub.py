"""ub-mode toggles: scheme default, per-stage override, PLAN `UB:`/`UB-roles:`, lead's run option (no subprocesses)."""
from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_orch import PLAN, FakeRunner, finish  # noqa: E402  (shared harness)

from orch.core import Orchestrator  # noqa: E402

from orch import planfile as pf  # noqa: E402
from orch.schemes import DEFAULT, PRESETS, merge, ub_summary, validate  # noqa: E402


NO_UB = re.sub(r"(?m)^UB: off\n", "", PLAN)


def ub_line(rd, n):
    return pf.field_value(pf.task(pf.read(rd / "PLAN.md")[0], n).body, "UB")


class UbRunner(FakeRunner):
    """Records what `UB:` line run_engine would have seen when each role was launched / each prompt was built."""
    def __init__(self, rd_ref):
        super().__init__()
        self.rd_ref = rd_ref
        self.seen: list[tuple[str, str | None]] = []

    def launch_role(self, rd, role, task, model=None, cli="cursor"):
        self.seen.append((role, ub_line(rd, task)))
        return super().launch_role(rd, role, task, model, cli)

    def reviewer_prompt(self, rd, task):
        v = ub_line(rd, task)
        self.seen.append(("reviewer_prompt", v))
        return f"REVIEWER PROMPT ub={v}"


class UbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo = base / "repo"
        self.rd = self.repo / ".cursor" / "teams" / "demo"
        for sub in ("reports", "runs", "state", "mail"):
            (self.rd / sub).mkdir(parents=True)
        self.set_plan(PLAN.replace("UB: off", "UB: on", 1))
        (self.rd / "run.json").write_text(json.dumps({"slug": "demo", "repo": str(self.repo), "driver": "orch"}), encoding="utf-8")
        self.r = UbRunner(self.rd)
        self.o = Orchestrator({"max_parallel": 4, "max_auto_retries": 2, "lead_idle_sec": 0, "worktrees_dir": str(base / "wt")},
                              base / "data", self.r, notifier=lambda m: None, threaded_gates=False, schemes_dir=base / "schemes")
        self.o.register(self.rd)
        self.st = self.o.find_run("demo")

    def tearDown(self):
        self.o.store.close()
        self.tmp.cleanup()

    def ticks(self, k=3):
        for _ in range(k):
            self.o.tick(self.st)

    def set_plan(self, text):
        (self.rd / "PLAN.md").write_text(text, encoding="utf-8")

    def to_review(self, n=1):
        finish(self.rd, self.st["tasks"][str(n)]["tag"])
        self.ticks()

    # --- opt-in: nothing says UB -> off, and run_engine still gets an explicit `UB: off` (missing line = on there)
    def test_default_off_explicit_line_then_restored(self):
        self.set_plan(NO_UB)
        self.o.submit_plan("demo")
        self.assertEqual(self.r.seen, [("coder", "off")])
        self.assertIsNone(ub_line(self.rd, 1))  # put back as it was
        self.assertEqual(self.st["tasks"]["1"]["ub"]["coder"], {"on": False, "src": "схема standard"})

    def test_plan_on_enables(self):
        self.o.submit_plan("demo")  # setUp PLAN: task 1 `UB: on`
        self.assertEqual(self.r.seen, [("coder", "on")])
        self.assertEqual(self.st["tasks"]["1"]["ub"]["coder"]["src"], "PLAN UB: on")

    def test_run_option_and_role_mask(self):
        self.set_plan(NO_UB)
        res = self.o.submit_plan("demo", scheme="light", ub="on")
        self.assertEqual(res["ub_resolved"], {"on": True, "src": "lead (прогон)"})
        self.assertEqual(res["per_task"][0]["ub"], {"coder": "on", "reviewer": "off", "accepter": "on"})  # light masks its reviewer
        self.to_review()
        self.assertEqual(self.r.seen[-1], ("reviewer", "off"))
        self.assertIn("без UB", self.st["tasks"]["1"]["ub"]["reviewer:general"]["src"])
        finish(self.rd, "reviewer-task-1", report=("review-1.md", "REVIEW: task #1 — OK\n"))
        self.ticks()
        self.assertEqual(self.r.seen[-1], ("accepter", "on"))
        self.assertIsNone(ub_line(self.rd, 1))
        self.assertFalse(self.o.submit_plan("demo", ub="maybe")["ok"])

    def test_plan_off_beats_run_on(self):
        self.set_plan(PLAN)  # UB: off
        self.o.submit_plan("demo", ub="on")
        self.assertEqual(self.r.seen, [("coder", "off")])

    def test_plan_ub_roles_beats_everything(self):
        self.set_plan(PLAN.replace("UB: off\n", "UB: off\nUB-roles: coder=on\n", 1))
        self.o.submit_plan("demo", ub="off")
        self.assertEqual(self.r.seen, [("coder", "on")])
        self.assertEqual(ub_line(self.rd, 1), "off")
        self.assertEqual(self.st["tasks"]["1"]["ub"]["coder"]["src"], "PLAN UB-roles")

    def test_repo_file_rule_with_roles(self):
        self.set_plan(NO_UB)
        (self.repo / ".team-orch.json").write_text(json.dumps({"ub": "on", "ub_roles": {"reviewer": "off"}}), encoding="utf-8")
        self.o.submit_plan("demo")
        self.assertEqual(self.r.seen, [("coder", "on")])
        self.assertEqual(self.st["tasks"]["1"]["ub"]["coder"]["src"], "репозиторий: .team-orch.json")
        self.to_review()
        self.assertEqual(self.r.seen[-1], ("reviewer", "off"))

    def test_agents_md_line(self):
        self.set_plan(NO_UB)
        (self.repo / "AGENTS.md").write_text("# rules\n- ub-mode: on\n", encoding="utf-8")
        self.o.submit_plan("demo")
        self.assertEqual(self.r.seen, [("coder", "on")])

    def test_settings_override_beats_repo_file_run_beats_override(self):
        self.set_plan(NO_UB)
        (self.repo / "AGENTS.md").write_text("ub-mode: on\n", encoding="utf-8")
        self.o.repo_ub = {str(self.repo): "off"}
        self.assertEqual(self.o.ub_enabled(self.st, None, self.o.scheme(self.st)), (False, "настройки репозитория"))
        self.st["ub"] = "on"
        self.assertEqual(self.o.ub_enabled(self.st, None, self.o.scheme(self.st)), (True, "lead (прогон)"))

    def test_heavy_extra_reviewers_masked(self):
        self.set_plan(NO_UB)
        self.o.submit_plan("demo", scheme="heavy", ub="on")
        self.to_review()
        self.assertIn(("reviewer", "on"), self.r.seen)
        jobs = {j["tag"]: j["prompt"] for j in self.r.jobs}
        self.assertIn("ub=on", jobs["swarm-review-tests-task-1"])
        self.assertIn("ub=off", jobs["swarm-review-scope-task-1"])
        self.assertIsNone(ub_line(self.rd, 1))
        self.assertEqual([x["ub"] for x in self.st["tasks"]["1"]["review_plan"]], [True, True, False])

    def test_run_detail_and_e1(self):
        self.set_plan(NO_UB)
        self.o.submit_plan("demo", scheme="light")
        d = self.o.run_detail("demo")
        self.assertEqual(d["run"]["ub_resolved"]["on"], False)
        ub = d["tasks"][0]["ub"]
        self.assertEqual(ub["enabled"], {"on": False, "src": "схема light"})
        self.assertIn("ub-mode", self.o._e1_brief(self.st))
        self.assertIn("выкл", self.o._ub_line(self.st))

    def test_template_ub_on_stripped(self):
        p = self.rd / "PLAN.md"
        p.write_text("## Task 1: x\nStatus: TODO\nRole: none\nUB: on\nQA: on\n", encoding="utf-8")
        self.o._strip_template_ub(p)
        self.assertNotIn("UB:", p.read_text(encoding="utf-8"))


class UbSchemeTest(unittest.TestCase):
    def test_presets_and_validation(self):
        got = {n: ub_summary(merge(DEFAULT, o)) for n, o in PRESETS.items()}
        self.assertTrue(all((merge(DEFAULT, o).get("ub") == "off") for o in PRESETS.values()))  # opt-in
        self.assertEqual(got["standard"], "UB по прогону/репо")
        self.assertIn("ревью scope", got["heavy"])
        self.assertIn("ревью general", got["light"])
        bad = merge(DEFAULT, {"name": "x", "ub": "maybe", "qa_engine": {"ub": "on"}, "coder": {"ub": 1}})
        errs = validate(bad)
        self.assertTrue(any(e.startswith("ub:") for e in errs))
        self.assertTrue(any(e.startswith("qa.ub") for e in errs))
        self.assertTrue(any(e.startswith("coder.ub") for e in errs))

    def test_main_repo_of_worktree(self):
        from orch import ubrule
        with tempfile.TemporaryDirectory() as td:
            main, wt = Path(td) / "main", Path(td) / "main.wt" / "feat"
            (main / ".git" / "worktrees" / "feat").mkdir(parents=True)
            wt.mkdir(parents=True)
            (wt / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'feat'}\n", encoding="utf-8")
            self.assertEqual(ubrule.main_repo(wt), main)
            self.assertEqual(ubrule.main_repo(main), main)

    def test_planfile_fields(self):
        t = pf.parse("## Task 1: a\nStatus: TODO\nUB: OFF\nUB-roles: reviewer=on; all=off, junk\n")[0]
        self.assertIs(t.ub, False)
        self.assertEqual(t.ub_roles, {"reviewer": True, "all": False})


if __name__ == "__main__":
    unittest.main()
