"""Designer stage (E10, PLAN tags, heuristic, lead/cli modes). No subprocesses, no LLM spend."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

from orch import design as dn  # noqa: E402
from orch import planfile as pf  # noqa: E402
from orch.schemes import DEFAULT, merge, validate  # noqa: E402
from test_orch import PLAN, FakeRunner, OrchTest, finish  # noqa: E402


UI_PLAN = """# PLAN: demo

## Task 1: new settings page
Status: TODO
Blocked by: none
Role: frontend
UB: off
QA: off
Design: required
Paths: WpfApp/Pages/SettingsPage.xaml
Tests: all

Build the settings page on the design system with light and dark themes. Body is long enough for tests here.

Acceptance:
- [ ] Settings page renders in both themes
"""

XAML_NO_TAG = """# PLAN: demo

## Task 1: polish settings
Status: TODO
Blocked by: none
Role: frontend
UB: off
QA: off
Paths: WpfApp/Pages/SettingsPage.xaml
Tests: all

Polish the settings page layout and spacing on the existing screen. Body is long enough here.

Acceptance:
- [ ] Layout matches the mockup
"""


class ParseAndHeuristic(unittest.TestCase):
    def test_parse_design_fields(self):
        t = pf.parse("""## Task 1: ui
Status: TODO
UI: true
Design: required
Design-mode: cli
Paths: Views/Foo.xaml
""")[0]
        self.assertEqual(t.ui, True)
        self.assertEqual(t.design, "required")
        self.assertEqual(t.design_mode, "cli")
        t2 = pf.parse("""## Task 2: no
Status: TODO
UI: false
Design: none
Paths: calc.py
""")[0]
        self.assertEqual(t2.ui, False)
        self.assertEqual(t2.design, "none")
        self.assertIsNone(t2.design_mode)

    def test_heuristic_xaml_yes_readme_no(self):
        yes, why = dn.heuristic("settings", "экран настроек", ["WpfApp/Pages/Foo.xaml"])
        self.assertTrue(yes)
        self.assertTrue(any("xaml" in w.lower() or "Foo" in w for w in why))
        no, _ = dn.heuristic("docs", "Document mul in README.md with an example.", ["README.md"])
        self.assertFalse(no)

    def test_lint_hints_only_without_tag(self):
        tagged = pf.parse(UI_PLAN)
        self.assertEqual(dn.lint_hints(tagged), [])
        bare = pf.parse(XAML_NO_TAG)
        hints = dn.lint_hints(bare)
        self.assertEqual(len(hints), 1)
        self.assertIn("похоже на UI — нужен дизайнер?", hints[0])

    def test_needed_rules(self):
        pt = pf.parse(UI_PLAN)[0]
        sch = merge(DEFAULT, {"name": "t", "designer": {"when": "off", "mode": "lead", "lead_review": False}})
        self.assertTrue(dn.needed(pt, sch))  # required overrides off
        pt2 = pf.parse(XAML_NO_TAG)[0]
        sch_plan = merge(DEFAULT, {"name": "t"})
        self.assertFalse(dn.needed(pt2, sch_plan))
        sch_ui = merge(DEFAULT, {"name": "t", "designer": {"when": "ui", "mode": "lead", "lead_review": False}})
        self.assertTrue(dn.needed(pt2, sch_ui))
        none = pf.parse("""## Task 1: x\nStatus: TODO\nDesign: none\nPaths: a.xaml\n\nHello screen body.\n""")[0]
        self.assertFalse(dn.needed(none, sch_ui))

    def test_scheme_validate(self):
        d = merge(DEFAULT, {"name": "std-ok"})
        self.assertEqual(validate(d), [])
        bad = merge(DEFAULT, {"name": "std-ok", "designer": {"when": "always", "mode": "foo", "lead_review": False}})
        errs = validate(bad)
        self.assertTrue(any("designer.when" in e for e in errs))
        self.assertTrue(any("designer.mode" in e for e in errs))


