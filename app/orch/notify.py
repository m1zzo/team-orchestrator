"""Telegram notifier for escalations while the lead is not listening. Disabled unless both are set:
env TEAM_ORCH_TG_TOKEN (user-level env var, never stored in files, never logged) and config.json telegram.chat_id.

Run completion (DONE / CLOSED) uses the same notifier via format_run_done_from_state → orchd tg_outbox.

Errors raised by the sender are scrubbed of the token (urllib messages can carry the URL), so callers may log them.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Callable


def token_from_env(env: str) -> str:
    """Process env first, then the user-level env in the registry (set after the server started). Value is never logged."""
    tok = os.environ.get(env, "").strip()
    if tok or os.name != "nt":
        return tok
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return str(winreg.QueryValueEx(k, env)[0] or "").strip()
    except OSError:
        return ""


class TelegramError(RuntimeError):
    pass


def _scrub(text: str, token: str) -> str:
    return text.replace(token, "***") if token else text


def api(token: str, method: str, payload: dict | None = None, timeout: float = 10) -> dict:
    """Call a Bot API method; raises TelegramError with a token-free message."""
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as ex:
        body = ""
        try:
            body = ex.read().decode("utf-8", "replace")[:200]
        except Exception:  # noqa: BLE001
            pass
        raise TelegramError(_scrub(f"HTTP {ex.code} {body}", token)) from None
    except Exception as ex:  # noqa: BLE001
        raise TelegramError(_scrub(f"{type(ex).__name__}: {ex}", token)) from None
    if not d.get("ok"):
        raise TelegramError(_scrub(str(d.get("description") or d)[:200], token))
    return d


def _parse_ts(s: str | None) -> float:
    if not s:
        return 0.0
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def format_run_duration(created: str | None, ended: str | None) -> str:
    secs = max(0, int(_parse_ts(ended) - _parse_ts(created)))
    return f"{secs // 3600}ч {(secs % 3600) // 60}м"


def _fmt_tokens(n: int | None) -> str:
    if n is None:
        return "н/д"
    return f"{int(n):,}".replace(",", " ")


def _fmt_cost(usd: float | None) -> str:
    if usd is None:
        return "н/д"
    return f"${usd:.4f}".rstrip("0").rstrip(".")


def aggregate_run_usage(st: dict, cost_fn: Callable[..., float | None] | None = None) -> tuple[int | None, float | None]:
    """Sum tokens / USD from orchd task usage + run_usage. (None, None) when nothing was recorded."""
    tokens = 0
    cost = 0.0
    cost_known = False
    saw_tokens = False

    def add_cost(u: dict) -> None:
        nonlocal cost, cost_known
        if not cost_fn:
            return
        c = cost_fn(u.get("model"), u.get("in") or 0, u.get("cache_write") or 0, u.get("cache_read") or 0, u.get("out") or 0)
        if c is not None:
            cost_known = True
            cost += float(c)

    for t in (st.get("tasks") or {}).values():
        tok = int(t.get("tokens") or 0)
        if tok:
            saw_tokens = True
            tokens += tok
        for u in t.get("usage") or []:
            add_cost(u)
    for u in st.get("run_usage") or []:
        tot = u.get("total")
        if tot is not None:
            saw_tokens = True
            tokens += int(tot or 0)
        add_cost(u)

    if not saw_tokens:
        return None, None
    return tokens, (round(cost, 4) if cost_known else None)


def format_run_done(
    slug: str,
    outcome: str,
    status: str,
    tasks_total: int,
    tasks_accepted: int,
    tokens: int | None,
    cost_usd: float | None,
    duration: str,
) -> str:
    return (
        f"team-orch: прогон завершён\n"
        f"{slug}\n"
        f"Итог: {outcome} ({status})\n"
        f"Задачи: {tasks_total}/{tasks_accepted} ACCEPTED\n"
        f"Токены: {_fmt_tokens(tokens)}\n"
        f"Стоимость: {_fmt_cost(cost_usd)}\n"
        f"Длительность: {duration}"
    )


def format_run_done_from_state(
    st: dict,
    tasks: list[Any],
    outcome: str,
    status: str,
    ended: str,
    cost_fn: Callable[..., float | None] | None = None,
) -> str:
    tokens, cost = aggregate_run_usage(st, cost_fn)
    accepted = sum(1 for pt in tasks if (st.get("tasks") or {}).get(str(pt.num), {}).get("stage") == "ACCEPTED")
    duration = format_run_duration(st.get("created"), ended)
    return format_run_done(st.get("slug") or "?", outcome, status, len(tasks), accepted, tokens, cost, duration)


def make_notifier(cfg: dict, log=print):
    tg = cfg.get("telegram") or {}
    chat = str(tg.get("chat_id") or "").strip()
    env = tg.get("token_env") or "TEAM_ORCH_TG_TOKEN"
    token = token_from_env(env)
    if not tg.get("enabled", True) or not chat or not token:
        log(f"telegram notifier disabled (chat_id={'set' if chat else 'empty'}, {env}={'set' if token else 'empty'})")
        return None

    def send(text: str) -> None:
        api(token, "sendMessage", {"chat_id": chat, "text": text[:3500], "disable_web_page_preview": True})

    log("telegram notifier enabled")
    return send


def find_chats(cfg: dict) -> dict:
    """getUpdates -> chats that wrote to the bot (newest first). Used by the «Найти chat_id» button / tools/tg_find_chat.py."""
    tg = cfg.get("telegram") or {}
    env = tg.get("token_env") or "TEAM_ORCH_TG_TOKEN"
    token = token_from_env(env)
    if not token:
        return {"ok": False, "error": f"переменная {env} не задана"}
    try:
        me = api(token, "getMe").get("result") or {}
        upd = api(token, "getUpdates", {"timeout": 0, "allowed_updates": ["message", "channel_post", "my_chat_member"]}).get("result") or []
    except TelegramError as ex:
        return {"ok": False, "error": str(ex)}
    chats: dict[str, dict] = {}
    for u in upd:
        m = u.get("message") or u.get("channel_post") or (u.get("my_chat_member") or {})
        c = m.get("chat") or {}
        if "id" not in c:
            continue
        name = c.get("title") or " ".join(x for x in (c.get("first_name"), c.get("last_name")) if x) or c.get("username") or ""
        chats[str(c["id"])] = {"chat_id": str(c["id"]), "type": c.get("type"), "name": name, "username": c.get("username"),
                               "text": str(m.get("text") or "")[:40], "date": m.get("date"), "update_id": u.get("update_id")}
    lst = sorted(chats.values(), key=lambda x: -(x.get("update_id") or 0))
    return {"ok": True, "bot": me.get("username"), "chats": lst}


def send_test(cfg: dict, chat_id: str, text: str = "orchestrator: тест уведомлений") -> dict:
    tg = cfg.get("telegram") or {}
    token = token_from_env(tg.get("token_env") or "TEAM_ORCH_TG_TOKEN")
    if not token:
        return {"ok": False, "error": "токен не задан"}
    try:
        api(token, "sendMessage", {"chat_id": chat_id, "text": text})
        return {"ok": True}
    except TelegramError as ex:
        return {"ok": False, "error": str(ex)}
