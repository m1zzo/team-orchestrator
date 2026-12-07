"""Repo-level ub-mode rule (read-only; orchd never writes into repos).

Sources, first hit wins:
  1. `<repo>/.team-orch.json`  {"ub": "on"|"off", "ub_roles": {"coder": "on", "reviewer": "off", "accepter": "on"}}
  2. a line `ub-mode: on|off` in `<repo>/AGENTS.md` or `<repo>/CLAUDE.md`
`.cursor/skills/ub-mode/SKILL.md` only means the skill is available (reported, does not switch anything on).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROLES = ("coder", "reviewer", "accepter")
_ONOFF = {"on": True, "true": True, "yes": True, "off": False, "false": False, "no": False}
_LINE = re.compile(r"(?mi)^[ \t>*-]*`?ub-mode`?\s*[:=]\s*`?(on|off)\b")


def _flag(v) -> bool | None:
    if isinstance(v, bool):
        return v
    return _ONOFF.get(str(v).strip().lower()) if v is not None else None


def main_repo(tree: Path) -> Path:
    """Main checkout of a git worktree (its `.git` is a file `gitdir: <main>/.git/worktrees/<name>`), else the path itself."""
    try:
        g = tree / ".git"
        if g.is_file():
            m = re.match(r"gitdir:\s*(.+)", g.read_text(encoding="utf-8", errors="replace").strip())
            if m:
                p = Path(m.group(1).strip())
                if p.parent.name == "worktrees" and p.parent.parent.name == ".git":
                    return p.parent.parent.parent
    except OSError:
        pass
    return tree


def read(repo: Path) -> dict:
    """{"ub": True/False/None, "roles": {role: bool}, "src": str|None, "skill": bool, "error": str|None}"""
    out: dict = {"ub": None, "roles": {}, "src": None, "skill": False, "error": None}
    try:
        out["skill"] = (repo / ".cursor" / "skills" / "ub-mode" / "SKILL.md").is_file()
        f = repo / ".team-orch.json"
        if f.is_file():
            try:
                d = json.loads(f.read_text(encoding="utf-8-sig"))
            except ValueError as ex:
                out["error"] = f".team-orch.json: не JSON ({ex})"
                d = {}
            if isinstance(d, dict):
                out["ub"] = _flag(d.get("ub"))
                rv = d.get("ub_roles")
                roles: dict = rv if isinstance(rv, dict) else {}
                out["roles"] = {k: v for k, v in ((str(k).lower(), _flag(v)) for k, v in roles.items()) if k in ROLES and v is not None}
                if out["ub"] is not None or out["roles"]:
                    out["src"] = ".team-orch.json"
                    return out
        for name in ("AGENTS.md", "CLAUDE.md"):
            p = repo / name
            if p.is_file():
                m = _LINE.search(p.read_text(encoding="utf-8", errors="replace")[:200_000])
                if m:
                    out["ub"], out["src"] = m.group(1).lower() == "on", name
                    return out
    except OSError as ex:
        out["error"] = str(ex)
    return out


def norm(p: str | Path) -> str:
    return str(p).replace("/", "\\").rstrip("\\").lower()
