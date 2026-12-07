"""Connect/disconnect the team-orch MCP server in local AI clients (additive JSON merge with backup) + install the lead skill.

Rules: never remove other servers; back up the config file (<name>.bak-<YYYYMMDD-HHMMSS>) before any change; idempotent;
refuse to edit files that are not plain JSON (comments) or fail to parse; dry_run returns a unified diff and writes nothing.
"""
from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

NAME = "team-orch"
BASE = Path(__file__).resolve().parent.parent
IS_WIN = sys.platform == "win32"
PY = str(BASE / ".venv" / ("Scripts" if IS_WIN else "bin") / ("python.exe" if IS_WIN else "python"))
SCRIPT = str(BASE / "mcp" / "mcp_server.py")
SKILL_SRC = BASE / "skill" / "team-orch" / "SKILL.md"
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _env(env: dict | None) -> dict:
    e = dict(os.environ)
    e.update(env or {})
    e.setdefault("USERPROFILE", str(Path.home()))
    if IS_WIN:
        e.setdefault("APPDATA", str(Path(e["USERPROFILE"]) / "AppData" / "Roaming"))
        e.setdefault("LOCALAPPDATA", str(Path(e["USERPROFILE"]) / "AppData" / "Local"))
    else:  # Linux/macOS: XDG config dir plays the role of %APPDATA%
        e.setdefault("APPDATA", e.get("XDG_CONFIG_HOME") or str(Path(e["USERPROFILE"]) / ".config"))
        e.setdefault("LOCALAPPDATA", e.get("XDG_DATA_HOME") or str(Path(e["USERPROFILE"]) / ".local" / "share"))
    return e


def clients(env: dict | None = None) -> list[dict]:
    e = _env(env)
    H, A, L = Path(e["USERPROFILE"]), Path(e["APPDATA"]), Path(e["LOCALAPPDATA"])
    std = {"command": PY, "args": [SCRIPT]}
    store_claude = sorted(L.glob("Packages/Claude_*/LocalCache/Roaming/Claude"))
    desk_cfg = A / "Claude" / "claude_desktop_config.json"
    if not desk_cfg.parent.is_dir() and store_claude:
        desk_cfg = store_claude[0] / "claude_desktop_config.json"
    out = [
        {"id": "claude_code", "title": "Claude Code (user scope)", "path": H / ".claude.json", "key": "mcpServers",
         "entry": {"type": "stdio", **std, "env": {}}, "detect": [H / ".claude.json", H / ".claude"],
         "cli": "claude", "restart": "перезапусти сессию Claude Code (/mcp покажет team-orch)",
         "command": f'claude mcp add --transport stdio --scope user {NAME} -- "{PY}" "{SCRIPT}"'},
        {"id": "claude_desktop", "title": "Claude Desktop", "path": desk_cfg, "key": "mcpServers", "entry": dict(std),
         "detect": [desk_cfg.parent, L / "AnthropicClaude"] + store_claude, "restart": "полностью закрой и открой Claude Desktop (из трея)",
         "command": f"добавить в {desk_cfg} → mcpServers"},
        {"id": "cursor", "title": "Cursor (global)", "path": H / ".cursor" / "mcp.json", "key": "mcpServers", "entry": dict(std),
         "detect": [H / ".cursor", L / "Programs" / "cursor"], "restart": "Cursor подхватит сам (Settings → MCP), иначе Reload Window",
         "command": f"добавить в {H / '.cursor' / 'mcp.json'} → mcpServers"},
        {"id": "windsurf", "title": "Windsurf / Codeium", "path": H / ".codeium" / "windsurf" / "mcp_config.json", "key": "mcpServers",
         "entry": dict(std), "detect": [H / ".codeium" / "windsurf", L / "Programs" / "Windsurf"], "restart": "Refresh в панели MCP Windsurf",
         "command": f"добавить в {H / '.codeium' / 'windsurf' / 'mcp_config.json'} → mcpServers"},
        {"id": "vscode", "title": "VS Code (user mcp.json)", "path": A / "Code" / "User" / "mcp.json", "key": "servers",
         "entry": {"type": "stdio", **std}, "detect": [A / "Code" / "User", L / "Programs" / "Microsoft VS Code"],
         "restart": "VS Code: MCP: List Servers → Start",
         "command": "code --add-mcp " + json.dumps(json.dumps({"name": NAME, "type": "stdio", **std}, ensure_ascii=False), ensure_ascii=False)},
    ]
    return out


