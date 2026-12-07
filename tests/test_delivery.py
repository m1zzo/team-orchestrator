"""Step 11: delivery guarantees — lossless cursor (has_more), seq integrity on DB failure / divergence, restart, ack +
delivered, Telegram (no grace, reminders, retries), orch_wait, Claude Code hook decisions, hooks installer, MCP _orch."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tools" / "hooks"))
sys.path.insert(0, str(ROOT / "mcp"))

from orch.core import Orchestrator  # noqa: E402
from test_orch import PLAN, FakeRunner  # noqa: E402
import mcp_clients as mc  # noqa: E402
import orch_hooklib as HL  # noqa: E402
import orch_stop_hook as SH  # noqa: E402
import orch_context_hook as CH  # noqa: E402
import orch_wait as OW  # noqa: E402
import mcp_server as MS  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.b = Path(self.tmp.name)
        self.repo = self.b / "repo"
        self.rd = self.repo / ".cursor" / "teams" / "demo"
        for sub in ("reports", "runs", "state", "mail"):
            (self.rd / sub).mkdir(parents=True)
        (self.rd / "PLAN.md").write_text(PLAN, encoding="utf-8")
        (self.rd / "run.json").write_text(json.dumps({"slug": "demo", "repo": str(self.repo), "driver": "orch"}), encoding="utf-8")
        self.r = FakeRunner()
        self.sent: list[str] = []
        self.objs: list[Orchestrator] = []

    def tearDown(self):
        for o in self.objs:
            try:
                o.store.close()
            except Exception:
                pass
        self.tmp.cleanup()

    def orch(self, notifier=None, **cfg) -> Orchestrator:
        o = Orchestrator({"lead_idle_sec": 0, **cfg}, self.b / "data", self.r, notifier=notifier, threaded_gates=False,
                         schemes_dir=self.b / "schemes")
        self.objs.append(o)
        o.register(self.rd)
        return o

    def restart(self, o: Orchestrator, **kw) -> Orchestrator:
        o.store.close()
        self.objs.remove(o)
        return self.orch(**kw)


class CursorTest(Base):
    def test_backlog_over_50_is_paged_without_loss(self):
        o = self.orch()
        c0 = o.cursor()
        for i in range(120):
            o.emit("x", None, None, f"e{i}")
        got, cur, pages = [], c0, 0
        while True:
            w = o.wait(cur, 0, limit=50)
            got += [e["seq"] for e in w["events"]]
            pages += 1
            self.assertEqual(w["cursor"], f"{o.gen}:{got[-1]}")  # cursor of the LAST DELIVERED event
            cur = w["cursor"]
            if not w["has_more"]:
                break
        self.assertEqual(pages, 3)
        self.assertEqual(got, list(range(int(c0.split(":")[1]) + 1, o.seq + 1)))
        # old in-memory tail does not matter: page from the DB as well
        o.events = o.events[-5:]
        w = o.wait(c0, 0, limit=200)
        self.assertEqual(len(w["events"]), 120)
        self.assertFalse(w["has_more"])

    def test_db_failure_does_not_advance_seq_and_flushes_in_order(self):
        o = self.orch()
        s0, c0 = o.seq, o.cursor()
        real = o.store.append
        with mock.patch.object(o.store, "append", side_effect=sqlite3.OperationalError("database is locked")):
            o.emit("a", None, None, "first")
            o.emit("b", None, None, "second")
            self.assertEqual(o.seq, s0)                       # no memory-only seq numbers
            self.assertTrue(o.wait(c0, 0)["timed_out"])       # not visible until persisted
            self.assertEqual(o.lead_state()["events_queued"], 2)
        self.assertIs(o.store.append.__func__, real.__func__)
        o.tick_all()                                          # periodic flush
        w = o.wait(c0, 0)
        self.assertEqual([e["kind"] for e in w["events"]], ["a", "b"])
        self.assertEqual([e["seq"] for e in w["events"]], [s0 + 1, s0 + 2])

    def test_db_behind_hwm_on_restart_bumps_generation(self):
        o = self.orch()
        for i in range(5):
            o.emit("x", None, None, str(i))
        old_cur, gen = o.cursor(), o.gen
        o.store.close()
        self.objs.remove(o)
        con = sqlite3.connect(str(self.b / "data" / "orch.db"))   # "restored from an older copy": last 3 events gone
        con.execute("DELETE FROM orch_events WHERE seq > (SELECT MAX(seq) - 3 FROM orch_events)")
        con.commit()
        con.close()
        o2 = self.orch()
        self.assertNotEqual(o2.gen, gen)
        o2.emit("y", None)
        o2.emit("z", None)
        self.assertTrue(o2.wait(old_cur, 0)["gap"])            # never silently re-used seq numbers

    def test_runtime_divergence_bumps_generation(self):
        o = self.orch()
        o.emit("x", None)
        cur, gen = o.cursor(), o.gen
        with mock.patch.object(o.store, "append", return_value=1):
            o.emit("y", None)
        self.assertNotEqual(o.gen, gen)
        self.assertTrue(o.wait(cur, 0)["gap"])

    def test_lead_cursor_persists_and_is_default_for_lead_clients(self):
        o = self.orch()
        o.emit("a", None)
        w = o.wait(None, 0, client="mcp")                     # first call: tail + current cursor
        lc = w["cursor"]
        o.emit("b", None)
        o2 = self.restart(o)
        self.assertEqual(o2.lead_cursor, lc)
        w2 = o2.wait(None, 0, client="orch_wait")             # resumes from the lead's last read position
        self.assertEqual([e["kind"] for e in w2["events"]], ["b"])
        self.assertTrue(o2.wait(None, 0)["events"])           # non-lead (UI) without cursor: tail, no commit
        self.assertEqual(o2.lead_cursor, w2["cursor"])


class AckTest(Base):
    def test_ack_delivered_resolve_and_restart(self):
        o = self.orch()
        o.submit_plan("demo")
        st = o.find_run("demo")
        e1 = o.escalate(st, 1, "E3", "вопрос 1")
        e2 = o.escalate(st, None, "E5", "пересечение")
        self.assertEqual({x["id"] for x in o.unacked()}, {e1, e2})
        o.mark_delivered([e1], "mcp")
        self.assertTrue(o.find_run("demo")["escalations"][e1]["delivered"])
        r = o.ack([e1, "nope"], "позже")
        self.assertEqual((r["acked"], r["unknown"], r["ok"]), ([e1], ["nope"], False))
        self.assertEqual([x["id"] for x in o.unacked()], [e2])
        self.assertEqual(o.ack([e1])["already"], [e1])
        w = o.wait(None, 0, client="mcp")
        self.assertEqual([x["id"] for x in w["unacked"]], [e2])
        self.assertEqual(len(w["open_escalations"]), 2)       # acked stays open until resolve
        self.assertTrue(o.resolve(e2, "accept")["ok"])         # resolve acks
        self.assertEqual(o.unacked(), [])
        o2 = self.restart(o)
        self.assertTrue(o2.find_run("demo")["escalations"][e1]["acked"])
        h = {x["id"]: x for x in o2.store.history(resolved_only=False)}
        self.assertTrue(h[e1]["acked"] and h[e1]["delivered"])
        e3 = o2.escalate(o2.find_run("demo"), 2, "E3", "q3")
        self.assertEqual(o2.ack(["all"])["acked"], [e3])

    def test_lead_state_and_active_runs(self):
        o = self.orch()
        self.assertEqual(o.lead_state()["active_runs"], [])   # DRAFT: nothing to wait for
        o.submit_plan("demo")
        ls = o.lead_state()
        self.assertEqual(ls["active_runs"][0]["run"], "demo")
        self.assertEqual(ls["active_runs"][0]["in_flight"], 1)
        self.assertFalse(ls["bg_wait"]["live"])


class TelegramTest(Base):
    def test_delay_then_only_unresolved_unacked(self):
        clock = [time.time()]
        o = self.orch(notifier=self.sent.append, lead_idle_sec=120, tg_reminder_min=0)
        o.now = lambda: clock[0]
        o.submit_plan("demo")
        st = o.find_run("demo")
        e1 = o.escalate(st, 1, "E3", "q1")                     # stays open
        e2 = o.escalate(st, 2, "E3", "q2")                     # acked inside the delay
        e3 = o.escalate(st, 3, "E3", "q3")                     # only delivered to the lead: still counts
        o.bg_waiters["w1"] = {"pid": os.getpid(), "last_seen": o.now(), "until": o.now() + 600, "inflight": False}
        self.assertTrue(o.waiting_now())                       # a live orch_wait does not cancel the message either
        self.assertEqual(self.sent, [])                        # default delay 120 s
        o.mark_delivered([e3], "orch_wait")
        o.ack([e2])
        clock[0] += 119
        o.notify_tick()
        self.assertEqual(self.sent, [])
        clock[0] += 2
        o.notify_tick()
        o.notify_tick()
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(any(e1 in m for m in self.sent) and any(e3 in m for m in self.sent))
        self.assertFalse(any(e2 in m for m in self.sent))
        self.assertEqual(st["escalations"][e2].get("tg_skipped"), "acked")

    def test_delay_survives_restart_and_resolve_cancels(self):
        clock = [time.time()]
        o = self.orch(notifier=self.sent.append, tg_delay_sec=60, tg_reminder_min=0)
        o.now = lambda: clock[0]
        o.submit_plan("demo")
        st = o.find_run("demo")
        e1 = o.escalate(st, 1, "E3", "q1")
        e2 = o.escalate(st, 2, "E3", "q2")
        clock[0] += 30
        o2 = self.restart(o, notifier=self.sent.append, tg_delay_sec=60, tg_reminder_min=0)
        o2.now = lambda: clock[0]
        o2.notify_tick()
        self.assertEqual(self.sent, [])
        st2 = o2.find_run("demo")
        st2["escalations"][e2]["status"] = "resolved"           # resolve path (status != open) inside the delay
        clock[0] += 31
        o2.notify_tick()
        o2.notify_tick()
        self.assertEqual(len(self.sent), 1)
        self.assertIn(e1, self.sent[0])
        o3 = self.restart(o2, notifier=self.sent.append, tg_delay_sec=60, tg_reminder_min=0)
        o3.now = lambda: clock[0]
        o3.notify_tick()
        self.assertEqual(len(self.sent), 1)                    # sent once, not again after another restart

    def test_queued_retry_dropped_after_ack(self):
        clock = [1000.0]
        calls: list[float] = []

        def down(text):
            calls.append(clock[0])
            raise RuntimeError("HTTP 502")
        o = self.orch(notifier=down, tg_delay_sec=0, tg_reminder_min=0)
        o.now = lambda: clock[0]
        o.submit_plan("demo")
        eid = o.escalate(o.find_run("demo"), 1, "E3", "q")
        self.assertEqual(len(calls), 1)
        o.ack([eid])
        clock[0] += 60
        o.notify_tick()
        self.assertEqual(len(calls), 1)
        self.assertEqual(o.tg_outbox, [])

    def test_reminder_after_10_min_once_per_interval_and_ack_stops_it(self):
        clock = [time.time()]
        o = self.orch(notifier=self.sent.append, tg_reminder_min=10, tg_max_reminders=2, tg_delay_sec=0)
        o.now = lambda: clock[0]
        o.submit_plan("demo")
        st = o.find_run("demo")
        eid = o.escalate(st, 1, "E3", "q")
        e2 = o.escalate(st, 2, "E3", "q2")
        self.assertEqual(len(self.sent), 2)
        clock[0] += 9 * 60
        o.notify_tick()
        self.assertEqual(len(self.sent), 2)
        o.ack([e2])
        clock[0] += 2 * 60                                     # 11 min
        o.notify_tick()
        o.notify_tick()
        self.assertEqual(len(self.sent), 3)
        self.assertIn("⏰", self.sent[-1])
        self.assertIn(eid, self.sent[-1])
        clock[0] += 10 * 60
        o.notify_tick()
        clock[0] += 60 * 60
        o.notify_tick()
        self.assertEqual(len(self.sent), 4)                    # tg_max_reminders=2
        self.assertEqual(o.find_run("demo")["escalations"][eid]["reminded"], 2)

    def test_failed_send_retried_with_backoff(self):
        clock = [1000.0]
        calls = []

        def flaky(text):
            calls.append(clock[0])
            if len(calls) < 3:
                raise RuntimeError("HTTP 502")
        logs: list[str] = []
        o = Orchestrator({"tg_reminder_min": 0, "tg_delay_sec": 0}, self.b / "data", self.r, notifier=flaky, threaded_gates=False,
                         schemes_dir=self.b / "schemes", log=logs.append)
        self.objs.append(o)
        o.register(self.rd)
        o.now = lambda: clock[0]
        o.submit_plan("demo")
        o.escalate(o.find_run("demo"), 1, "E3", "q")
        self.assertEqual(len(calls), 1)
        o.notify_tick()
        self.assertEqual(len(calls), 1)                        # backoff 5 s not elapsed
        clock[0] += 5
        o.notify_tick()
        self.assertEqual(len(calls), 2)
        clock[0] += 9
        o.notify_tick()
        self.assertEqual(len(calls), 2)                        # 10 s now
        clock[0] += 1
        o.notify_tick()
        self.assertEqual(len(calls), 3)
        self.assertEqual(o.tg_outbox, [])
        self.assertTrue(any("retry in" in m for m in logs))

    def test_notify_scrubs_token(self):
        from orch import notify
        with mock.patch.object(notify.urllib.request, "urlopen", side_effect=OSError("boom https://api.telegram.org/botSECRET123/x")):
            with self.assertRaises(notify.TelegramError) as cm:
                notify.api("SECRET123", "getMe")
        self.assertNotIn("SECRET123", str(cm.exception))


class HookTest(Base):
    def state(self, active=True, live=False, unacked=()):
        return {"cursor": "1:5", "lead_cursor": "1:3", "events_since_lead_cursor": 2,
                "active_runs": [{"run": "demo", "status": "RUNNING", "in_flight": 1, "waiting_lead": 0, "scouting": False}] if active else [],
                "unacked": list(unacked), "open": len(unacked), "bg_wait": {"live": live, "waiters": []}}

    def test_stop_hook_decisions(self):
        now = 10_000.0
        self.assertIsNone(SH.decide({"stop_hook_active": True}, self.state(), True, 0, now))
        self.assertIsNone(SH.decide({}, self.state(), False, 0, now))            # not a lead session
        self.assertIsNone(SH.decide({}, None, True, 0, now))                      # orchd down -> fail open
        self.assertIsNone(SH.decide({}, self.state(active=False), True, 0, now))  # nothing running
        self.assertIsNone(SH.decide({}, self.state(live=True), True, 0, now))     # orch_wait alive
        self.assertIsNone(SH.decide({}, self.state(), True, now - 30, now))       # cooldown
        un = [{"id": "e1", "code": "E6", "kind": "LEAD_ACCEPT", "run": "demo", "task": 1, "why": "w", "age_min": 3, "delivered": None}]
        out = SH.decide({}, self.state(unacked=un), True, 0, now)
        self.assertEqual(out["decision"], "block")
        self.assertIn("orch_wait.py", out["reason"])
        self.assertIn("run_in_background", out["reason"])
        self.assertIn("e1 E6", out["reason"])

    def test_context_hook_decisions(self):
        un = [{"id": "e1", "code": "E3", "kind": "QUESTION", "run": "demo", "task": 2, "why": "w", "age_min": 12, "delivered": None}]
        self.assertIsNone(CH.decide("prompt", {}, self.state(), False))
        self.assertIsNone(CH.decide("prompt", {}, self.state(active=False), True))
        out = CH.decide("prompt", {}, self.state(unacked=un), True)
        ctx = out["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "UserPromptSubmit")
        self.assertIn("e1 E3", ctx["additionalContext"])
        self.assertIn("НЕ запущено", ctx["additionalContext"])
        self.assertIn("1:3", ctx["additionalContext"])
        self.assertIsNone(CH.decide("session", {"source": "startup"}, self.state(unacked=un), True))
        out = CH.decide("session", {"source": "compact"}, self.state(unacked=un), True)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("сжат", out["hookSpecificOutput"]["additionalContext"])

    def test_lead_detection_incremental(self):
        cache = self.b / "hs.json"
        tr = self.b / "t.jsonl"
        tr.write_text('{"type":"user","message":"hi"}\n' * 1000, encoding="utf-8")
        with mock.patch.object(HL, "CACHE", cache), mock.patch.dict(os.environ, {"TEAM_ORCH_LEAD": ""}):
            self.assertFalse(HL.is_lead_session("s1", str(tr)))
            off = json.loads(cache.read_text())["s1"]["offset"]
            self.assertEqual(off, tr.stat().st_size)
            with tr.open("a", encoding="utf-8") as f:
                f.write('{"type":"assistant","name":"mcp__team-orch__status"}\n')
            self.assertTrue(HL.is_lead_session("s1", str(tr)))
            self.assertTrue(HL.is_lead_session("s1", None))     # cached
            self.assertFalse(HL.is_lead_session("s2", None))
        with mock.patch.dict(os.environ, {"TEAM_ORCH_LEAD": "1"}):
            self.assertTrue(HL.is_lead_session("s3", None))

    def test_stop_hook_main_end_to_end(self):
        cache = self.b / "hs.json"
        tr = self.b / "t.jsonl"
        tr.write_text('{"x":"orch_wait.py"}\n', encoding="utf-8")
        inp = json.dumps({"session_id": "s9", "transcript_path": str(tr), "stop_hook_active": False}).encode()
        buf = io.BytesIO()
        fake_out = mock.Mock(buffer=buf)
        with mock.patch.object(HL, "CACHE", cache), mock.patch.object(HL, "lead_state", return_value=self.state()), \
                mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(inp))), mock.patch.object(sys, "stdout", fake_out), \
                mock.patch.dict(os.environ, {"TEAM_ORCH_LEAD": ""}):
            self.assertEqual(SH.main(), 0)
        self.assertEqual(json.loads(buf.getvalue())["decision"], "block")
        buf2 = io.BytesIO()
        with mock.patch.object(HL, "CACHE", cache), mock.patch.object(HL, "lead_state", return_value=self.state()), \
                mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(inp))), mock.patch.object(sys, "stdout", mock.Mock(buffer=buf2)):
            SH.main()
        self.assertEqual(buf2.getvalue(), b"")                  # cooldown: no second block right away


class HooksInstallerTest(Base):
    def test_install_preview_backup_idempotent_uninstall(self):
        home = self.b / "home"
        (home / ".claude").mkdir(parents=True)
        p = home / ".claude" / "settings.json"
        other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}
        p.write_text(json.dumps({"model": "opus", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "notify.exe"}]}],
                                                            "PreToolUse": [other]}}, indent=2) + "\n", encoding="utf-8")
        env = {"USERPROFILE": str(home)}
        st = mc.hooks_status(env)
        self.assertFalse(st["installed"])
        dry = mc.hooks_install(dry_run=True, env=env)
        self.assertIn("orch_stop_hook.py", dry["diff"])
        self.assertEqual(json.loads(p.read_text())["hooks"]["PreToolUse"], [other])   # dry run wrote nothing
        res = mc.hooks_install(dry_run=False, env=env)
        self.assertTrue(res["ok"] and res["backup"] and Path(res["backup"]).is_file())
        d = json.loads(p.read_text())
        self.assertEqual(d["model"], "opus")
        self.assertEqual(d["hooks"]["PreToolUse"], [other])
        self.assertEqual(len(d["hooks"]["Stop"]), 2)                                  # foreign Stop hook kept
        self.assertEqual({g.get("matcher") for g in d["hooks"]["SessionStart"]}, {"compact", "resume"})
        st = mc.hooks_status(env)
        self.assertTrue(st["installed"] and st["up_to_date"])
        self.assertTrue(mc.hooks_install(dry_run=False, env=env).get("unchanged"))
        mc.hooks_uninstall(dry_run=False, env=env)
        d = json.loads(p.read_text())
        self.assertEqual(d["hooks"], {"Stop": [{"hooks": [{"type": "command", "command": "notify.exe"}]}], "PreToolUse": [other]})


class OrchWaitTest(unittest.TestCase):
    def run_main(self, responses, argv):
        seq = list(responses)

        def fake(method, path, params=None, body=None, timeout=10.0):
            key = path
            for i, (k, v) in enumerate(seq):
                if k == key:
                    seq.pop(i)
                    if isinstance(v, Exception):
                        raise v
                    return v
            if path == "/orch/lead/waiter_bye":
                return {"ok": True}
            raise OW.Down("no fake for " + path)
        out = io.StringIO()
        with mock.patch.object(OW, "call", side_effect=fake), mock.patch.object(sys, "argv", ["orch_wait.py"] + argv), \
                redirect_stdout(out), mock.patch.object(OW.time, "sleep"):
            code = OW.main()
        return code, out.getvalue()

    def test_wakes_on_unacked_with_briefs(self):
        un = [{"id": "e1", "code": "E6", "kind": "LEAD_ACCEPT", "run": "demo", "task": 1, "why": "w", "age_min": 1, "created": "2026-11-21T07:00:00Z"}]
        code, out = self.run_main([
            ("/orch/wait", {"cursor": "1:7", "events": [{"ts": "2026-11-21T07:00:00Z", "kind": "escalation", "run": "demo", "task": 1, "text": "E6"}],
                            "has_more": False, "unacked": un}),
            ("/orch/escalations", {"escalations": [{"id": "e1", "brief": "BRIEF TEXT", "options": ["accept", "block"]}]}),
        ], ["--max", "60"])
        self.assertEqual(code, 0)
        self.assertIn("ORCH_WAKE unacked=1 cursor=1:7", out)
        self.assertIn("BRIEF TEXT", out)
        self.assertIn("accept, block", out)

    def test_pages_has_more_then_idle(self):
        code, out = self.run_main([
            ("/orch/wait", {"cursor": "1:50", "events": [{"kind": "x", "seq": i} for i in range(50)], "has_more": True, "unacked": []}),
            ("/orch/wait", {"cursor": "1:60", "events": [{"kind": "y"}], "has_more": False, "unacked": []}),
            ("/orch/lead/state", {"active_runs": [], "open": 0}),
        ], ["--max", "60"])
        self.assertEqual(code, 3)
        self.assertIn("ORCH_IDLE", out)
        self.assertIn("cursor=1:60", out)

    def test_down_and_timeout(self):
        code, out = self.run_main([], ["--max", "60", "--down-sec", "0"])
        self.assertEqual(code, 2)
        self.assertIn("ORCH_DOWN", out)
        code, out = self.run_main([], ["--max", "0.000001"])
        self.assertEqual(code, 1)
        self.assertIn("ORCH_TIMEOUT", out)


class McpSummaryTest(unittest.TestCase):
    def test_every_tool_response_has_orch_summary(self):
        state = {"unacked": [{"id": "e1", "code": "E6", "run": "demo", "task": 1, "age_min": 2, "delivered": None}], "open": 1,
                 "active_runs": [{"run": "demo"}], "bg_wait": {"live": False}, "cursor": "1:9"}

        def fake_http(method, path, params=None, body=None, timeout=30):
            if path == "/orch/lead/state":
                return state
            if path == "/orch/ack":
                return {"ok": True, "acked": body["ids"]}
            return {"ok": True}
        with mock.patch.object(MS, "http", side_effect=fake_http):
            d = MS.with_summary(MS.handle_call("ack", {"ids": ["e1"]}))
            self.assertEqual(d["acked"], ["e1"])
            self.assertIn("e1 E6 demo #1 (2 мин) NEW", d["_orch"]["unacked"])
            self.assertIn("orch_wait.py", d["_orch"]["todo"])
            s = MS.with_summary("skill text")
            self.assertIn("_orch:", s)
        names = {t["name"] for t in MS.TOOLS}
        self.assertIn("ack", names)
        self.assertIn("orch_wait.py", MS.INSTRUCTIONS)


if __name__ == "__main__":
    unittest.main()
