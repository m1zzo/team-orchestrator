"""Telegram notification when a run finishes (DONE / CLOSED): text format, no-op without config, no duplicate sends."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

from orch import notify  # noqa: E402
from orch.core import Orchestrator  # noqa: E402
from test_orch import FakeRunner  # noqa: E402


class FormatTest(unittest.TestCase):
    def test_format_run_done_fields(self):
        text = notify.format_run_done("my-run", "DONE", "DONE", 3, 2, 12_500, 1.2345, "2ч 7м")
        self.assertIn("my-run", text)
        self.assertIn("Итог: DONE (DONE)", text)
        self.assertIn("Задачи: 3/2 ACCEPTED", text)
        self.assertIn("12 500", text)
        self.assertIn("$1.2345", text)
        self.assertIn("Длительность: 2ч 7м", text)

    def test_format_missing_usage(self):
        text = notify.format_run_done("x", "CLOSED", "CLOSED", 0, 0, None, None, "0ч 0м")
        self.assertIn("Токены: н/д", text)
        self.assertIn("Стоимость: н/д", text)

    def test_duration(self):
        self.assertEqual(notify.format_run_duration("2026-11-22T10:00:00Z", "2026-11-22T12:07:30Z"), "2ч 7м")


class NotifierTest(unittest.TestCase):
    def test_make_notifier_noop_without_config(self):
        buf = io.StringIO()
        self.assertIsNone(notify.make_notifier({}, log=buf.write))
        self.assertIn("disabled", buf.getvalue().lower())

    def test_api_never_leaks_token(self):
        with mock.patch.object(notify.urllib.request, "urlopen", side_effect=OSError("fail https://api.telegram.org/botSECRET/")):
            with self.assertRaises(notify.TelegramError) as cm:
                notify.api("SECRET", "getMe")
        self.assertNotIn("SECRET", str(cm.exception))


class OrchRunDoneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo = base / "repo"
        self.rd = self.repo / ".cursor" / "teams" / "demo"
        for sub in ("reports", "runs", "state", "mail"):
            (self.rd / sub).mkdir(parents=True)
        (self.rd / "PLAN.md").write_text(
            """# PLAN: demo

## Task 1: only
Status: ACCEPTED
Blocked by: none
Role: backend
UB: off
QA: off
Paths: a.py
Tests: all

Body long enough for lint rules in unit tests ok ok ok ok ok ok.

Acceptance:
- [ ] ok
""",
            encoding="utf-8",
        )
        (self.rd / "run.json").write_text(json.dumps({"slug": "demo", "repo": str(self.repo), "driver": "orch"}), encoding="utf-8")
        self.r = FakeRunner()
        self.sent: list[str] = []

    def tearDown(self):
        if hasattr(self, "o"):
            self.o.store.close()
        self.tmp.cleanup()

    def _orch(self) -> Orchestrator:
        base = Path(self.tmp.name)
        o = Orchestrator(
            {"tg_delay_sec": 0, "lead_idle_sec": 0},
            base / "data",
            self.r,
            notifier=self.sent.append,
            threaded_gates=False,
            schemes_dir=base / "schemes",
        )
        o.register(self.rd)
        st = o.find_run("demo")
        st["created"] = "2026-11-22T10:00:00Z"
        st["status"] = "DONE"
        st["tasks"] = {
            "1": {
                "stage": "ACCEPTED",
                "tokens": 5000,
                "usage": [{"tag": "t1", "total": 5000, "in": 4000, "out": 1000, "model": "m"}],
            }
        }
        o.save(st)
        self.o = o
        return o

    def test_notify_on_done_via_helper(self):
        o = self._orch()
        o.notify_tick()
        self.assertEqual(self.sent, [])
        o._notify_run_finished(o.find_run("demo"), "DONE", ended="2026-11-22T11:30:00Z")
        o.notify_tick()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("demo", self.sent[0])
        self.assertIn("прогон завершён", self.sent[0])
        self.assertIn("30", self.sent[0])  # 1h 30m duration

    def test_no_duplicate_done_and_close(self):
        o = self._orch()
        st = o.find_run("demo")
        o._notify_run_finished(st, "DONE", ended="2026-11-22T11:00:00Z")
        o._notify_run_finished(st, "CLOSED", ended="2026-11-22T11:05:00Z")
        o.notify_tick()
        self.assertEqual(len(self.sent), 1)

    def test_close_run_sends_once(self):
        o = self._orch()
        st = o.find_run("demo")
        st["status"] = "RUNNING"
        st["tasks"]["1"]["stage"] = "CODING"
        o.save(st)
        res = o.close_run("demo", "stop", force=True)
        self.assertTrue(res["ok"], res)
        o.notify_tick()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("CLOSED", self.sent[0])

    def test_no_notifier_is_noop(self):
        base = Path(self.tmp.name)
        o = Orchestrator({"tg_delay_sec": 0}, base / "data", self.r, notifier=None, threaded_gates=False, schemes_dir=base / "schemes")
        o.register(self.rd)
        st = o.find_run("demo")
        st["status"] = "DONE"
        o.save(st)
        o._notify_run_finished(st, "DONE")
        o.notify_tick()
        self.o = o


if __name__ == "__main__":
    unittest.main()