"""orchd copy of team-feature scripts/proc_tree.py (keep in sync). Leftover-process cleanup for engine roles and gates (stdlib; psutil is used when installed).

Why: cursor-agent waits for the background shell tasks it started (`dotnet run` FakeAgents, a Vite dev server...).
A coder that wrote its DONE mail but left such a process running never exits, its runs/<tag>/.done never appears and
the pipeline stalls without an escalation (export-parity-s3, 2026-12-06: 8 hours).

API (all best effort, never raises):
  snapshot()                       -> [{pid, ppid, name, exe, cmd, cwd, ct}]
  descendants(pid, procs)          -> pids below pid (creation time checked, so a reused ppid does not adopt strangers)
  under(path, procs, exclude)      -> processes whose executable, command line or cwd is inside path
  kill_tree(pid) / kill(pids)      -> taskkill /T /F on Windows, SIGKILL elsewhere
  sweep(path, exclude=())          -> kill everything running from path (a per-task worktree); returns [(pid, name)]
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
# never touched, even when their command line mentions the path (IDEs, shells of the desktop, system)
PROTECT_NAMES = frozenset({
    "explorer.exe", "cursor.exe", "code.exe", "devenv.exe", "rider64.exe", "windowsterminal.exe", "wt.exe",
    "openconsole.exe", "conhost.exe", "system", "idle", "registry", "csrss.exe", "services.exe", "lsass.exe",
    "svchost.exe", "wininit.exe", "winlogon.exe", "smss.exe", "dwm.exe", "git.exe", "tgitcache.exe",
})
# shared build servers: a node started by one build may serve the next one in another tree
SHARED_MARKERS = ("nodemode:", "vbcscompiler", "nodereuse:true", "msbuild.dll /nodemode", "build-server")


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p)) if p else ""


def _ct_cim(v) -> float:
    if isinstance(v, str):
        m = re.search(r"Date\((\d+)", v)
        if m:
            return int(m.group(1)) / 1000.0
    if isinstance(v, dict) and "value" in v:
        return _ct_cim(v["value"])
    return 0.0


def snapshot() -> list[dict]:
    try:
        import psutil  # type: ignore
    except ImportError:
        psutil = None
    if psutil is not None:
        out = []
        for p in psutil.process_iter(["pid", "ppid", "name", "exe", "cmdline", "cwd", "create_time"], ad_value=None):
            i = p.info
            out.append({"pid": i["pid"], "ppid": i.get("ppid") or 0, "name": (i.get("name") or "").lower(),
                        "exe": i.get("exe") or "", "cmd": " ".join(i.get("cmdline") or []), "cwd": i.get("cwd") or "",
                        "ct": float(i.get("create_time") or 0.0)})
        return out
    if sys.platform != "win32":
        try:
            r = subprocess.run(["ps", "-eo", "pid=,ppid=,args="], capture_output=True, text=True, timeout=30)
        except Exception:  # noqa: BLE001
            return []
        out = []
        for line in r.stdout.splitlines():
            parts = line.split(None, 2)
            if len(parts) >= 2 and parts[0].isdigit():
                cmd = parts[2] if len(parts) > 2 else ""
                out.append({"pid": int(parts[0]), "ppid": int(parts[1]), "name": os.path.basename(cmd.split(" ")[0]).lower(),
                            "exe": cmd.split(" ")[0], "cmd": cmd, "cwd": "", "ct": 0.0})
        return out
    ps = ("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine,"
          "CreationDate | ConvertTo-Json -Compress -Depth 2")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                           timeout=90, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        data = json.loads((r.stdout or b"").decode("utf-8", "replace") or "[]")
    except Exception:  # noqa: BLE001
        return []
    if isinstance(data, dict):
        data = [data]
    return [{"pid": int(d.get("ProcessId") or 0), "ppid": int(d.get("ParentProcessId") or 0),
             "name": str(d.get("Name") or "").lower(), "exe": d.get("ExecutablePath") or "",
             "cmd": d.get("CommandLine") or "", "cwd": "", "ct": _ct_cim(d.get("CreationDate"))} for d in data]


def descendants(pid: int, procs: list[dict]) -> list[int]:
    by_parent: dict[int, list[dict]] = {}
    ct = {p["pid"]: p["ct"] for p in procs}
    for p in procs:
        by_parent.setdefault(p["ppid"], []).append(p)
    out, seen, stack = [], {pid}, [pid]
    while stack:
        cur = stack.pop()
        for c in by_parent.get(cur, []):
            if c["pid"] in seen:
                continue
            if ct.get(cur) and c["ct"] and c["ct"] + 1 < ct[cur]:
                continue  # older than its "parent": the parent pid was reused
            seen.add(c["pid"])
            out.append(c["pid"])
            stack.append(c["pid"])
    return out


def ancestors(pid: int, procs: list[dict]) -> list[int]:
    par = {p["pid"]: p["ppid"] for p in procs}
    out, cur = [], pid
    while cur in par and par[cur] and par[cur] not in out and len(out) < 64:
        cur = par[cur]
        out.append(cur)
    return out


def _inside(text: str, path: str) -> bool:
    if not text:
        return False
    t = text.replace("/", "\\").lower()
    p = path.replace("/", "\\").lower().rstrip("\\")
    return (p + "\\") in t or t.endswith(p) or (p + '"') in t or (p + " ") in t


def under(path: str, procs: list[dict], exclude: set[int] | None = None) -> list[dict]:
    """Processes running from inside `path` (executable, command line or working directory)."""
    exclude = set(exclude or ())
    me = os.getpid()
    exclude |= {me, *ancestors(me, procs)}
    hits = []
    for p in procs:
        if p["pid"] in exclude or p["pid"] <= 4 or p["name"] in PROTECT_NAMES:
            continue
        cmd = (p["cmd"] or "").lower()
        if any(m in cmd for m in SHARED_MARKERS):
            continue
        if _inside(p["exe"], path) or _inside(p["cmd"], path) or _inside(p["cwd"], path):
            hits.append(p)
    return hits


def kill_tree(pid: int) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=60,
                           creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        else:
            os.kill(pid, signal.SIGKILL)
    except Exception:  # noqa: BLE001
        pass


def kill(pids) -> None:
    for pid in pids:
        kill_tree(int(pid))


def sweep(path: str, exclude=(), keep_descendants: bool = True, older_than: float | None = None) -> list[tuple[int, str]]:
    """Kill every process that runs from `path` (only ever pass a per-task worktree, never a shared repo tree)."""
    if not path or not os.path.isdir(path):
        return []
    procs = snapshot()
    ex = set(exclude)
    if keep_descendants:
        for pid in list(ex):
            ex |= set(descendants(pid, procs))
    hits = under(path, procs, ex)
    if older_than is not None:  # never touch what started after the decision (the next role/gate in this tree)
        hits = [p for p in hits if not p["ct"] or p["ct"] < older_than]
    hit_ids = {p["pid"] for p in hits}
    roots = [p for p in hits if p["ppid"] not in hit_ids]  # kill each tree once, from its top
    kill(p["pid"] for p in roots)
    return [(p["pid"], p["name"]) for p in hits]