def _get(cid: str, env: dict | None) -> dict:
    for c in clients(env):
        if c["id"] == cid:
            return c
    raise KeyError(cid)


def _load(p: Path) -> tuple[dict, str, bool]:
    """-> (data, original_text, had_bom). Missing file -> empty object."""
    if not p.is_file():
        return {}, "", False
    raw = p.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    if not text.strip():
        return {}, text, bom
    data = json.loads(text)  # JSONC (comments) or broken JSON -> ValueError -> we refuse
    if not isinstance(data, dict):
        raise ValueError("config root is not an object")
    return data, text, bom


def status(env: dict | None = None) -> list[dict]:
    out = []
    for c in clients(env):
        p = c["path"]
        d = {"id": c["id"], "title": c["title"], "config": str(p), "config_exists": p.is_file(),
             "installed": any(Path(x).exists() for x in c["detect"]), "command": c["command"], "restart": c["restart"]}
        try:
            data, _, _ = _load(p)
            cur = (data.get(c["key"]) or {}).get(NAME)
            d["connected"] = cur is not None
            d["up_to_date"] = cur == c["entry"] if cur is not None else None
            d["other_servers"] = sorted(k for k in (data.get(c["key"]) or {}) if k != NAME)
        except (ValueError, OSError) as ex:
            d["connected"], d["error"] = None, f"не читается как JSON: {ex}"
        out.append(d)
    return out


def _diff(p: Path, old: str, new: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"{p} (было)", f"{p} (станет)", n=2))


