"""Lead webhook: orchd tells an external lead (Grok Bot / any HTTP receiver) about escalations and run status changes.

Config (config.json):
  "lead_webhook": {"enabled": false, "url": "https://...", "secret_file": "secrets/lead_webhook.secret", "header": "Orchd-Signature"}

Every message is a POST with Content-Type application/json and a Stripe-style signature header:
  <header>: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, f"{t}.{raw_body}")>
The secret is read from a file (never from config, never logged). Sending never blocks orchd: messages go to a small queue
drained by a daemon thread; each message is tried 1 + `retries` times with a short backoff. Logs carry run/code/status only
(no secret, no URL path - the URL itself is a capability).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

BRIEF_MAX = 1500
DEFAULT_HEADER = "Orchd-Signature"


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sign(secret: str, body: bytes, t: int) -> str:
    """Stripe-style value: t=<unix>,v1=<hex hmac_sha256(secret, b"<t>." + body)>."""
    mac = hmac.new(secret.encode("utf-8"), str(t).encode("ascii") + b"." + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def encode_body(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _clip(s: str, n: int = BRIEF_MAX) -> str:
    s = s or ""
    return s if len(s) <= n else s[: n - 1] + "…"


def escalation_payload(st: dict, esc: dict) -> dict:
    return {"source": "orchd", "event": "escalation", "run": st.get("slug"), "esc_id": esc.get("id"), "code": esc.get("code"),
            "kind": esc.get("kind"), "task": esc.get("task"), "title": _clip(str(esc.get("why") or ""), 300),
            "options": list(esc.get("options") or []), "brief": _clip(str(esc.get("brief") or "")),
            "run_dir": st.get("run_dir"), "ts": _iso_now()}


def run_status_payload(st: dict, status: str, task: int | None = None, note: str = "") -> dict:
    stages = [str(t.get("stage")) for t in (st.get("tasks") or {}).values()]
    brief = f"run {st.get('slug')} -> {status}; tasks: {len(stages)}, ACCEPTED: {stages.count('ACCEPTED')}, BLOCKED: {stages.count('BLOCKED')}"
    if task:
        brief += f"; task #{task}"
    if note:
        brief += f"; {note}"
    return {"source": "orchd", "event": "run_status", "run": st.get("slug"), "esc_id": None, "code": f"RUN_{status}",
            "kind": status, "task": task, "title": f"run {st.get('slug')}: {status}" + (f" (task #{task})" if task else ""),
            "options": [], "brief": _clip(brief), "run_dir": st.get("run_dir"), "ts": _iso_now()}


class LeadWebhook:
    def __init__(self, url: str, secret: str, header: str = DEFAULT_HEADER, timeout: float = 8.0, retries: int = 2,
                 backoff: tuple[float, ...] = (2.0, 6.0), log: Callable[[str], None] = print, maxsize: int = 200,
                 opener: Callable[..., Any] | None = None):
        self.url, self.header, self.timeout, self.retries = url, header or DEFAULT_HEADER, timeout, max(0, retries)
        self.backoff, self.log = backoff, log
        self._secret = secret
        self._opener = opener or urllib.request.urlopen
        self._q: queue.Queue[dict] = queue.Queue(maxsize=maxsize)
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.stats: dict[str, Any] = {"sent": 0, "failed": 0, "dropped": 0, "last_ok": None, "last_error": None}

    @property
    def host(self) -> str:
        return urllib.parse.urlsplit(self.url).netloc

    def post_once(self, payload: dict) -> tuple[bool, str]:
        body = encode_body(payload)
        req = urllib.request.Request(self.url, data=body, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": "orchd-lead-webhook/1",
            self.header: sign(self._secret, body, int(time.time()))})
        try:
            with self._opener(req, timeout=self.timeout) as r:
                code = getattr(r, "status", None) or r.getcode()
            return (200 <= int(code) < 300), f"HTTP {code}"
        except urllib.error.HTTPError as ex:
            return False, f"HTTP {ex.code}"
        except Exception as ex:  # noqa: BLE001  (message may carry the URL: keep only the exception type)
            return False, type(ex).__name__

    def post(self, payload: dict) -> bool:
        """Synchronous: 1 + retries attempts. Used by the worker thread and by tools/lead_webhook_ping.py."""
        tag = f"{payload.get('run')} {payload.get('code')}"
        res = ""
        for attempt in range(self.retries + 1):
            ok, res = self.post_once(payload)
            if ok:
                self.stats.update(sent=self.stats["sent"] + 1, last_ok=_iso_now(), last_error=None)
                self.log(f"lead_webhook sent {tag} -> {res} (attempt {attempt + 1}, host {self.host})")
                return True
            self.log(f"lead_webhook attempt {attempt + 1}/{self.retries + 1} failed {tag}: {res}")
            if attempt < self.retries:
                time.sleep(self.backoff[min(attempt, len(self.backoff) - 1)] if self.backoff else 0)
        self.stats.update(failed=self.stats["failed"] + 1, last_error=f"{_iso_now()} {tag}: {res}")
        return False

    def enqueue(self, payload: dict) -> bool:
        """Never blocks: queue + daemon worker. Returns False when the queue is full (message dropped, logged)."""
        try:
            self._q.put_nowait(payload)
        except queue.Full:
            self.stats["dropped"] += 1
            self.log(f"lead_webhook queue full: dropped {payload.get('run')} {payload.get('code')}")
            return False
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._drain, daemon=True, name="orchd-lead-webhook")
                self._thread.start()
        return True

    def _drain(self) -> None:
        while True:
            try:
                p = self._q.get(timeout=30)
            except queue.Empty:
                return
            try:
                self.post(p)
            except Exception as ex:  # noqa: BLE001
                self.log(f"lead_webhook worker error: {type(ex).__name__}")
            finally:
                self._q.task_done()

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Tests only: wait until the queue is empty and the worker is done."""
        end = time.time() + timeout
        while time.time() < end:
            if self._q.unfinished_tasks == 0:
                return True
            time.sleep(0.05)
        return False


