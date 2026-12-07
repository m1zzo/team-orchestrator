"""PLAN.md helpers. Section boundaries match run_engine.task_section (## Task N ... up to next ## Task or EOF)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

HEAD_RE = re.compile(r"(?m)^##\s*Task\s*#?(\d+)\b\s*:?\s*([^\n]*)$")


@dataclass
class PlanTask:
    num: int
    title: str
    body: str
    start: int
    end: int
    status: str = "UNKNOWN"
    lane: str = "none"
    blocked_by: list[int] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)
    qa: bool = False
    scheme: str | None = None
    ui: bool | None = None          # `UI: true|false`
    design: str | None = None       # required | optional | none  (`Design:`)
    design_mode: str | None = None  # lead | cli  (`Design-mode:`)
    ub: bool | None = None          # `UB: on|off` (legacy team-feature: missing = on)
    ub_roles: dict[str, bool] = field(default_factory=dict)  # `UB-roles: coder=on, reviewer=off` (all=… for every role)


def read(path: Path) -> tuple[str, bool]:
    raw = path.read_bytes().decode("utf-8", errors="replace")
    crlf = "\r\n" in raw
    return raw.replace("\r\n", "\n"), crlf


def write(path: Path, text: str, crlf: bool) -> None:
    data = text.replace("\n", "\r\n") if crlf else text
    tmp = path.with_suffix(path.suffix + ".orchtmp")
    tmp.write_bytes(data.encode("utf-8"))
    tmp.replace(path)


def parse(text: str) -> list[PlanTask]:
    heads = list(HEAD_RE.finditer(text))
    out = []
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        body = text[m.end():end]
        t = PlanTask(num=int(m.group(1)), title=m.group(2).strip(), body=body, start=m.start(), end=end)
        st = re.search(r"(?m)^Status:\s*([A-Za-z_]+)", body)
        t.status = st.group(1).upper() if st else "UNKNOWN"
        ro = re.search(r"(?mi)^Role:\s*(\w+)", body)
        t.lane = ro.group(1).lower() if ro else "none"
        bl = re.search(r"(?mi)^Blocked by:\s*(.*)$", body)
        if bl:
            t.blocked_by = [int(x) for x in re.findall(r"\d+", bl.group(1))]
        pa = re.search(r"(?m)^Paths:\s*(.*)$", body)
        if pa:
            t.paths = [p.strip().strip("`") for p in pa.group(1).split(",") if p.strip() and not p.strip().startswith("<")]
        qa = re.search(r"(?mi)^QA:\s*(\w+)", body)
        t.qa = bool(qa and qa.group(1).lower() == "on")
        sc = re.search(r"(?mi)^Scheme:\s*([a-z0-9_-]+)", body)
        t.scheme = sc.group(1).lower() if sc else None
        ui = re.search(r"(?mi)^UI:\s*(\w+)", body)
        if ui:
            v = ui.group(1).lower()
            t.ui = True if v in ("true", "yes", "on", "1") else False if v in ("false", "no", "off", "0") else None
        ds = re.search(r"(?mi)^Design:\s*(\w+)", body)
        if ds:
            raw = ds.group(1).lower()
            t.design = {"required": "required", "on": "required", "true": "required", "yes": "required",
                        "optional": "optional",
                        "none": "none", "off": "none", "false": "none", "no": "none"}.get(raw)
        dm = re.search(r"(?mi)^Design-mode:\s*(\w+)", body)
        if dm and dm.group(1).lower() in ("lead", "cli"):
            t.design_mode = dm.group(1).lower()
        ub = re.search(r"(?mi)^UB:\s*(\w+)", body)
        if ub and ub.group(1).lower() in ("on", "off"):
            t.ub = ub.group(1).lower() == "on"
        t.ub_roles = ub_roles(body)
        out.append(t)
    return out


_ONOFF = {"on": True, "true": True, "yes": True, "1": True, "off": False, "false": False, "no": False, "0": False}


def ub_roles(body: str) -> dict[str, bool]:
    m = re.search(r"(?mi)^UB-roles:\s*(.*)$", body)
    out: dict[str, bool] = {}
    for part in re.split(r"[,;]", m.group(1)) if m else []:
        k, _, v = part.partition("=")
        k, v = k.strip().lower(), v.strip().lower()
        if k and v in _ONOFF:
            out[k] = _ONOFF[v]
    return out


def field_value(body: str, name: str) -> str | None:
    m = re.search(rf"(?mi)^{re.escape(name)}:[ \t]*(\S*)", body)
    return m.group(1) if m else None


def set_field(text: str, num: int, name: str, value: str | None) -> str:
    """Set (or with value None remove) a `Name: value` line of task N; new lines go after Status:."""
    t = task(text, num)
    if not t:
        raise KeyError(f"task {num} not in PLAN")
    rx = rf"(?mi)^{re.escape(name)}:.*$"
    if value is None:
        body = re.sub(rx + r"\n?", "", t.body, count=1)
    elif re.search(rx, t.body):
        body = re.sub(rx, f"{name}: {value}", t.body, count=1)
    elif re.search(r"(?m)^Status:.*$", t.body):
        body = re.sub(r"(?m)^(Status:.*)$", lambda m: f"{m.group(1)}\n{name}: {value}", t.body, count=1)
    else:
        body = f"\n{name}: {value}" + t.body
    return text[:t.start] + text[t.start:t.end].replace(t.body, body, 1) + text[t.end:]


def task(text: str, num: int) -> PlanTask | None:
    return next((t for t in parse(text) if t.num == num), None)


def set_status(text: str, num: int, status: str) -> str:
    t = task(text, num)
    if not t:
        raise KeyError(f"task {num} not in PLAN")
    body = t.body
    if re.search(r"(?m)^Status:.*$", body):
        body = re.sub(r"(?m)^Status:.*$", f"Status: {status}", body, count=1)
    else:
        body = f"\nStatus: {status}" + body
    return text[:t.start] + text[t.start:t.end].replace(t.body, body, 1) + text[t.end:]


def append_to_task(text: str, num: int, block: str) -> str:
    """Insert a block at the end of task N (before a following non-Task `## ` heading such as `## Decisions`)."""
    t = task(text, num)
    if not t:
        raise KeyError(f"task {num} not in PLAN")
    sec = text[t.start:t.end]
    m = re.search(r"(?m)^##\s+(?!#)(?!Task\b)", sec[3:])
    cut = t.start + 3 + m.start() if m else t.end
    head, tail = text[:cut].rstrip("\n"), text[cut:].lstrip("\n")
    return head + "\n\n" + block.strip("\n") + "\n\n" + tail if tail else head + "\n\n" + block.strip("\n") + "\n"