def _write(p: Path, old_text: str, new_data: dict, bom: bool, dry_run: bool) -> dict:
    nl = "\r\n" if "\r\n" in old_text else "\n"
    indent = 4 if old_text.lstrip("{\r\n").startswith("    ") else 2
    new_text = json.dumps(new_data, ensure_ascii=False, indent=indent).replace("\n", nl)
    if not old_text or old_text.endswith(("\n", "\r")):
        new_text += nl
    diff = _diff(p, old_text, new_text)
    res = {"ok": True, "path": str(p), "dry_run": dry_run, "diff": diff, "backup": None}
    if dry_run:
        return res
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_file():
        bak = p.with_name(p.name + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(p, bak)
        res["backup"] = str(bak)
        # re-check the file did not change between read and write (client may rewrite it)
        if p.read_bytes().decode("utf-8-sig") != old_text:
            return {"ok": False, "error": "файл изменился во время записи, повтори", "path": str(p)}
    tmp = p.with_name(p.name + ".team-orch-tmp")
    tmp.write_bytes((b"\xef\xbb\xbf" if bom else b"") + new_text.encode("utf-8"))
    os.replace(tmp, p)
    return res


def connect(cid: str, dry_run: bool = True, env: dict | None = None, use_cli: bool = True) -> dict:
    c = _get(cid, env)
    p = c["path"]
    try:
        data, text, bom = _load(p)
    except ValueError as ex:
        return {"ok": False, "error": f"{p} не обычный JSON ({ex}); добавь вручную", "snippet": snippet(cid, env)}
    servers = data.get(c["key"])
    if servers is not None and not isinstance(servers, dict):
        return {"ok": False, "error": f"{c['key']} не объект"}
    if (servers or {}).get(NAME) == c["entry"]:
        return {"ok": True, "unchanged": True, "path": str(p), "dry_run": dry_run, "diff": ""}
    new = json.loads(json.dumps(data))
    new.setdefault(c["key"], {})[NAME] = c["entry"]
    cli = shutil.which(c.get("cli") or "") if use_cli and c.get("cli") else None
    if cli and not dry_run:  # sanctioned path for Claude Code
        if p.is_file():
            shutil.copy2(p, p.with_name(p.name + ".bak-" + time.strftime("%Y%m%d-%H%M%S")))
        subprocess.run([cli, "mcp", "remove", "--scope", "user", NAME], capture_output=True, timeout=60, creationflags=NO_WINDOW)
        r = subprocess.run([cli, "mcp", "add", "--transport", "stdio", "--scope", "user", NAME, "--", PY, SCRIPT],
                           capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
        return {"ok": r.returncode == 0, "via": "claude CLI", "output": (r.stdout + r.stderr)[-1000:], "restart": c["restart"]}
    res = _write(p, text, new, bom, dry_run)
    res["restart"] = c["restart"]
    res["via"] = "json merge"
    return res


def disconnect(cid: str, dry_run: bool = True, env: dict | None = None) -> dict:
    c = _get(cid, env)
    p = c["path"]
    try:
        data, text, bom = _load(p)
    except ValueError as ex:
        return {"ok": False, "error": f"{p} не обычный JSON ({ex})"}
    if NAME not in (data.get(c["key"]) or {}):
        return {"ok": True, "unchanged": True, "path": str(p), "dry_run": dry_run, "diff": ""}
    new = json.loads(json.dumps(data))
    del new[c["key"]][NAME]
    return _write(p, text, new, bom, dry_run)


def snippet(cid: str | None = None, env: dict | None = None) -> str:
    if cid and cid != "generic":
        c = _get(cid, env)
        return json.dumps({c["key"]: {NAME: c["entry"]}}, ensure_ascii=False, indent=2)
    return json.dumps({"mcpServers": {NAME: {"command": PY, "args": [SCRIPT]}}}, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- skill install
def skill_targets(env: dict | None = None) -> list[dict]:
    H = Path(_env(env)["USERPROFILE"])
    out = []
    for tid, title, root in (("claude", "Claude Code (~/.claude/skills)", H / ".claude"), ("cursor", "Cursor (~/.cursor/skills)", H / ".cursor")):
        dst = root / "skills" / NAME / "SKILL.md"
        cur = dst.read_bytes() if dst.is_file() else None
        out.append({"id": tid, "title": title, "path": str(dst), "client_present": root.is_dir(), "installed": cur is not None,
                    "up_to_date": (cur == SKILL_SRC.read_bytes()) if cur is not None and SKILL_SRC.is_file() else None})
    return out


def skill_install(tid: str, dry_run: bool = True, env: dict | None = None) -> dict:
    t = next(x for x in skill_targets(env) if x["id"] == tid)
    dst = Path(t["path"])
    if t["up_to_date"]:
        return {"ok": True, "unchanged": True, "path": str(dst)}
    res = {"ok": True, "path": str(dst), "dry_run": dry_run, "backup": None,
           "diff": _diff(dst, dst.read_text(encoding="utf-8") if dst.is_file() else "", SKILL_SRC.read_text(encoding="utf-8"))[:4000]}
    if dry_run:
        return res
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file():
        bak = dst.with_name("SKILL.md.bak-" + time.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(dst, bak)
        res["backup"] = str(bak)
    shutil.copy2(SKILL_SRC, dst)
    return res


def skill_uninstall(tid: str, dry_run: bool = True, env: dict | None = None) -> dict:
    t = next(x for x in skill_targets(env) if x["id"] == tid)
    dst = Path(t["path"])
    if not dst.is_file():
        return {"ok": True, "unchanged": True, "path": str(dst)}
    if dry_run:
        return {"ok": True, "dry_run": True, "path": str(dst), "diff": f"удалю {dst} (копия .bak останется в {dst.parent.parent})"}
    bak = dst.parent.parent / f"{NAME}.SKILL.md.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(dst, bak)
    dst.unlink()
    try:
        dst.parent.rmdir()
    except OSError:
        pass
    return {"ok": True, "path": str(dst), "backup": str(bak)}


# ---------------------------------------------------------------- Claude Code hooks (Stop / UserPromptSubmit / SessionStart)
HOOKS_DIR = BASE / "tools" / "hooks"
HOOK_MARKERS = ("orch_stop_hook.py", "orch_context_hook.py")


def _fwd(p: str | Path) -> str:
    return str(p).replace("\\", "/")


def hook_entries() -> dict[str, list[dict]]:
    """Our hook groups for ~/.claude/settings.json (forward slashes: work in both cmd and Git Bash on Windows)."""
    py = _fwd(PY)
    stop = f'"{py}" "{_fwd(HOOKS_DIR / "orch_stop_hook.py")}"'
    ctx = f'"{py}" "{_fwd(HOOKS_DIR / "orch_context_hook.py")}"'
    return {
        "Stop": [{"hooks": [{"type": "command", "command": stop, "timeout": 10}]}],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": ctx + " --event prompt", "timeout": 5}]}],
        "SessionStart": [{"matcher": m, "hooks": [{"type": "command", "command": ctx + " --event session", "timeout": 5}]}
                         for m in ("compact", "resume")],
    }


def _is_ours(group: dict) -> bool:
    return any(any(m in str(h.get("command", "")) for m in HOOK_MARKERS) for h in (group.get("hooks") or []) if isinstance(h, dict))


def settings_path(env: dict | None = None) -> Path:
    return Path(_env(env)["USERPROFILE"]) / ".claude" / "settings.json"


def hooks_status(env: dict | None = None) -> dict:
    p = settings_path(env)
    want = hook_entries()
    d: dict = {"path": str(p), "exists": p.is_file(), "events": {}, "scripts_present": all((HOOKS_DIR / m).is_file() for m in HOOK_MARKERS)}
    try:
        data, _, _ = _load(p)
    except (ValueError, OSError) as ex:
        return d | {"error": f"не читается как JSON: {ex}", "installed": None, "up_to_date": None}
    hooks = data.get("hooks") or {}
    for ev, groups in want.items():
        ours = [g for g in (hooks.get(ev) or []) if isinstance(g, dict) and _is_ours(g)]
        others = [g for g in (hooks.get(ev) or []) if isinstance(g, dict) and not _is_ours(g)]
        d["events"][ev] = {"installed": bool(ours), "up_to_date": ours == groups, "other_hooks": len(others)}
    d["installed"] = all(v["installed"] for v in d["events"].values())
    d["partial"] = any(v["installed"] for v in d["events"].values()) and not d["installed"]
    d["up_to_date"] = all(v["up_to_date"] for v in d["events"].values())
    return d


def _hooks_change(install: bool, dry_run: bool, env: dict | None) -> dict:
    p = settings_path(env)
    try:
        data, text, bom = _load(p)
    except ValueError as ex:
        return {"ok": False, "error": f"{p} не обычный JSON ({ex}); правь вручную"}
    hooks = data.get("hooks")
    if hooks is not None and not isinstance(hooks, dict):
        return {"ok": False, "error": "hooks в settings.json не объект"}
    new = json.loads(json.dumps(data))
    nh = new.setdefault("hooks", {})
    for ev, groups in hook_entries().items():
        kept = [g for g in (nh.get(ev) or []) if not (isinstance(g, dict) and _is_ours(g))]
        if install:
            kept += groups
        if kept:
            nh[ev] = kept
        else:
            nh.pop(ev, None)
    if not nh:
        new.pop("hooks", None)
    if new == data:
        return {"ok": True, "unchanged": True, "path": str(p), "dry_run": dry_run, "diff": ""}
    res = _write(p, text, new, bom, dry_run)
    res["restart"] = "хуки подхватываются новыми сессиями Claude Code; в открытой — /hooks или перезапуск сессии"
    return res


def hooks_install(dry_run: bool = True, env: dict | None = None) -> dict:
    return _hooks_change(True, dry_run, env)


def hooks_uninstall(dry_run: bool = True, env: dict | None = None) -> dict:
    return _hooks_change(False, dry_run, env)
