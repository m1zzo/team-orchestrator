"""Lead webhook: Stripe-style signature, payload shape, retries, no secret in logs, orchd hooks (escalation/run status)."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

from orch import webhook as wh  # noqa: E402

SECRET = "s3cr3t-" + "ab" * 28


class FakeServer:
    """Records requests; `codes` = status codes to answer with, in order (last one repeats)."""

    def __init__(self, codes=(200,)):
        self.requests: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n)
                i = len(outer.requests)
                outer.requests.append({"headers": dict(self.headers), "body": body, "path": self.path})
                self.send_response(codes[min(i, len(codes) - 1)])
                self.end_headers()

            def log_message(self, *a):  # silence
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/automations/webhook/test-id"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def state():
    return {"slug": "my-run", "run_dir": "G:\\runs\\my-run", "tasks": {"1": {"stage": "ACCEPTED"}, "2": {"stage": "BLOCKED"}}}


class SignTest(unittest.TestCase):
    def test_format_and_value(self):
        body = b'{"a":1}'
        v = wh.sign("k", body, 1700000000)
        m = re.fullmatch(r"t=(\d+),v1=([0-9a-f]{64})", v)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "1700000000")
        self.assertEqual(m.group(2), hmac.new(b"k", b"1700000000." + body, hashlib.sha256).hexdigest())


class PayloadTest(unittest.TestCase):
    def test_escalation_payload_fields_and_clip(self):
        esc = {"id": "e1", "code": "E6", "kind": "LEAD_ACCEPT", "task": 3, "why": "w" * 900, "brief": "b" * 5000, "options": ["accept"]}
        p = wh.escalation_payload(state(), esc)
        for k in ("source", "run", "esc_id", "code", "title", "brief", "run_dir", "ts"):
            self.assertIn(k, p)
        self.assertEqual((p["source"], p["run"], p["esc_id"], p["code"]), ("orchd", "my-run", "e1", "E6"))
        self.assertLessEqual(len(p["brief"]), 1500)
        self.assertRegex(p["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_run_status_payload(self):
        p = wh.run_status_payload(state(), "DONE")
        self.assertEqual((p["code"], p["esc_id"], p["run"]), ("RUN_DONE", None, "my-run"))
        self.assertIn("ACCEPTED: 1", p["brief"])


class SendTest(unittest.TestCase):
    def setUp(self):
        self.logs: list[str] = []

    def hook(self, url, **kw):
        return wh.LeadWebhook(url, SECRET, log=self.logs.append, backoff=(0.01,), **kw)

    def test_signed_post_verifies(self):
        srv = FakeServer()
        self.addCleanup(srv.close)
        h = self.hook(srv.url)
        self.assertTrue(h.post(wh.escalation_payload(state(), {"id": "e1", "code": "E1", "task": None, "why": "x", "brief": "y"})))
        r = srv.requests[0]
        self.assertEqual(r["headers"]["Content-Type"], "application/json")
        m = re.fullmatch(r"t=(\d+),v1=([0-9a-f]{64})", r["headers"]["Orchd-Signature"])
        self.assertIsNotNone(m)
        expect = hmac.new(SECRET.encode(), m.group(1).encode() + b"." + r["body"], hashlib.sha256).hexdigest()
        self.assertTrue(hmac.compare_digest(expect, m.group(2)))
        self.assertEqual(json.loads(r["body"])["esc_id"], "e1")
        self.assertAlmostEqual(int(m.group(1)), __import__("time").time(), delta=30)

    def test_retries_then_success(self):
        srv = FakeServer(codes=(500, 502, 200))
        self.addCleanup(srv.close)
        h = self.hook(srv.url, retries=2)
        self.assertTrue(h.post({"run": "r", "code": "E2"}))
        self.assertEqual(len(srv.requests), 3)
        self.assertEqual(h.stats["sent"], 1)

    def test_gives_up_after_retries(self):
        srv = FakeServer(codes=(500,))
        self.addCleanup(srv.close)
        h = self.hook(srv.url, retries=2)
        self.assertFalse(h.post({"run": "r", "code": "E2"}))
        self.assertEqual(len(srv.requests), 3)  # 1 + 2 retries
        self.assertEqual(h.stats["failed"], 1)

    def test_enqueue_is_async_and_logs_have_no_secret(self):
        srv = FakeServer()
        self.addCleanup(srv.close)
        h = self.hook(srv.url)
        self.assertTrue(h.enqueue({"run": "r", "code": "E7"}))
        self.assertTrue(h.wait_idle(5))
        self.assertEqual(len(srv.requests), 1)
        joined = "\n".join(self.logs)
        self.assertIn("lead_webhook sent r E7", joined)
        self.assertNotIn(SECRET, joined)
        self.assertNotIn("test-id", joined)  # URL path is a capability: not logged

    def test_unreachable_does_not_raise(self):
        h = self.hook("http://127.0.0.1:9/x", retries=1, timeout=0.5)
        self.assertFalse(h.post({"run": "r", "code": "E1"}))
        self.assertNotIn(SECRET, "\n".join(self.logs))


class ConfigTest(unittest.TestCase):
    def test_disabled_by_default_and_requires_secret(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            cfg = {"lead_webhook": {"enabled": False, "url": "https://x.example/h", "secret_file": "s.secret"}}
            self.assertIsNone(wh.make_lead_webhook(cfg, base, lambda m: None))
            (base / "s.secret").write_text(SECRET, encoding="utf-8")
            self.assertIsNone(wh.make_lead_webhook(cfg, base, lambda m: None))  # still disabled
            cfg["lead_webhook"]["enabled"] = True
            h = wh.make_lead_webhook(cfg, base, lambda m: None)
            self.assertIsNotNone(h)
            view = wh.status_view(cfg, base, h)
            self.assertTrue(view["active"] and view["secret_present"])
            self.assertNotIn(SECRET, json.dumps(view))
            self.assertNotIn("/h", view["host"])
            cfg["lead_webhook"]["url"] = "http://evil.example/h"  # plain http to a non-local host is refused
            self.assertIsNone(wh.make_lead_webhook(cfg, base, lambda m: None))


class OrchestratorHookTest(unittest.TestCase):
    """orchd calls the webhook on escalate / pause / close; a missing webhook is a no-op."""

    def setUp(self):
        import test_notify_run_done as tn
        self.h = tn.OrchRunDoneTest("test_no_notifier_is_noop")
        self.h.setUp()
        self.o = self.h._orch()
        self.sent: list[dict] = []

        class Spy:
            def enqueue(inner, p):  # noqa: N805
                self.sent.append(p)
                return True

        self.spy = Spy()

    def tearDown(self):
        self.h.tearDown()

    def test_escalation_enqueued(self):
        self.o.lead_webhook = self.spy
        st = self.o.find_run("demo")
        eid = self.o.escalate(st, None, "E1", "новый прогон: нужен PLAN.md", brief="brief text")
        p = self.sent[-1]
        self.assertEqual((p["code"], p["esc_id"], p["run"], p["brief"]), ("E1", eid, "demo", "brief text"))
        self.assertEqual(p["source"], "orchd")

    def test_pause_and_close_enqueued(self):
        self.o.lead_webhook = self.spy
        st = self.o.find_run("demo")
        st["status"] = "RUNNING"
        self.o.save(st)
        self.o.pause("demo")
        self.assertEqual(self.sent[-1]["code"], "RUN_PAUSED")
        res = self.o.close_run("demo", "stop", force=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.sent[-1]["code"], "RUN_CLOSED")

    def test_no_webhook_is_noop(self):
        st = self.o.find_run("demo")
        self.o.lead_webhook = None
        self.o.escalate(st, None, "E1", "x", brief="b")  # must not raise

    def test_enqueue_error_never_breaks_orchd(self):
        class Boom:
            def enqueue(self, p):
                raise RuntimeError("boom")

        self.o.lead_webhook = Boom()
        st = self.o.find_run("demo")
        self.o.escalate(st, None, "E1", "x", brief="b")


if __name__ == "__main__":
    unittest.main()