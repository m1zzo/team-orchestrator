"""Keeps the dashboard/orchd server alive (Windows: the 'team-orchestrator' logon task or start.ps1; Linux: start.sh or the
systemd --user unit). No console window.

- single instance: exclusive lock on data/supervisor.lock (msvcrt on Windows, fcntl.flock on Linux; a second supervisor exits 0 at once);
- restarts server.py when it dies (backoff 5s → 120s for crash loops);
- if another server already holds the port (e.g. started by hand), it just waits and checks again;
- data/stop.flag (written by stop.ps1 / stop.sh) stops it; a flag older than the last boot is ignored so autostart still works.
"""
from __future__ import annotations

import json
import os
import signal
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
IS_WIN = sys.platform == "win32"
NO_WINDOW = 0x08000000 if IS_WIN else 0


def log(msg: str) -> None:
    with (LOGS / "supervisor.log").open("a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


def boot_time() -> float:
    try:
        if IS_WIN:
            import ctypes
            return time.time() - ctypes.windll.kernel32.GetTickCount64() / 1000.0
        return time.time() - float(Path("/proc/uptime").read_text().split()[0])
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
    lockf = open(DATA / "supervisor.lock", "a+")
    try:
        if IS_WIN:
            import msvcrt
            msvcrt.locking(lockf.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lockf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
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
    child: list = []
    if not IS_WIN:
        def _term(signum, _frame):  # systemctl stop / kill: take the server down with us
            for c in child:
                try:
                    c.terminate()
                except OSError:
                    pass
            log(f"supervisor got signal {signum}: exiting")
            sys.exit(0)
        signal.signal(signal.SIGTERM, _term)
        signal.signal(signal.SIGINT, _term)
    while not stop_requested():
        if port_busy(port):
            time.sleep(20)  # someone else serves the port; take over if it dies
            continue
        t0 = time.time()
        p = subprocess.Popen([sys.executable, str(BASE / "app" / "server.py")], cwd=str(BASE), creationflags=NO_WINDOW)
        child[:] = [p]
        log(f"server started pid {p.pid}")
        rc = p.wait()
        child.clear()
        if stop_requested():
            break
        delay = 5 if time.time() - t0 > 120 else min(delay * 2, 120)
        log(f"server exited rc={rc}; restart in {delay}s")
        time.sleep(delay)
    log("supervisor stopped (stop.flag)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
