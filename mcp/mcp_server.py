"""team-orch MCP server (stdio, stdlib only) for the interactive lead in Claude Code.

Thin client of orchd's HTTP API (http://127.0.0.1:48740/orch/*). Also delivers the lead skill:
tool `how_to`, prompt `team-orch`, resource `team-orch://skill`.

Register (user scope):
  claude mcp add --transport stdio --scope user team-orch -- "<TEAM_ORCH_DIR>\\.venv\\Scripts\\python.exe" "<TEAM_ORCH_DIR>\\mcp\\mcp_server.py"
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PROTOCOL = "2025-11-25"
SERVER_NAME = "team-orch"
SERVER_VERSION = "0.4.0"
BASE_URL = os.environ.get("TEAM_ORCH_URL", "http://127.0.0.1:48740").rstrip("/")
SKILL_PATH = Path(__file__).resolve().parent.parent / "skill" / "team-orch" / "SKILL.md"
MAX_WAIT = 25
BASE_DIR = Path(__file__).resolve().parent.parent
_PY = BASE_DIR / ".venv" / ("Scripts" if sys.platform == "win32" else "bin") / ("python.exe" if sys.platform == "win32" else "python")
WAIT_CMD = f'"{str(_PY).replace(chr(92), "/")}" "{str(BASE_DIR / "tools" / "orch_wait.py").replace(chr(92), "/")}" --max 3000'

INSTRUCTIONS = (
    "Оркестратор team-feature (orchd) сам гоняет кодер→gate→ревью→приёмку Cursor для прогонов с driver=orch и зовёт тебя только "
    "по эскалациям (E1–E10), включая обязательную вторую приёмку (E6 LEAD_ACCEPT) и дизайнера UI (E10 DESIGN_NEEDED). Перед первой работой вызови how_to; схему работы "
    "задачи выбираешь ты (list_schemes, scheme= в start_run/submit_plan, set_scheme). "
    "Новый прогон: start_run → прочитай цель/ADR → при необходимости scout(run, areas) и дождись E9 SCOUT_DONE → PLAN.md → submit_plan. "
    "Цикл: прочитай brief → resolve(esc_id, decision, note); если откладываешь — ack(ids). "
    "ГЛАВНОЕ ПРАВИЛО: роли работают отдельными процессами и тебя НЕ будят. После submit_plan/scout/resolve/submit_design и ПЕРЕД концом каждого хода, "
    "пока есть активные прогоны, держи запущенным фоновое ожидание (Bash, run_in_background: true): " + WAIT_CMD + " — "
    "оно завершится само при новой/неподтверждённой эскалации и Claude Code тебя разбудит. wait_for_escalation (≤25 c) — только "
    "когда ты и так активно работаешь. Каждый ответ инструментов содержит _orch: неподтверждённые эскалации и статус ожидания. "
    "Не читай out.txt/логи целиком — brief уже содержит выжимку и пути. Обычные сессии Claude Code (без start_run) оркестратор не трогает."
)


def skill_text() -> str:
    try:
        return SKILL_PATH.read_text(encoding="utf-8")
    except OSError:
        return "SKILL.md не найден: " + str(SKILL_PATH)


S = {"type": "string"}
I = {"type": "integer"}
UB = {"type": "string", "enum": ["on", "off", "scheme"], "description": "ub-mode team-feature (тест до кода, UB-BLOCKER у ревьюера, "
      "строка [ub] у приёмщика) на весь прогон. По умолчанию выкл: передавай on, только если пользователь просил («с UB», «TDD»); "
      "без параметра действует правило репозитория, затем схема. scheme = убрать своё решение. Задача: `UB: on|off`, `UB-roles:` в PLAN"}
TOOLS = [
    {"name": "how_to", "description": "Скилл lead для team-orch: как вести фичу через оркестратор (читать один раз за сессию).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "status", "description": "Компактный статус оркестратора: прогоны, задачи и их этапы, открытые эскалации, cursor для wait.",
     "inputSchema": {"type": "object", "properties": {"run": {**S, "description": "slug или путь RUN_DIR (опционально)"}}}},
    {"name": "start_run", "description": "Создать новый прогон (init_run.py) под управлением orchd. Разведка сама НЕ запускается: "
     "E1 содержит только подсказку областей. Дальше: прочитать цель/ADR → (опционально) scout → PLAN.md → submit_plan.",
     "inputSchema": {"type": "object", "required": ["repo", "name"], "properties": {
         "repo": {**S, "description": "корень git-репозитория"}, "name": {**S, "description": "slug фичи"},
         "title": S, "goal": S, "worktree": {"type": "boolean", "description": "отдельный git worktree (как init_run --worktree)"},
         "base": {**S, "description": "базовая ветка для worktree"},
         "scheme": {**S, "description": "схема работы (list_schemes); пусто = по умолчанию; можно решить позже в submit_plan"},
         "paths": {"type": "array", "items": S, "description": "подсказка: папки/файлы, которые затронет фича (для подсказки разведки и рекомендации схемы)"},
         "ub": UB}}},
    {"name": "scout", "description": "Разведка роем по твоему выбору (после чтения цели/ADR, до PLAN): по одному read-only разведчику на область, "
     "параллельно. Каждый пишет reports/scout-<область>.md (точки входа, файлы, контракты, тесты, риски, ответы на вопросы). "
     "Когда все готовы — эскалация E9 SCOUT_DONE с компактной выжимкой и ссылками (жди wait_for_escalation). "
     "cli/model по умолчанию — из этапа «Разведка» схемы прогона; список CLI и моделей — страница «Движки».",
     "inputSchema": {"type": "object", "required": ["run", "areas"], "properties": {
         "run": S,
         "areas": {"type": "array", "minItems": 1, "maxItems": 8, "items": {"type": "object", "required": ["name"], "properties": {
             "name": {**S, "description": "короткое имя области (станет именем отчёта)"},
             "paths": {"type": "array", "items": S, "description": "папки/файлы относительно корня репо"},
             "questions": {"type": "array", "items": S, "description": "конкретные вопросы, на которые разведчик должен ответить"}}}},
         "cli": {**S, "description": "cursor | claude | ollama | aider | opencode | codex | gemini (по умолчанию из схемы)"},
         "model": {**S, "description": "модель этого CLI (по умолчанию из схемы / «Движки»)"}}}},
    {"name": "adopt_run", "description": "Отдать уже существующий RUN_DIR оркестратору (пишет driver=orch в run.json). Только по явной просьбе пользователя.",
     "inputSchema": {"type": "object", "required": ["run_dir"], "properties": {"run_dir": S}}},
    {"name": "submit_plan", "description": "PLAN.md готов: plan_lint + teams_overlap, затем orchd начинает запускать роли. "
     "scheme — схема прогона; ответ содержит рекомендацию схемы по каждой задаче и ui_hints («похоже на UI — нужен дизайнер?»).",
     "inputSchema": {"type": "object", "required": ["run"], "properties": {"run": S, "scheme": S, "ub": UB,
                     "isolation": {"type": "string", "enum": ["worktree", "barrier", "settings"],
                                   "description": "параллельные задачи: worktree = у каждой свой git worktree, gate собирает только её код, "
                                                  "после твоего accept diff переносится в дерево прогона; barrier = общее дерево, gate ждёт, "
                                                  "пока другие кодеры допишут. Пусто = из настроек (по умолчанию worktree)"}}}},
    {"name": "submit_design", "description": "Сдать дизайн по эскалации E10: кодер этой UI-задачи ждёт, пока не будет отчёта. "
     "Делай дизайн в этой сессии (спека/макет/решения), затем вызови с path и/или summary. Пишет reports/design-N.md и закрывает E10. "
     "Для CLI-дизайна с ревью lead — тот же инструмент (или resolve(accept), чтобы принять как есть).",
     "inputSchema": {"type": "object", "required": ["run", "task"],
                     "properties": {"run": S, "task": I,
                                    "path": {**S, "description": "путь к спеке/макету (относительный к репо или абсолютный)"},
                                    "summary": {**S, "description": "кратко решения дизайна, если нет отдельного файла"}}}},
    {"name": "list_schemes", "description": "Схемы работы (конвейеры задач): описание, состав и история (задач, ср. $/задачу, эскалаций, повторов).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_scheme", "description": "Полная схема по имени (JSON).", "inputSchema": {"type": "object", "required": ["name"], "properties": {"name": S}}},
    {"name": "set_scheme", "description": "Сменить схему прогона (без task) или одной задачи (task). Действует со следующего этапа.",
     "inputSchema": {"type": "object", "required": ["run", "scheme"], "properties": {"run": S, "scheme": S, "task": I}}},
    {"name": "get_escalations", "description": "Открытые эскалации с brief (≤1.5K токенов каждая).",
     "inputSchema": {"type": "object", "properties": {"run": S, "brief": {"type": "boolean", "default": True}}}},
    {"name": "wait_for_escalation", "description": "Короткое блокирующее ожидание (≤25 c), пока ты и так активен. Чтобы тебя разбудили после "
     "конца хода, используй фоновый orch_wait (см. instructions / _orch.wait_cmd). Возвращает новые и неподтверждённые эскалации с brief, "
     "ленту событий без потерь (has_more=true → вызови ещё раз сразу) и cursor последнего выданного события. Без cursor продолжает с "
     "последнего прочитанного lead.",
     "inputSchema": {"type": "object", "properties": {"cursor": S, "timeout_seconds": {"type": "number", "default": 25, "maximum": MAX_WAIT},
                                                       "limit": {"type": "integer", "default": 50, "maximum": 200}}}},
    {"name": "ack", "description": "Подтвердить, что эскалации увидел («займусь позже»): orch_wait перестанет на них просыпаться, "
     "Telegram-напоминания прекратятся. Эскалация остаётся открытой до resolve (resolve подтверждает сам). ids: список esc_id или [\"all\"].",
     "inputSchema": {"type": "object", "required": ["ids"], "properties": {"ids": {"type": "array", "items": S}, "note": S}}},
    {"name": "resolve", "description": "Решение по эскалации. decision: accept | retry_with_brief | edit_task | split | block | answer. "
     "note: для accept в E6 — что НЕ проверено (Not verified); для retry_with_brief/answer — точное указание кодеру.",
     "inputSchema": {"type": "object", "required": ["esc_id", "decision"], "properties": {
         "esc_id": S, "decision": {"type": "string", "enum": ["accept", "retry_with_brief", "edit_task", "split", "block", "answer"]},
         "note": S}}},
    {"name": "pause", "description": "Пауза прогона или задачи (идущие роли доработают, новых запусков нет).",
     "inputSchema": {"type": "object", "required": ["run"], "properties": {"run": S, "task": I}}},
    {"name": "resume", "description": "Снять паузу прогона или задачи.",
     "inputSchema": {"type": "object", "required": ["run"], "properties": {"run": S, "task": I}}},
    {"name": "close_run", "description": "Закрыть/отменить прогон: новых запусков нет, открытые эскалации закрываются, run.json CLOSED, "
     "каталог уезжает в _closed. Пока роли в работе — отказ (force=true, чтобы закрыть всё равно).",
     "inputSchema": {"type": "object", "required": ["run"], "properties": {"run": S, "note": S, "force": {"type": "boolean"}}}},
]
PROMPTS = [{"name": "team-orch", "description": "Инструкция lead: вести фичу через оркестратор team-orch", "arguments": []}]
RESOURCES = [{"uri": "team-orch://skill", "name": "team-orch skill", "mimeType": "text/markdown",
              "description": "SKILL.md lead для работы через оркестратор"}]


class OrchDown(Exception):
    pass


def http(method: str, path: str, params: dict | None = None, body: dict | None = None, timeout: float = 30):
    url = BASE_URL + path
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    data = json.dumps(body or {}).encode() if method == "POST" else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", "X-Orch-Client": "mcp"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8")
    except urllib.error.HTTPError as ex:
        return {"ok": False, "error": f"HTTP {ex.code}", "detail": ex.read().decode("utf-8", "replace")[:500]}
    except (urllib.error.URLError, OSError) as ex:
        raise OrchDown(str(ex)) from ex
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def compact_status(d: dict) -> dict:
    runs = []
    for r in d.get("runs", []):
        tasks = []
        for t in r["tasks"]:
            tok = f"{int(t.get('tokens') or 0):,}".replace(",", " ")
            esc = f"; esc {t['esc']}" if t.get("esc") else ""
            tasks.append(f"#{t['n']} {t['stage']} (PLAN {t['plan']}; coder×{t['coder_runs']}; auto {t['auto_retries']}; {tok} tok{esc}) {t['title'][:50]}")
        runs.append({"run": r["run"], "status": r["status"], "open_esc": r["open_escalations"], "error": r.get("error"), "tasks": tasks})
    return {"cursor": d.get("cursor"), "engines_running": d.get("engines_running"), "max_parallel": d.get("max_parallel"), "runs": runs}


def handle_call(name: str, a: dict):
    a = a or {}
    if name == "how_to":
        return skill_text()
    if name == "status":
        return compact_status(http("GET", "/orch/status", {"run": a.get("run")}))
    if name == "start_run":
        return http("POST", "/orch/start_run", body=a, timeout=320)
    if name == "scout":
        return http("POST", "/orch/scout", body={"run": a.get("run"), "areas": a.get("areas"), "cli": a.get("cli"), "model": a.get("model")},
                    timeout=120)
    if name == "adopt_run":
        return http("POST", "/orch/adopt", body=a)
    if name == "submit_plan":
        return http("POST", "/orch/submit_plan", body={"run": a.get("run"), "scheme": a.get("scheme"), "ub": a.get("ub"),
                                                       "isolation": a.get("isolation")}, timeout=300)
    if name == "submit_design":
        return http("POST", "/orch/submit_design",
                    body={"run": a.get("run"), "task": a.get("task"), "path": a.get("path"), "summary": a.get("summary")})
    if name == "list_schemes":
        d = http("GET", "/orch/schemes")
        out = []
        for x in d.get("schemes", []):
            t = x.get("stats") or {}
            hist = (f"история: {t.get('tasks', 0)} задач, ср. ${t.get('avg_cost_per_task')}/задачу, эскалаций {t.get('escalation_rate')}/задачу, "
                    f"повторов {t.get('retries', 0)}, доп. ревьюер поймал {t.get('extra_catches', 0)}") if t else "история: нет данных"
            out.append({"name": x["name"], "description": x.get("description"), "pipeline": x.get("summary"), "history": hist})
        return {"default": d.get("default"), "schemes": out}
    if name == "get_scheme":
        return http("GET", "/orch/schemes/" + urllib.parse.quote(a.get("name", "")))
    if name == "set_scheme":
        return http("POST", "/orch/set_scheme", body={"run": a.get("run"), "scheme": a.get("scheme"), "task": a.get("task")})
    if name == "get_escalations":
        return http("GET", "/orch/escalations", {"run": a.get("run"), "brief": str(a.get("brief", True)).lower(), "deliver": "true"})
    if name == "ack":
        ids = a.get("ids") or []
        if isinstance(ids, str):
            ids = [ids]
        return http("POST", "/orch/ack", body={"ids": ids, "note": a.get("note", "")})
    if name == "wait_for_escalation":
        t = max(0.0, min(float(MAX_WAIT), float(a.get("timeout_seconds", MAX_WAIT))))
        lim = max(1, min(200, int(a.get("limit") or 50)))
        w = http("GET", "/orch/wait", {"cursor": a.get("cursor"), "timeout": t, "limit": lim}, timeout=t + 15)
        if not isinstance(w, dict) or w.get("ok") is False:
            return w
        new_ids = [e["esc_id"] for e in w.get("events", []) if e.get("kind") == "escalation" and e.get("esc_id")]
        open_ = w.get("open_escalations", [])
        unacked = w.get("unacked", [])
        open_ids = {e["id"] for e in open_}
        want = ({i for i in new_ids if i in open_ids} | {e["id"] for e in unacked if not e.get("delivered")}
                | ({e["id"] for e in unacked} if w.get("gap") else set()))
        briefs = []
        if want:
            allesc = http("GET", "/orch/escalations", {"brief": "true", "deliver": "true", "ids": ",".join(sorted(want))}).get("escalations", [])
            briefs = [{"id": e["id"], "code": e["code"], "run": e["run"], "task": e["task"], "options": e["options"], "brief": e["brief"]}
                      for e in allesc]
        return {"cursor": w.get("cursor"), "timed_out": w.get("timed_out"), "gap": w.get("gap"), "has_more": w.get("has_more", False),
                "new_escalations": briefs,
                "events": [f"{e['ts'][11:19]}Z {e['kind']} {e.get('run') or ''} #{e.get('task') or '-'} {e.get('text', '')}"
                           for e in w.get("events", [])],
                "open_escalations": [{"id": e["id"], "code": e["code"], "run": e["run"], "task": e["task"], "why": e["why"],
                                      "acked": bool(e.get("acked"))} for e in open_]}
    if name == "resolve":
        return http("POST", "/orch/resolve", body={"esc_id": a.get("esc_id"), "decision": a.get("decision"), "note": a.get("note", "")})
    if name in ("pause", "resume"):
        return http("POST", f"/orch/{name}", body={"run": a.get("run"), "task": a.get("task")})
    if name == "close_run":
        return http("POST", "/orch/close_run", body={"run": a.get("run"), "note": a.get("note", ""), "force": bool(a.get("force"))})
    raise KeyError(name)


def orch_summary() -> dict | None:
    """Compact lead-relevant state attached to EVERY tool response (key _orch): unacked escalations, active runs, whether
    a background orch_wait is alive and the command to start one. None when orchd is unreachable."""
    try:
        st = http("GET", "/orch/lead/state", timeout=5)
    except OrchDown:
        return None
    if not isinstance(st, dict) or st.get("ok") is False:
        return None
    un = st.get("unacked") or []
    act = st.get("active_runs") or []
    live = bool((st.get("bg_wait") or {}).get("live"))
    d: dict = {"unacked": [f"{e['id']} {e['code']} {e['run']}" + (f" #{e['task']}" if e.get("task") else "") + f" ({e.get('age_min', '?')} мин)"
                           + ("" if e.get("delivered") else " NEW") for e in un[:8]],
               "open": st.get("open", 0), "active_runs": [r["run"] for r in act], "bg_wait_live": live, "cursor": st.get("cursor")}
    if act and not live:
        d["todo"] = "активные прогоны без фонового ожидания: до конца хода запусти в фоне (Bash, run_in_background): " + WAIT_CMD
    if un:
        d["todo_esc"] = "есть неподтверждённые эскалации: get_escalations → resolve, или ack(ids)"
    return d


def with_summary(data):
    s = orch_summary()
    if s is None:
        return data
    if isinstance(data, dict):
        return {**data, "_orch": s}
    if isinstance(data, list):
        return {"result": data, "_orch": s}
    return f"{data}\n\n---\n_orch: {json.dumps(s, ensure_ascii=False, separators=(',', ':'))}"


def out(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def ok(mid, payload):
    out({"jsonrpc": "2.0", "id": mid, "result": payload})


def tool_result(mid, data, is_error=False):
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(text) > 40000:
        text = text[:40000] + "…[truncated]"
    ok(mid, {"content": [{"type": "text", "text": text}], "isError": is_error})


def serve() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
        sys.stderr.reconfigure(encoding="utf-8")
    print(f"{SERVER_NAME} {SERVER_VERSION} -> {BASE_URL}", file=sys.stderr, flush=True)
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        mid, method = msg.get("id"), msg.get("method")
        params = msg.get("params") or {}
        if mid is None and method and str(method).startswith("notifications/"):
            continue
        if method == "initialize":
            ver = params.get("protocolVersion") or PROTOCOL
            ok(mid, {"protocolVersion": ver if isinstance(ver, str) else PROTOCOL,
                     "capabilities": {"tools": {}, "prompts": {}, "resources": {}},
                     "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}, "instructions": INSTRUCTIONS})
        elif method == "ping":
            ok(mid, {})
        elif method == "tools/list":
            ok(mid, {"tools": TOOLS})
        elif method == "prompts/list":
            ok(mid, {"prompts": PROMPTS})
        elif method == "prompts/get":
            if params.get("name") != "team-orch":
                out({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown prompt"}})
            else:
                ok(mid, {"description": PROMPTS[0]["description"],
                         "messages": [{"role": "user", "content": {"type": "text", "text": skill_text()}}]})
        elif method == "resources/list":
            ok(mid, {"resources": RESOURCES})
        elif method == "resources/read":
            if params.get("uri") != "team-orch://skill":
                out({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown resource"}})
            else:
                ok(mid, {"contents": [{"uri": "team-orch://skill", "mimeType": "text/markdown", "text": skill_text()}]})
        elif method == "tools/call":
            name = params.get("name")
            try:
                data = handle_call(name, params.get("arguments") or {})
                bad = isinstance(data, dict) and data.get("ok") is False
                tool_result(mid, with_summary(data), bad)
            except KeyError:
                tool_result(mid, {"ok": False, "error": "unknown_tool", "name": name}, True)
            except OrchDown as ex:
                tool_result(mid, {"ok": False, "error": "orchd недоступен", "detail": str(ex),
                                  "fix": ("powershell -File <каталог team-orchestrator>\\start.ps1" if sys.platform == "win32" else "<каталог team-orchestrator>/start.sh")}, True)
            except Exception as ex:  # noqa: BLE001
                print(f"tool error: {ex!r}", file=sys.stderr, flush=True)
                tool_result(mid, {"ok": False, "error": "internal_error", "detail": repr(ex)}, True)
        elif method:
            out({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}})


if __name__ == "__main__":
    serve()