def _secret_path(wcfg: dict, base: Path) -> Path | None:
    f = str(wcfg.get("secret_file") or "").strip()
    if not f:
        return None
    p = Path(f)
    return p if p.is_absolute() else base / p


def read_secret(wcfg: dict, base: Path) -> str:
    p = _secret_path(wcfg, base)
    try:
        return p.read_text(encoding="utf-8").strip() if p else ""
    except OSError:
        return ""


def make_lead_webhook(cfg: dict, base: Path, log: Callable[[str], None] = print, force: bool = False) -> LeadWebhook | None:
    """None unless lead_webhook.enabled (or force=True for the ping tool) with a url and a non-empty secret file."""
    w = cfg.get("lead_webhook") or {}
    url = str(w.get("url") or "").strip()
    secret = read_secret(w, base)
    if not (w.get("enabled") or force) or not url or not secret:
        log(f"lead webhook disabled (enabled={bool(w.get('enabled'))}, url={'set' if url else 'empty'}, secret={'set' if secret else 'empty'})")
        return None
    if not url.lower().startswith(("https://", "http://127.0.0.1", "http://localhost")):
        log("lead webhook disabled: url must be https (or localhost)")
        return None
    log(f"lead webhook enabled -> {urllib.parse.urlsplit(url).netloc}")
    return LeadWebhook(url, secret, str(w.get("header") or DEFAULT_HEADER), float(w.get("timeout_sec", 8)),
                       int(w.get("retries", 2)), log=log)


def status_view(cfg: dict, base: Path, hook: LeadWebhook | None) -> dict:
    """For the dashboard: no secret, no URL path."""
    w = cfg.get("lead_webhook") or {}
    url = str(w.get("url") or "")
    p = _secret_path(w, base)
    return {"enabled": bool(w.get("enabled")), "active": hook is not None, "host": urllib.parse.urlsplit(url).netloc,
            "header": str(w.get("header") or DEFAULT_HEADER), "secret_present": bool(read_secret(w, base)),
            "secret_file": str(p) if p else "", **({"stats": dict(hook.stats)} if hook else {})}