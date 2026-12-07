"""Keeps the dashboard/orchd server alive (started by the 'team-orchestrator' logon task or start.ps1). No console window.

- single instance: exclusive lock on data\\supervisor.lock (a second supervisor exits 0 at once);
- restarts server.py when it dies (backoff 5s → 120s for crash loops);
- if another server already holds the port (e.g. started by hand), it just waits and checks again;
- data\\stop.flag (written by stop.ps1) stops it; a flag older than the last boot is ignored so autostart still works.
"""
from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DATA, LOGS = BASE / "data", BASE / "logs"
DATA.mkdir(exist_ok=True)
LOGS.mkdir(exist_ok=True)
STOP = DATA / "stop.flag"
NO_WINDOW = 0x08000000


def log(msg: str) -> None:
    with (LOGS / "supervisor.log").open("a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


def boot_time() -> float:
    try:
        return time.time() - ctypes.windll.kernel32.GetTickCount64() / 1000.0
    except Exception:  # noqa: BLE001
        return 0.0


def stop_requested() -> bool:
    try:
        return STOP.stat().st_mtime > boot_time()
    except OSError:
        return False


def port_busy(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def main() -> int:
    import msvcrt
    lockf = open(DATA / "supervisor.lock", "a+")
    try:
        msvcrt.locking(lockf.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return 0  # another supervisor is running
    if stop_requested():
        log("stop.flag present (since boot): not starting")
        return 0
    cfg = json.loads((BASE / "config.json").read_text(encoding="utf-8-sig"))
    port = int(cfg.get("port", 48740))
    (DATA / "supervisor.pid").write_text(str(os.getpid()), encoding="utf-8")
    log(f"supervisor started pid {os.getpid()}")
    delay = 5
    while not stop_requested():
        if port_busy(port):
            time.sleep(20)  # someone else serves the port; take over if it dies
            continue
        t0 = time.time()
        p = subprocess.Popen([sys.executable, str(BASE / "app" / "server.py")], cwd=str(BASE), creationflags=NO_WINDOW)
        log(f"server started pid {p.pid}")
        rc = p.wait()
        if stop_requested():
            break
        delay = 5 if time.time() - t0 > 120 else min(delay * 2, 120)
        log(f"server exited rc={rc}; restart in {delay}s")
        time.sleep(delay)
    log("supervisor stopped (stop.flag)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
