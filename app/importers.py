"""Read-only importers: Claude Code JSONL, Cursor usage CSV, team-feature run dirs. Never writes outside our DB."""
from __future__ import annotations

import csv
import glob
import hashlib
import json
import os
import re
import sqlite3
import time
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from pathlib import Path

ISO_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})")


def norm_ts(s: str | None) -> str | None:
    """Any ISO-ish UTC timestamp -> 'YYYY-MM-DD HH:MM:SS' (UTC)."""
    if not s:
        return None
    m = ISO_RE.match(s.strip())
    return f"{m.group(1)} {m.group(2)}" if m else None


def utc_str(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse_utc(s: str | None) -> datetime | None:
    s = norm_ts(s)
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc) if s else None


def _file_state(con, path: str):
    return con.execute("SELECT size, mtime, offset FROM files WHERE path=?", (path,)).fetchone()


def _save_file_state(con, path, kind, size, mtime, offset):
    con.execute("INSERT OR REPLACE INTO files(path, kind, size, mtime, offset, imported_at) VALUES (?,?,?,?,?,?)",
                (path, kind, size, mtime, offset, utc_str(datetime.now(timezone.utc))))


# ---------------------------------------------------------------- Claude Code JSONL
CLAUDE_UPSERT = """
INSERT INTO claude_turns(msg_id, request_id, ts, session, project_dir, cwd, branch, model, sidechain,
  inp, cache_w, cache_w5, cache_w1h, cache_r, out, thinking, src)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(msg_id) DO UPDATE SET
  inp=max(inp, excluded.inp), cache_w=max(cache_w, excluded.cache_w), cache_w5=max(cache_w5, excluded.cache_w5),
  cache_w1h=max(cache_w1h, excluded.cache_w1h), cache_r=max(cache_r, excluded.cache_r),
  out=max(out, excluded.out), thinking=max(thinking, excluded.thinking)
"""


def _claude_row(o: dict, project_dir: str, src: str):
    if o.get("type") != "assistant":
        return None
    msg = o.get("message") or {}
    u = msg.get("usage")
    model = msg.get("model") or ""
    if not u or model == "<synthetic>":
        return None
    mid = msg.get("id") or o.get("requestId") or o.get("uuid")
    if not mid:
        return None
    cw = int(u.get("cache_creation_input_tokens") or 0)
    cc = u.get("cache_creation") or {}
    w5 = cc.get("ephemeral_5m_input_tokens")
    w1 = cc.get("ephemeral_1h_input_tokens")
    if w5 is None and w1 is None:
        w5, w1 = cw, 0  # no breakdown -> assume 5m cache write
    else:
        w5, w1 = int(w5 or 0), int(w1 or 0)
        if w5 + w1 < cw:
            w5 += cw - w5 - w1  # partial breakdown -> bill remainder as 5m
    det = u.get("output_tokens_details") or {}
    return (mid, o.get("requestId"), norm_ts(o.get("timestamp")), o.get("sessionId"), project_dir, o.get("cwd"),
            o.get("gitBranch"), model, 1 if o.get("isSidechain") else 0, int(u.get("input_tokens") or 0), cw,
            int(w5 or 0), int(w1 or 0), int(u.get("cache_read_input_tokens") or 0), int(u.get("output_tokens") or 0),
            int(det.get("thinking_tokens") or 0), src)


def import_claude(con: sqlite3.Connection, root: Path) -> dict:
    stats = {"files": 0, "files_changed": 0, "rows": 0}
    if not root.is_dir():
        return stats
    for f in root.rglob("*.jsonl"):
        stats["files"] += 1
        try:
            st = f.stat()
        except OSError:
            continue
        key = str(f)
        prev = _file_state(con, key)
        offset = 0
        if prev:
            if prev["size"] == st.st_size and prev["mtime"] == st.st_mtime:
                continue
            offset = prev["offset"] if st.st_size >= prev["offset"] else 0
        try:
            with open(f, "rb") as fh:
                fh.seek(offset)
                data = fh.read()
        except OSError:
            continue
        end = data.rfind(b"\n")
        if end < 0:
            continue
        project_dir = f.relative_to(root).parts[0]
        batch = []
        for line in data[:end + 1].split(b"\n"):
            if b'"usage"' not in line or b'"assistant"' not in line:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            r = _claude_row(o, project_dir, key)
            if r:
                batch.append(r)
        if batch:
            con.executemany(CLAUDE_UPSERT, batch)
        _save_file_state(con, key, "claude", st.st_size, st.st_mtime, offset + end + 1)
        con.commit()
        stats["files_changed"] += 1
        stats["rows"] += len(batch)
    return stats


