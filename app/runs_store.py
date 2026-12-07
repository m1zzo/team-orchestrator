"""One runs root for every team-feature run (owned by the orchestrator) + an index of all runs in orch.db.

Layout (same rules as the skill's tf_paths.py):
  <root>/<repo>/<tree>/<slug>/ , <root>/<repo>/<tree>/_closed/<slug>/      native runs (init_run writes here)
  <root>/_archive/<repo>/<tree>/[_closed/]<slug>/                          copies of runs that live elsewhere:
      legacy <repo>/.cursor/teams dirs of every watched repo and worktree (mirrored on every import, so runs survive
      a removed worktree/branch) and folders imported once (import_folder). Kept outside <repo>/<tree> so the skill's
      scripts never see a run twice.
Sources are only read. Copies are incremental (size/mtime), a newer file in the copy is never overwritten, nothing in
the root is deleted. Index: table run_index (identity = repo/tree/slug@created), sources, first/last seen, hashes.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = BASE / "runs"
ARCHIVE = "_archive"
CLOSED = "_closed"
TF_CONFIG = Path.home() / ".team-feature" / "config.json"
SKIP_NAMES = {".git", "__pycache__"}
SKIP_SUFFIXES = (".orchtmp", ".tmp", ".lock")

SCHEMA = """
CREATE TABLE IF NOT EXISTS run_index (
  key TEXT PRIMARY KEY, repo TEXT, tree TEXT, slug TEXT, created TEXT, repo_path TEXT, dir TEXT, kind TEXT,
  closed INTEGER, status TEXT, sources TEXT, first_seen TEXT, last_seen TEXT, last_sync TEXT,
  files INTEGER, bytes INTEGER, plan_sha TEXT, sig TEXT
);
"""
_tree_cache: dict[str, tuple[str, str]] = {}
_lock = threading.Lock()  # one sync/import at a time (copies use fixed temp names)


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def runs_root(cfg: dict) -> Path:
    v = str(cfg.get("runs_root") or "").strip()
    return Path(v) if v else DEFAULT_ROOT


def ensure_schema(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)


def safe_name(s: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", s).strip(" .")
    return s or "_"


def tree_key(repo: Path) -> tuple[str, str]:
    p = Path(os.path.normpath(str(repo)))
    k = os.path.normcase(str(p))
    if k in _tree_cache:
        return _tree_cache[k]
    res: tuple[str, str] | None = None
    if p.parent.name == "worktrees" and p.parent.parent.name == ".claude":
        res = (p.parents[2].name, p.name)
    elif p.parent.name.endswith(".wt") and len(p.parent.name) > 3:
        res = (p.parent.name[:-3], p.name)
    elif p.is_dir():
        try:
            out = subprocess.run(["git", "-C", str(p), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                                 creationflags=0x08000000 if os.name == "nt" else 0).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            out = ""
        if out:
            common = Path(out)
            main = common.parent if common.name == ".git" else common
            res = (main.name, p.name)
    res = res or (p.name, p.name)
    _tree_cache[k] = res
    return res


def _rd(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def run_meta(d: Path) -> dict:
    try:
        m = json.loads(_rd(d / "run.json") or "{}")
        return m if isinstance(m, dict) else {}
    except ValueError:
        return {}


def created_of(d: Path, meta: dict | None = None) -> str:
    meta = meta if meta is not None else run_meta(d)
    c = str(meta.get("created") or "")
    if not c:
        m = re.search(r"(?m)^Created:\s*(\S+)", _rd(d / "PLAN.md"))
        c = m.group(1) if m else ""
    m2 = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})", c)
    return f"{m2.group(1)}T{m2.group(2)}" if m2 else ""


def ident(d: Path, repo_hint: Path | None = None, names_hint: tuple[str, str] | None = None) -> dict:
    """Identity of a run dir: repo/tree names from run.json repo (or the hints), slug, created."""
    meta = run_meta(d)
    rp = meta.get("repo")
    repo_path = Path(rp) if rp else repo_hint
    if repo_path is not None:
        r, t = tree_key(repo_path)
    elif names_hint:
        r, t = names_hint
    else:
        r, t = "unknown", "unknown"
    slug = str(meta.get("slug") or d.name)
    cr = created_of(d, meta)
    closed = d.parent.name == CLOSED or str(meta.get("status") or "").upper() == "CLOSED"
    return {"repo": safe_name(r), "tree": safe_name(t), "slug": safe_name(slug), "created": cr,
            "repo_path": str(repo_path) if repo_path else None, "closed": 1 if closed else 0,
            "status": "CLOSED" if closed else str(meta.get("status") or "ACTIVE"),
            "key": f"{safe_name(r)}/{safe_name(t)}/{safe_name(slug)}@{cr}".lower()}


def _walk(d: Path):
    for dp, dns, fns in os.walk(d):
        dns[:] = [x for x in dns if x not in SKIP_NAMES]
        for fn in fns:
            if fn.endswith(SKIP_SUFFIXES):
                continue
            yield Path(dp) / fn


def signature(d: Path) -> tuple[str, int, int]:
    n = size = 0
    mx = 0
    for f in _walk(d):
        try:
            s = f.stat()
        except OSError:
            continue
        n += 1
        size += s.st_size
        mx = max(mx, int(s.st_mtime))
    return f"{n}:{size}:{mx}", n, size


def plan_sha(d: Path) -> str | None:
    try:
        return hashlib.sha1((d / "PLAN.md").read_bytes()).hexdigest()
    except OSError:
        return None


def copy_tree(src: Path, dst: Path) -> dict:
    """Incremental one-way copy: new or changed (size, or newer mtime) files only; never overwrites a newer target."""
    copied = skipped = newer_kept = 0
    for f in _walk(src):
        rel = f.relative_to(src)
        t = dst / rel
        try:
            s = f.stat()
            if t.exists():
                ts = t.stat()
                if ts.st_size == s.st_size and abs(ts.st_mtime - s.st_mtime) < 2:
                    skipped += 1
                    continue
                if ts.st_mtime > s.st_mtime + 2:
                    newer_kept += 1
                    continue
            t.parent.mkdir(parents=True, exist_ok=True)
            tmp = t.with_name(t.name + ".orchcopy")
            shutil.copy2(f, tmp)
            os.replace(tmp, t)
            copied += 1
        except OSError:
            continue
    return {"copied": copied, "skipped": skipped, "newer_kept": newer_kept}


def _row(con, key):
    return con.execute("SELECT * FROM run_index WHERE key=?", (key,)).fetchone()


def _dest_for(root: Path, idn: dict, kind: str) -> Path:
    base = root / ARCHIVE if kind != "native" else root
    tree_dir = base / idn["repo"] / idn["tree"]
    return (tree_dir / CLOSED / idn["slug"]) if idn["closed"] else (tree_dir / idn["slug"])


def _upsert(con, idn: dict, d: Path, kind: str, source: str | None, sig: str, files: int, size: int) -> None:
    r = _row(con, idn["key"])
    ts = now()
    srcs = json.loads(r["sources"]) if r and r["sources"] else {}
    if source:
        srcs[source] = {"sig": sig, "seen": ts, **({"first": srcs.get(source, {}).get("first") or ts})}
    if r is None:
        con.execute("INSERT INTO run_index VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (idn["key"], idn["repo"], idn["tree"], idn["slug"], idn["created"], idn["repo_path"], str(d), kind,
                     idn["closed"], idn["status"], json.dumps(srcs, ensure_ascii=False), ts, ts, ts, files, size, plan_sha(d), sig))
    else:
        if r["kind"] == "native" and kind != "native":
            kind, d = "native", Path(r["dir"])  # a native run wins over any copy of it
        con.execute("UPDATE run_index SET repo_path=COALESCE(?, repo_path), dir=?, kind=?, closed=?, status=?, sources=?, "
                    "last_seen=?, last_sync=?, files=?, bytes=?, plan_sha=?, sig=? WHERE key=?",
                    (idn["repo_path"], str(d), kind, idn["closed"], idn["status"], json.dumps(srcs, ensure_ascii=False), ts, ts,
                     files, size, plan_sha(d), sig, idn["key"]))


def adopt_copy(con, root: Path, src: Path, idn: dict, kind: str) -> dict:
    """Copy one run dir into <root>/_archive/... (or reuse the copy it already has) and index it."""
    src_key = os.path.normcase(os.path.normpath(str(src)))
    r = _row(con, idn["key"])
    sig, files, size = signature(src)
    if r is not None and r["kind"] == "native":
        _upsert(con, idn, Path(r["dir"]), "native", src_key, sig, int(r["files"] or 0), int(r["bytes"] or 0))
        return {"action": "native-exists"}
    dest = Path(r["dir"]) if r is not None and r["dir"] else _dest_for(root, idn, kind)
    want = _dest_for(root, idn, kind)
    if r is not None and dest != want and dest.parent.name != CLOSED and idn["closed"] and dest.is_dir() and not want.exists():
        want.parent.mkdir(parents=True, exist_ok=True)
        os.replace(dest, want)  # our own copy follows the source into _closed
        dest = want
    if r is None and dest.exists():
        other = ident(dest)
        if other["key"] != idn["key"] and other["slug"] == idn["slug"] and other["created"] != idn["created"]:
            dest = dest.with_name(f"{idn['slug']}~{(idn['created'] or 'nocreated').replace(':', '')}")
    srcs = json.loads(r["sources"]) if r is not None and r["sources"] else {}
    if r is not None and srcs.get(src_key, {}).get("sig") == sig and dest.is_dir():
        _upsert(con, idn, dest, r["kind"] or kind, src_key, sig, int(r["files"] or 0), int(r["bytes"] or 0))
        return {"action": "unchanged"}
    st = copy_tree(src, dest)
    s2, f2, b2 = signature(dest)
    _upsert(con, idn, dest, kind, src_key, sig, f2, b2)
    return {"action": "copied" if st["copied"] else "same", **st}


def legacy_dirs(cfg: dict) -> list[tuple[Path, Path]]:
    """(run dir, its repo/worktree) of every legacy <tree>/.cursor/teams[/_closed]/<slug> of the watched repos."""
    repos = [Path(p) for p in cfg.get("team_repos", [])]
    wr = Path(cfg.get("watch_repos_file", "") or "")
    if str(wr) and wr.is_file():
        for line in _rd(wr).splitlines():
            line = line.strip()
            if line and not line.startswith("#") and Path(line).is_dir():
                repos.append(Path(line))
    out: list[tuple[Path, Path]] = []
    seen = set()
    for repo in repos:
        trees = [repo]
        for wt_parent in (repo / ".claude" / "worktrees", repo.parent / f"{repo.name}.wt"):
            if wt_parent.is_dir():
                trees += [w for w in wt_parent.iterdir() if w.is_dir()]
        for tree in trees:
            teams = tree / ".cursor" / "teams"
            for base in (teams, teams / CLOSED):
                if not base.is_dir():
                    continue
                for d in base.iterdir():
                    k = os.path.normcase(str(d))
                    if d.is_dir() and not d.name.startswith("_") and (d / "PLAN.md").is_file() and k not in seen:
                        seen.add(k)
                        out.append((d, tree))
    return out


def _layout_names(d: Path, root: Path) -> tuple[str, str]:
    """repo and tree from <root>/repo/tree/... or <root>/_archive/repo/tree/... (incl. _closed/slug)."""
    try:
        parts = d.parts
        if ARCHIVE in parts:
            rest = parts[parts.index(ARCHIVE) + 1 :]
        else:
            rest = d.relative_to(root).parts
        if len(rest) >= 3:
            return rest[0], rest[1]
    except (ValueError, IndexError):
        pass
    if d.parent.name == CLOSED:
        return d.parent.parent.parent.name, d.parent.parent.name
    return d.parent.parent.name, d.parent.name


def _tree_run_dirs(tree_dir: Path) -> list[Path]:
    out: list[Path] = []
    for base in (tree_dir, tree_dir / CLOSED):
        if base.is_dir():
            out += [d for d in base.iterdir()
                    if d.is_dir() and not d.name.startswith("_") and (d / "PLAN.md").is_file()]
    return out


def native_dirs(root: Path) -> list[Path]:
    out: list[Path] = []
    if not root.is_dir():
        return out
    for rdir in root.iterdir():
        if not rdir.is_dir() or rdir.name.startswith("_"):
            continue
        for tdir in rdir.iterdir():
            if tdir.is_dir():
                out += _tree_run_dirs(tdir)
    return out


def archive_dirs(root: Path) -> list[Path]:
    """Run dirs under <root>/_archive/repo/tree/... (not scanned by native_dirs)."""
    out: list[Path] = []
    base = root / ARCHIVE
    if not base.is_dir():
        return out
    for rdir in base.iterdir():
        if not rdir.is_dir() or rdir.name.startswith("_"):
            continue
        for tdir in rdir.iterdir():
            if tdir.is_dir():
                out += _tree_run_dirs(tdir)
    return out


def _backfill_archive(con: sqlite3.Connection, d: Path, root: Path) -> bool:
    """Index an on-disk _archive copy if run_index has no row or the indexed dir is missing PLAN.md."""
    idn = ident(d, names_hint=_layout_names(d, root))
    r = _row(con, idn["key"])
    if r is not None and r["kind"] == "native":
        return False
    if r is not None and r["dir"]:
        prev = Path(r["dir"])
        if prev.is_dir() and (prev / "PLAN.md").is_file():
            return False
    sig, files, size = signature(d)
    kind = (r["kind"] if r and r["kind"] else "legacy")
    _upsert(con, idn, d, kind, None, sig, files, size)
    return True


def sync_all(con: sqlite3.Connection, cfg: dict) -> dict:
    with _lock:
        return _sync_all(con, cfg)


def _sync_all(con: sqlite3.Connection, cfg: dict) -> dict:
    """Index native runs of the root and mirror every legacy run dir into <root>/_archive. Read-only on sources."""
    t0 = time.time()
    ensure_schema(con)
    root = runs_root(cfg)
    st: dict[str, Any] = {"root": str(root), "native": 0, "legacy": 0, "archive": 0, "copied": 0, "unchanged": 0, "errors": []}
    for d in native_dirs(root):
        try:
            idn = ident(d, names_hint=_layout_names(d, root))
            sig, files, size = signature(d)
            _upsert(con, idn, d, "native", None, sig, files, size)
            st["native"] += 1
        except Exception as ex:  # noqa: BLE001
            st["errors"].append(f"{d}: {ex!r}"[:300])
    for d in archive_dirs(root):
        try:
            if _backfill_archive(con, d, root):
                st["archive"] += 1
        except Exception as ex:  # noqa: BLE001
            st["errors"].append(f"{d}: {ex!r}"[:300])
    for d, tree in legacy_dirs(cfg):
        try:
            idn = ident(d, repo_hint=tree)
            res = adopt_copy(con, root, d, idn, "legacy")
            st["legacy"] += 1
            st["copied" if res["action"] == "copied" else "unchanged"] += 1
        except Exception as ex:  # noqa: BLE001
            st["errors"].append(f"{d}: {ex!r}"[:300])
    con.commit()
    st["seconds"] = round(time.time() - t0, 1)
    st["finished"] = now()
    st["errors"] = st["errors"][:20]
    con.execute("INSERT OR REPLACE INTO meta VALUES ('runs_sync', ?)", (json.dumps(st, ensure_ascii=False),))
    con.commit()
    return st


def find_run_dirs(folder: Path, max_depth: int = 5) -> list[Path]:
    out: list[Path] = []
    folder = Path(folder)

    def rec(d: Path, depth: int) -> None:
        try:
            kids = [k for k in d.iterdir() if k.is_dir() and k.name not in SKIP_NAMES]
        except OSError:
            return
        if (d / "PLAN.md").is_file():
            out.append(d)
            return  # a run's own subfolders are not runs
        if depth < max_depth:
            for k in sorted(kids):
                rec(k, depth + 1)
    rec(folder, 0)
    return out


def import_folder(con: sqlite3.Connection, cfg: dict, folder: str | Path, repo: str = "", tree: str = "") -> dict:
    with _lock:
        return _import_folder(con, cfg, folder, repo, tree)


def _import_folder(con: sqlite3.Connection, cfg: dict, folder: str | Path, repo: str = "", tree: str = "") -> dict:
    """Copy every run dir found under `folder` (read-only) into <root>/_archive/<repo>/<tree>/... and index it.
    repo/tree only name runs whose run.json has no "repo" (default: 'imported' / folder name)."""
    ensure_schema(con)
    folder = Path(folder)
    if not folder.is_dir():
        return {"ok": False, "error": f"нет папки: {folder}"}
    root = runs_root(cfg)
    try:
        if os.path.normcase(str(folder.resolve())).startswith(os.path.normcase(str(root.resolve()))):
            return {"ok": False, "error": "папка уже внутри каталога прогонов"}
    except OSError:
        pass
    hint = (repo or "imported", tree or folder.name)
    res: dict[str, Any] = {"ok": True, "folder": str(folder), "found": 0, "copied": 0, "unchanged": 0, "native": 0, "errors": [], "runs": []}
    for d in find_run_dirs(folder):
        try:
            idn = ident(d, names_hint=hint)
            r = adopt_copy(con, root, d, idn, "import")
            res["found"] += 1
            k = {"copied": "copied", "native-exists": "native"}.get(r["action"], "unchanged")
            res[k] += 1
            res["runs"].append({"slug": idn["slug"], "repo": idn["repo"], "tree": idn["tree"], "closed": idn["closed"], "action": r["action"]})
        except Exception as ex:  # noqa: BLE001
            res["errors"].append(f"{d}: {ex!r}"[:300])
    con.commit()
    res["runs"] = res["runs"][:300]
    return res


def index_dirs(con: sqlite3.Connection, cfg: dict | None = None) -> list[tuple[Path, str, str | None]]:
    """(dir, location label, repo path) of every indexed run, one per identity (native > copy). With cfg, legacy run
    dirs that are not in the index (copy failed) are added as they are, so the dashboard never loses a live run."""
    ensure_schema(con)
    out = []
    keys = set()
    for r in con.execute("SELECT key, dir, tree, closed, repo_path, kind FROM run_index ORDER BY key").fetchall():
        d = Path(r["dir"])
        if not (d / "PLAN.md").is_file() and (d.parent / CLOSED / d.name / "PLAN.md").is_file():
            d = d.parent / CLOSED / d.name  # closed in place (registry.py close) after it was indexed
            con.execute("UPDATE run_index SET dir=?, closed=1, status='CLOSED' WHERE key=?", (str(d), r["key"]))
            con.commit()
            r = dict(r, closed=1)
        if (d / "PLAN.md").is_file():
            loc = r["tree"] + (" (_closed)" if r["closed"] else "") + ("" if r["kind"] == "native" else f" [{r['kind']}]")
            out.append((d, loc, r["repo_path"]))
            keys.add(r["key"])
    if cfg is not None:
        root = runs_root(cfg)
        for d, tree in legacy_dirs(cfg):
            idn = ident(d, repo_hint=tree)
            if idn["key"] not in keys:
                keys.add(idn["key"])
                out.append((d, idn["tree"] + (" (_closed)" if idn["closed"] else ""), str(tree)))
        for d in archive_dirs(root):
            idn = ident(d, names_hint=_layout_names(d, root))
            if idn["key"] not in keys and (d / "PLAN.md").is_file():
                keys.add(idn["key"])
                r = _row(con, idn["key"])
                kind = r["kind"] if r else "legacy"
                loc = idn["tree"] + (" (_closed)" if idn["closed"] else "") + ("" if kind == "native" else f" [{kind}]")
                out.append((d, loc, idn.get("repo_path")))
    return out


def dir_size(root: Path) -> tuple[int, int]:
    n = size = 0
    for f in _walk(root) if root.is_dir() else []:
        try:
            size += f.stat().st_size
            n += 1
        except OSError:
            pass
    return n, size


def status(con: sqlite3.Connection, cfg: dict) -> dict:
    ensure_schema(con)
    root = runs_root(cfg)
    row = con.execute("SELECT value FROM meta WHERE key='runs_sync'").fetchone()
    counts = {r[0]: r[1] for r in con.execute("SELECT kind, count(*) FROM run_index GROUP BY kind")}
    try:
        tfc = json.loads(_rd(TF_CONFIG) or "{}").get("runs_root")
    except ValueError:
        tfc = None
    free = None
    try:
        free = shutil.disk_usage(root if root.exists() else root.anchor or root.parent).free
    except OSError:
        pass
    files, size = dir_size(root)
    return {"root": str(root), "default": str(DEFAULT_ROOT), "configured": bool(cfg.get("runs_root")), "exists": root.is_dir(),
            "skill_config": str(TF_CONFIG), "skill_root": tfc, "skill_root_matches": bool(tfc) and os.path.normcase(os.path.normpath(str(tfc))) == os.path.normcase(os.path.normpath(str(root))),
            "env_TEAM_RUNS_ROOT": os.environ.get("TEAM_RUNS_ROOT"), "index": counts, "files": files, "bytes": size,
            "free_bytes": free, "last_sync": json.loads(row[0]) if row else None}


def write_skill_config(root: Path) -> dict:
    """~/.team-feature/config.json {"runs_root": ...} for every team-feature script (backup of an existing file)."""
    TF_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {}
    backup = None
    if TF_CONFIG.exists():
        try:
            data = json.loads(_rd(TF_CONFIG) or "{}")
        except ValueError:
            data = {}
        backup = TF_CONFIG.with_name(TF_CONFIG.name + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(TF_CONFIG, backup)
    data["runs_root"] = str(root)
    data["_note"] = "written by team-orchestrator (Settings -> Каталог прогонов); env TEAM_RUNS_ROOT overrides"
    tmp = TF_CONFIG.with_name(TF_CONFIG.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, TF_CONFIG)
    return {"path": str(TF_CONFIG), "backup": str(backup) if backup else None}

# --- appended helpers for the Orchestrator archive tab (step 19) ---

def slug_prefix(slug: str) -> str:
    """Group key derived from the slug: client-s8-r-view → client-s8, rsn-ifc-mapping-bugs → rsn-ifc."""
    s = (slug or "").strip()
    if not s:
        return ""
    m = re.match(r"^([A-Za-z][A-Za-z0-9]*-s\d+)", s)
    if m:
        return m.group(1).lower()
    parts = s.split("-")
    if len(parts) >= 3:
        return "-".join(parts[:2]).lower()
    if len(parts) == 2:
        return parts[0].lower()
    return s.lower()


def _norm_created(s: str | None) -> str:
    """UTC timestamp in YYYY-MM-DDTHH:MM:SSZ so the list sorts and parseTs() agree."""
    t = (s or "").strip()
    if not t:
        return ""
    m = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::(\d{2}))?(?:Z|[+-]\d{2}:\d{2})?", t)
    if m:
        return f"{m.group(1)}T{m.group(2)}:{m.group(3) or '00'}Z"
    return t


def _created_day(s: str | None) -> str:
    m = re.match(r"(\d{4}-\d{2}-\d{2})", (s or "").strip())
    return m.group(1) if m else ""


def lookup_index(con: sqlite3.Connection, ref: str | None = None, key: str | None = None) -> list[dict[str, Any]]:
    """Resolve a run_index row by unique key, slug, or directory. May return several hits for a colliding slug."""
    ensure_schema(con)
    if key:
        r = _row(con, str(key).lower())
        return [dict(r)] if r else []
    if not ref:
        return []
    ref = str(ref)
    r = _row(con, ref.lower())
    if r:
        return [dict(r)]
    rows = con.execute("SELECT * FROM run_index WHERE slug=? OR key=? OR dir=?", (ref, ref.lower(), ref)).fetchall()
    # case-insensitive dir match on Windows
    if not rows:
        rows = [x for x in con.execute("SELECT * FROM run_index").fetchall()
                if os.path.normcase(os.path.normpath(x["dir"] or "")) == os.path.normcase(os.path.normpath(ref))]
    # unique by key
    seen: set[str] = set()
    out = []
    for row in rows:
        d = dict(row)
        if d["key"] in seen:
            continue
        seen.add(d["key"])
        out.append(d)
    return out


def list_archive(con: sqlite3.Connection, *, q: str | None = None, kind: str | None = None,
                 status: str | None = None, prefix: str | None = None,
                 date_from: str | None = None, date_to: str | None = None,
                 live: dict[str, str] | None = None) -> dict[str, Any]:
    """All indexed runs, newest first, with task counts from the usage `runs` table and live status overlay.

    `live` maps run_dir → current orchd status for runs still registered. Filters apply after the overlay.
    """
    ensure_schema(con)
    live = live or {}
    live_norm = {os.path.normcase(os.path.normpath(k)): v for k, v in live.items()}
    rows = [dict(r) for r in con.execute(
        "SELECT i.key, i.repo, i.tree, i.slug, i.created, i.repo_path, i.dir, i.kind, i.closed, i.status, "
        "i.first_seen, i.files, i.bytes, r.title, r.tasks_total, r.tasks_accepted, r.sprint, r.created AS run_created "
        "FROM run_index i LEFT JOIN runs r ON r.run_id = i.dir"
    ).fetchall()]
    # slug collision flag
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["slug"]] = counts.get(r["slug"], 0) + 1
    items = []
    for r in rows:
        nd = os.path.normcase(os.path.normpath(r["dir"] or ""))
        st = live_norm.get(nd) or r["status"] or ("CLOSED" if r["closed"] else "ACTIVE")
        created = _norm_created(r.get("run_created") or r.get("created") or r.get("first_seen"))
        items.append({
            "key": r["key"], "slug": r["slug"], "repo": r["repo"], "tree": r["tree"],
            "created": created, "kind": r["kind"], "status": st, "index_status": r["status"],
            "dir": r["dir"], "title": r.get("title"), "tasks_total": r.get("tasks_total"),
            "tasks_accepted": r.get("tasks_accepted"), "prefix": slug_prefix(r["slug"]),
            "sprint": r.get("sprint"), "ambiguous": counts[r["slug"]] > 1,
            "live": nd in live_norm, "files": r.get("files"), "bytes": r.get("bytes"),
        })
    items.sort(key=lambda x: x["created"] or "", reverse=True)

    def ok(it: dict) -> bool:
        if kind and it["kind"] != kind:
            return False
        if status and it["status"] != status:
            return False
        if prefix and it["prefix"] != prefix:
            return False
        day = _created_day(it["created"])
        if date_from and (not day or day < date_from):
            return False
        if date_to and (not day or day > date_to):
            return False
        if q:
            needle = q.casefold()
            blob = " ".join(str(it.get(k) or "") for k in ("slug", "title", "repo", "tree", "key", "prefix"))
            if needle not in blob.casefold():
                return False
        return True

    filtered = [it for it in items if ok(it)]
    # prefixes/kinds/statuses from the unfiltered set so the filter widgets stay stable
    pref_n: dict[str, int] = {}
    for it in items:
        pref_n[it["prefix"]] = pref_n.get(it["prefix"], 0) + 1
    prefixes = [{"prefix": k, "n": n} for k, n in sorted(pref_n.items(), key=lambda kv: (-kv[1], kv[0]))]
    kinds = sorted({it["kind"] for it in items if it["kind"]})
    statuses = sorted({it["status"] for it in items if it["status"]})
    return {"items": filtered, "total": len(filtered), "all": len(items),
            "prefixes": prefixes, "kinds": kinds, "statuses": statuses}