class DesignerFlow(OrchTest):
    def _plan(self, text: str) -> None:
        (self.rd / "PLAN.md").write_text(text, encoding="utf-8")

    def _set_designer(self, **kw) -> None:
        d = self.o.schemes.get("standard") or merge(DEFAULT, {"name": "standard"})
        d.setdefault("designer", {})
        d["designer"].update(kw)
        res = self.o.schemes.save(d)
        self.assertTrue(res.get("ok"), res)

    def test_plain_plan_still_starts_coder(self):
        self.o.submit_plan("demo")
        self.ticks()
        self.assertEqual(self.stage(1), "CODING")
        self.assertEqual(self.r.launched[0][0], "coder")

    def test_required_blocks_until_submit_design(self):
        self._plan(UI_PLAN)
        res = self.o.submit_plan("demo")
        self.assertTrue(res["ok"], res)
        self.ticks()
        self.assertEqual(self.stage(1), "ESCALATED")
        esc = self.open_esc()
        self.assertEqual([e["code"] for e in esc], ["E10"])
        self.assertEqual(self.r.launched, [])
        r = self.o.submit_design("demo", 1, path=None, summary="master-detail, Ds.InfoBar, both themes")
        self.assertTrue(r["ok"], r)
        self.assertTrue((self.rd / "reports" / "design-1.md").is_file())
        first = (self.rd / "reports" / "design-1.md").read_text(encoding="utf-8").splitlines()[0]
        self.assertTrue(first.upper().startswith("DESIGN"))
        self.ticks()
        self.assertEqual(self.stage(1), "CODING")
        self.assertEqual(self.r.launched[0][0], "coder")
        self.assertEqual(self.open_esc(), [])

    def test_e10_accept_skips_design(self):
        self._plan(UI_PLAN)
        self.o.submit_plan("demo")
        self.ticks()
        eid = self.open_esc()[0]["id"]
        r = self.o.resolve(eid, "accept", "дизайн не нужен, макет уже есть")
        self.assertTrue(r["ok"], r)
        self.ticks()
        self.assertEqual(self.stage(1), "CODING")

    def test_when_plan_heuristic_only_hints(self):
        self._plan(XAML_NO_TAG)
        res = self.o.submit_plan("demo")
        self.assertTrue(res["ok"])
        self.assertTrue(res.get("ui_hints"))
        self.assertIn("похоже на UI — нужен дизайнер?", res["ui_hints"][0])
        self.ticks()
        self.assertEqual(self.stage(1), "CODING")
        self.assertEqual(self.open_esc(), [])

    def test_when_ui_heuristic_raises_e10(self):
        self._plan(XAML_NO_TAG)
        self._set_designer(when="ui", mode="lead")
        self.o.submit_plan("demo", scheme="standard")
        self.ticks()
        self.assertEqual(self.stage(1), "ESCALATED")
        self.assertEqual([e["code"] for e in self.open_esc()], ["E10"])
        self.assertEqual(self.r.launched, [])

    def test_design_none_skips_xaml(self):
        text = XAML_NO_TAG.replace("QA: off", "QA: off\nDesign: none", 1)
        self._plan(text)
        self._set_designer(when="ui", mode="lead")
        self.o.submit_plan("demo", scheme="standard")
        self.ticks()
        self.assertEqual(self.stage(1), "CODING")
        self.assertEqual(self.open_esc(), [])

    def test_cli_designer_then_coder(self):
        self._plan(UI_PLAN)
        self._set_designer(when="plan", mode="cli", lead_review=False, cli="cursor", model="composer-2.5")
        self.o.submit_plan("demo", scheme="standard")
        self.ticks()
        self.assertEqual(self.stage(1), "DESIGNING")
        jobs = [j for j in self.r.jobs if j["role"] == "designer"]
        self.assertEqual(len(jobs), 1)
        self.assertTrue(jobs[0].get("write"))
        tag = self.st["tasks"]["1"]["tag"]
        finish(self.rd, tag, report=("design-1.md", "DESIGN: task #1 — READY\n\nmaster-detail\n"))
        self.ticks()
        self.assertEqual(self.stage(1), "CODING")
        self.assertEqual(self.r.launched[-1][0], "coder")

    def test_cli_lead_review(self):
        self._plan(UI_PLAN)
        self._set_designer(when="plan", mode="cli", lead_review=True, cli="cursor", model="composer-2.5")
        self.o.submit_plan("demo", scheme="standard")
        self.ticks()
        tag = self.st["tasks"]["1"]["tag"]
        finish(self.rd, tag, report=("design-1.md", "DESIGN: task #1 — READY\n\nlayout A\n"))
        self.ticks()
        self.assertEqual(self.stage(1), "ESCALATED")
        self.assertEqual(self.open_esc()[0]["code"], "E10")
        self.o.submit_design("demo", 1, summary="принял CLI-макет, чуть уже колонка")
        self.ticks()
        self.assertEqual(self.stage(1), "CODING")

    def test_design_mode_task_override(self):
        text = UI_PLAN.replace("Design: required", "Design: required\nDesign-mode: cli")
        self._plan(text)
        self._set_designer(when="plan", mode="lead", cli="cursor", model="composer-2.5")
        self.o.submit_plan("demo", scheme="standard")
        self.ticks()
        self.assertEqual(self.stage(1), "DESIGNING")
        self.assertTrue(any(j["role"] == "designer" for j in self.r.jobs))

    def test_e1_mentions_design_tag(self):
        # start_run is not used here; raise E1 via missing plan after register of a draft-like run
        brief = self.o._e1_brief(self.st)
        self.assertIn("Design:", brief)
        self.assertIn("похоже на UI", brief)


if __name__ == "__main__":
    unittest.main()