# ---------------------------------------------------------------- Cursor usage CSV
def _int(v) -> int:
    try:
        return int(float(v)) if v not in (None, "") else 0
    except ValueError:
        return 0


def import_cursor_csv(con: sqlite3.Connection, patterns: list[str]) -> dict:
    stats = {"files": 0, "files_changed": 0, "rows_new": 0}
    for pat in patterns:
        for p in sorted(glob.glob(pat)):
            stats["files"] += 1
            st = os.stat(p)
            prev = _file_state(con, p)
            if prev and prev["size"] == st.st_size and prev["mtime"] == st.st_mtime:
                continue
            with open(p, newline="", encoding="utf-8-sig") as fh:
                rows = list(csv.DictReader(fh))
            batch = []
            for r in rows:
                vals = [r.get("Date", ""), r.get("Cloud Agent ID", ""), r.get("Automation ID", ""), r.get("Kind", ""),
                        r.get("Model", ""), r.get("Max Mode", ""), r.get("Input (w/ Cache Write)", ""),
                        r.get("Input (w/o Cache Write)", ""), r.get("Cache Read", ""), r.get("Output Tokens", ""),
                        r.get("Total Tokens", "")]
                key = hashlib.sha1("\x1f".join(vals).encode("utf-8")).hexdigest()
                batch.append((key, norm_ts(vals[0]), vals[1], vals[2], vals[3], vals[4], vals[5], _int(vals[6]),
                              _int(vals[7]), _int(vals[8]), _int(vals[9]), _int(vals[10]), r.get("Cost", ""), p))
            before = con.total_changes
            con.executemany("INSERT OR IGNORE INTO cursor_rows(key, ts, cloud_agent, automation, kind, model, max_mode, "
                            "in_cw, in_nocw, cache_r, out, total, cost_text, src) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
            stats["rows_new"] += con.total_changes - before
            _save_file_state(con, p, "cursor_csv", st.st_size, st.st_mtime, 0)
            con.commit()
            stats["files_changed"] += 1
    return stats


# ---------------------------------------------------------------- team-feature runs
TASK_RE = re.compile(r"(?m)^##\s*Task\s*#?(\d+)\b[:.\s-]*(.*)$")
TAG_RE = re.compile(r"^(qa|coder(?:-[\w]+)?|reviewer|accepter)-task-(\d+)$")
SPRINT_RE = re.compile(r"(?:^|-)(?:s|sprint)(\d+)(?:-|$)", re.I)


def sprint_of(slug: str) -> str:
    m = SPRINT_RE.search(slug or "")
    return f"S{int(m.group(1))}" if m else "без спринта"


def _rd(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _first_line(p: Path) -> str:
    for line in _rd(p).splitlines():
        if line.strip():
            return line.strip()
    return ""


def _verdict(p: Path) -> str | None:
    if not p.is_file():
        return None
    s = _first_line(p).upper()
    for w in ("BLOCKERS", "PASS", "FAIL", "OK", "READY", "BLOCKED"):
        if w in s:
            return w
    return "?"


def discover_run_dirs(repos: list[Path]) -> list[tuple[Path, str]]:
    roots: list[tuple[Path, str]] = []
    for repo in repos:
        cands = [(repo / ".cursor" / "teams", repo.name)]
        for wt_parent in (repo / ".claude" / "worktrees", repo.parent / f"{repo.name}.wt"):
            if wt_parent.is_dir():
                for wt in wt_parent.iterdir():
                    if wt.is_dir():
                        cands.append((wt / ".cursor" / "teams", wt.name))
        for teams, loc in cands:
            for base, closed in ((teams, ""), (teams / "_closed", " (_closed)")):
                if base.is_dir():
                    for d in base.iterdir():
                        if d.is_dir() and (d / "PLAN.md").is_file():
                            roots.append((d, loc + closed))
    return roots


def _mtime_utc(p: Path) -> str | None:
    try:
        return utc_str(datetime.fromtimestamp(p.stat().st_mtime, timezone.utc))
    except OSError:
        return None


def import_runs(con: sqlite3.Connection, repos: list[Path], dirs: list[tuple[Path, str, str | None]] | None = None) -> dict:
    """dirs: (run dir, location, code repo) from the runs index (runs_store, one per run); None = scan legacy repo dirs."""
    runs, tasks, parts, exact = [], [], [], []
    entries = dirs if dirs is not None else [(d, loc, None) for d, loc in discover_run_dirs(repos)]
    for d, loc, repo_hint in entries:
        run_id = str(d)
        meta = {}
        try:
            meta = json.loads(_rd(d / "run.json") or "{}")
        except ValueError:
            pass
        plan = _rd(d / "PLAN.md")
        slug = meta.get("slug") or d.name
        title = meta.get("title") or ""
        if not title:
            m = re.search(r"(?m)^# PLAN:\s*(.+)$", plan)
            title = m.group(1).strip() if m else ""
        created = norm_ts(meta.get("created"))
        if not created:
            m = re.search(r"(?m)^Created:\s*(\S+)", plan)
            created = norm_ts(m.group(1)) if m else _mtime_utc(d / "PLAN.md")
        repo = meta.get("repo") or repo_hint or str(d.parent.parent.parent if d.parent.name != "_closed" else d.parent.parent.parent.parent)
        closed = 1 if (d.parent.name == "_closed" or (meta.get("status") or "").upper() == "CLOSED") else 0
        status = "CLOSED" if closed else (meta.get("status") or "ACTIVE")
        # mail
        mails = []
        for mf in (d / "mail").rglob("*.md") if (d / "mail").is_dir() else []:
            head = _rd(mf)[:400]
            h = dict(re.findall(r"(?m)^(from|kind|task|ts|Status):\s*(.+?)\s*$", head))
            mails.append(h)
        last = [created] if created else []
        last += [norm_ts(m.get("ts")) for m in mails if m.get("ts")]
        # tasks
        secs = list(TASK_RE.finditer(plan))
        coder_runs_total = retries_total = review_total = 0
        accepted = 0
        rep = d / "reports"
        for i, m in enumerate(secs):
            num = int(m.group(1))
            body = plan[m.end(): secs[i + 1].start() if i + 1 < len(secs) else len(plan)]
            sm = re.search(r"(?m)^Status:\s*([A-Z_]+)", body)
            st = sm.group(1) if sm else "UNKNOWN"
            rm = re.search(r"(?mi)^Role:\s*(\w+)", body)
            accepted += st == "ACCEPTED"
            tmails = [x for x in mails if (x.get("task") or "").strip() == str(num)]
            coder_runs = sum(1 for x in tmails if (x.get("from") or "").startswith("coder")
                             and (x.get("kind") or "").upper() in ("ENGINE_DONE", "ENGINE_EXIT"))
            if coder_runs == 0:
                coder_runs = sum(1 for x in tmails if (x.get("from") or "").startswith("coder") and (x.get("kind") or "").upper() == "DONE")
            review_runs = sum(1 for x in tmails if (x.get("kind") or "").upper() == "REVIEW")
            accept_runs = sum(1 for x in tmails if (x.get("kind") or "").upper() == "ACCEPT")
            coder_runs_total += coder_runs
            retries_total += max(0, coder_runs - 1)
            review_total += review_runs
            tasks.append((run_id, num, m.group(2).strip()[:200], st, rm.group(1) if rm else None,
                          _verdict(rep / f"review-{num}.md"), _verdict(rep / f"accept-{num}.md"),
                          _verdict(rep / f"accept-{num}-lead.md"), _verdict(rep / f"gate-{num}.md"),
                          coder_runs, review_runs, accept_runs))
        # participants
        runs_dir = d / "runs"
        tags = set()
        if (d / "participants").is_dir():
            tags |= {p.stem for p in (d / "participants").glob("*.json")}
        if runs_dir.is_dir():
            tags |= {p.name for p in runs_dir.iterdir() if p.is_dir()}
        for tag in sorted(tags):
            card = {}
            try:
                card = json.loads(_rd(d / "participants" / f"{tag}.json") or "{}")
            except ValueError:
                pass
            rd_ = runs_dir / tag
            tm = TAG_RE.match(tag)
            role = tm.group(1) if tm else tag
            task = card.get("task") or (tm.group(2) if tm else None)
            done = rd_ / ".done"
            started = norm_ts(card.get("started")) or (_mtime_utc(rd_ / "prompt.md") if (rd_ / "prompt.md").exists() else None)
            finished = norm_ts(card.get("finished")) or (_mtime_utc(done) if done.exists() else None)
            retry_lines = len(_rd(rd_ / "retries.log").splitlines()) if (rd_ / "retries.log").exists() else 0
            uj = rd_ / "usage.json"
            if uj.is_file():
                try:
                    u = json.loads(_rd(uj) or "{}")
                    exact.append((run_id, tag, role, str(task) if task else None, u.get("model") or card.get("model"),
                                  norm_ts(u.get("finished") or u.get("started")) or finished or started,
                                  norm_ts(u.get("started")) or started, norm_ts(u.get("finished")) or finished,
                                  int(u.get("input_tokens") or 0), int(u.get("cache_write_tokens") or 0),
                                  int(u.get("cache_read_tokens") or 0), int(u.get("output_tokens") or 0),
                                  u.get("session_id"), len(u.get("attempts") or []), str(uj)))
                except (ValueError, TypeError):
                    pass
            parts.append((run_id, tag, role, str(task) if task else None, card.get("engine"), card.get("model"),
                          card.get("status"), started, finished,
                          (_rd(done).strip() if done.exists() else None), 1 if done.exists() else 0,
                          _mtime_utc(rd_ / "out.txt") if (rd_ / "out.txt").exists() else None, retry_lines))
            last += [x for x in (started, finished) if x]
        last_ts = max([x for x in last if x], default=None)
        runs.append((run_id, slug, title, repo, loc, status, closed, sprint_of(slug), created, last_ts, len(secs),
                     accepted, coder_runs_total, retries_total, review_total,
                     sum(1 for x in mails if (x.get("kind") or "").upper() in ("QUESTION", "ESCALATION", "SENSITIVE")),
                     sum(1 for x in mails if (x.get("kind") or "").upper() == "ENGINE_EXIT")))
    con.execute("DELETE FROM runs")
    con.execute("DELETE FROM tasks")
    con.execute("DELETE FROM participants")
    con.executemany("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", runs)
    con.executemany("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", tasks)
    con.executemany("INSERT INTO participants VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", parts)
    con.execute("DELETE FROM role_usage")
    con.executemany("INSERT INTO role_usage VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", exact)
    con.commit()
    return {"runs": len(runs), "tasks": len(tasks), "participants": len(parts), "exact_usage": len(exact)}


# ---------------------------------------------------------------- attribution (approximate)
def _base_model(m: str | None) -> str:
    return (m or "").lower()


def attribute_cursor(con: sqlite3.Connection, pad_before: int, pad_after: int) -> dict:
    """Cursor CSV rows -> role/task/run by participant time windows and same model. Approximate by design."""
    now = datetime.now(timezone.utc)
    wins = []
    exact_tags = {(r[0], r[1]) for r in con.execute("SELECT run_id, tag FROM role_usage")}
    for p in con.execute("SELECT p.*, r.slug FROM participants p JOIN runs r USING(run_id) WHERE p.engine='cursor' AND p.started IS NOT NULL"):
        s = parse_utc(p["started"]) - timedelta(seconds=pad_before)
        if p["finished"]:
            e = parse_utc(p["finished"]) + timedelta(seconds=pad_after)
        elif not p["has_done"]:
            e = min(now, parse_utc(p["started"]) + timedelta(hours=6))
        else:
            continue
        wins.append((utc_str(s), utc_str(e), _base_model(p["model"]), p["run_id"], p["role"], p["task"], p["tag"],
                     1 if (p["run_id"], p["tag"]) in exact_tags else 0))
    wins.sort()
    con.execute("UPDATE cursor_rows SET run_id=NULL, role=NULL, task=NULL, part_tag=NULL, ambiguous=NULL, superseded=0")
    if not wins:
        con.commit()
        return {"windows": 0, "rows": 0}
    lo, hi = wins[0][0], max(w[1] for w in wins)
    starts = [w[0] for w in wins]
    upd = []
    amb = 0
    for r in con.execute("SELECT key, ts, model FROM cursor_rows WHERE ts BETWEEN ? AND ?", (lo, hi)).fetchall():
        i = bisect_right(starts, r["ts"])
        cands = [w for w in wins[:i] if w[1] >= r["ts"] and w[2] == _base_model(r["model"])]
        if not cands:
            continue
        w = cands[-1]  # latest-started matching window
        a = 1 if len(cands) > 1 else 0
        amb += a
        upd.append((w[3], w[4], w[5], w[6], a, w[7], r["key"]))
    # superseded=1: the role has exact usage.json, so this CSV row is replaced by it in all totals
    con.executemany("UPDATE cursor_rows SET run_id=?, role=?, task=?, part_tag=?, ambiguous=?, superseded=? WHERE key=?", upd)
    con.commit()
    return {"windows": len(wins), "rows": len(upd), "ambiguous": amb}


def _norm_path(p: str | None) -> str:
    return os.path.normcase(os.path.normpath(p)) if p else ""


def _main_repo(norm_path: str) -> str:
    """Main checkout of a worktree path (pure path logic): <X>/.claude/worktrees/<n> or <X>.wt/<n> -> <X>; else ''."""
    p = Path(norm_path)
    if p.parent.name == "worktrees" and p.parent.parent.name == ".claude":
        return _norm_path(str(p.parents[2]))
    if p.parent.name.lower().endswith(".wt") and len(p.parent.name) > 3:
        return _norm_path(str(p.parent.parent / p.parent.name[:-3]))
    return ""


def attribute_claude(con: sqlite3.Connection) -> dict:
    """Claude turns -> run: run.repo is the longest prefix of cwd, ts inside [created-1h, last+1h]; several -> nearest.

    A lead session usually sits in the main checkout while the run's code lives in a worktree (<repo>.wt/<name> or
    <repo>/.claude/worktrees/<name>): such a turn (cwd = main checkout) also matches the runs of its worktrees."""
    runs = []
    for r in con.execute("SELECT run_id, repo, created, last_ts FROM runs WHERE created IS NOT NULL"):
        s = parse_utc(r["created"]) - timedelta(hours=1)
        e = parse_utc(r["last_ts"] or r["created"]) + timedelta(hours=1)
        runs.append((_norm_path(r["repo"]), utc_str(s), utc_str(e), r["run_id"]))
    repos = sorted({x[0] for x in runs} | {m for x in runs if (m := _main_repo(x[0]))}, key=len, reverse=True)
    cache: dict = {}
    upd = []
    cur = con.execute("SELECT msg_id, ts, cwd, run_id, run_n FROM claude_turns")
    for t in cur.fetchall():
        cwd = _norm_path(t["cwd"])
        repo = cache.get(cwd)
        if repo is None:
            repo = next((rp for rp in repos if cwd == rp or cwd.startswith(rp + os.sep)), "")
            rest = cwd[len(repo):] if repo else ""
            if os.sep + ".claude" + os.sep + "worktrees" + os.sep in rest + os.sep:
                repo = ""  # another worktree of the same repo that has no runs of its own
            cache[cwd] = repo
        rid, n = None, 0
        if repo and t["ts"]:
            c = [x for x in runs if (x[0] == repo or _main_repo(x[0]) == repo) and x[1] <= t["ts"] <= x[2]]
            n = len(c)
            if c:
                rid = min(c, key=lambda x: abs((parse_utc(x[2]) - parse_utc(t["ts"])).total_seconds()))[3] if n > 1 else c[0][3]
        if rid != t["run_id"] or n != (t["run_n"] or 0):
            upd.append((rid, n, t["msg_id"]))
    con.executemany("UPDATE claude_turns SET run_id=?, run_n=? WHERE msg_id=?", upd)
    con.commit()
    return {"updated": len(upd)}


def run_all(con: sqlite3.Connection, cfg: dict) -> dict:
    t0 = time.time()
    out = {}
    out["claude"] = import_claude(con, Path(cfg["claude_projects"]))
    out["cursor_csv"] = import_cursor_csv(con, cfg["cursor_csv_globs"])
    repos = [Path(p) for p in cfg.get("team_repos", [])]
    wr = Path(cfg.get("watch_repos_file", ""))
    if wr.is_file():
        for line in _rd(wr).splitlines():
            line = line.strip()
            if line and not line.startswith("#") and Path(line).is_dir():
                repos.append(Path(line))
    dirs = None
    try:  # central runs root: index native runs, mirror legacy dirs into <root>/_archive, read one dir per run
        import runs_store
        sync = runs_store.sync_all(con, cfg)
        out["runs_sync"] = {k: sync[k] for k in ("native", "legacy", "copied", "seconds") if k in sync} | {"errors": len(sync.get("errors") or [])}
        dirs = runs_store.index_dirs(con, cfg)
    except Exception as ex:  # noqa: BLE001  (fallback: legacy scan, as before)
        out["runs_sync"] = {"error": repr(ex)[:300]}
    out["runs"] = import_runs(con, repos, dirs)
    out["attr_cursor"] = attribute_cursor(con, cfg.get("attribution_pad_before_sec", 30), cfg.get("attribution_pad_after_sec", 90))
    out["attr_claude"] = attribute_claude(con)
    out["seconds"] = round(time.time() - t0, 1)
    out["finished"] = utc_str(datetime.now(timezone.utc))
    con.execute("INSERT OR REPLACE INTO meta VALUES ('last_import', ?)", (json.dumps(out, ensure_ascii=False),))
    con.commit()
    return out
