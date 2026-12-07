"""CLI/engine registry for orchd: auto-discovery of installed agent CLIs and their models, plus per-engine adapters.

Discovery (`Registry.refresh`) probes each known CLI (path candidates + PATH), asks it for the models it can run right
now (cursor-agent --list-models, ollama /api/tags, opencode models, ...) and caches the result with a timestamp in
data/engine_registry.json. Nothing here spends tokens: probes only list models / print versions.

Adapters (`ADAPTERS[cli]`) describe how to run one headless role: the command (or HTTP call for ollama), read-only vs write
mode, how to parse the output into (text, usage). cursor roles still go through team-feature run_engine.py (compatibility);
everything else (and orchd's own jobs: scouts, extra reviewers) runs through app/orch/engine_job.py with these adapters.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
HOME = Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))
APPDATA = Path(os.environ.get("APPDATA") or HOME / "AppData" / "Roaming")
LOCALAPPDATA = Path(os.environ.get("LOCALAPPDATA") or HOME / "AppData" / "Local")
OLLAMA_URL = os.environ.get("OLLAMA_HOST_URL", "http://127.0.0.1:11434")
ROLES = ("scout", "qa", "designer", "coder", "reviewer", "accepter")
WRITE_ROLES = {"qa", "designer", "coder"}
# CLIs we only report when found in PATH (no adapter yet -> not selectable in schemes)
PATH_ONLY = ["qwen", "goose", "amp", "crush", "copilot", "kilo", "cline", "droid", "kiro-cli", "cn", "plandex", "continue"]
API_KEYS = ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "DEEPSEEK_API_KEY", "OPENROUTER_API_KEY",
            "XAI_API_KEY", "MISTRAL_API_KEY", "GROQ_API_KEY"]


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _env_key(name: str) -> bool:
    """Presence only (never the value): process env, then HKCU\\Environment on Windows."""
    if os.environ.get(name):
        return True
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                return bool(winreg.QueryValueEx(k, name)[0])
        except OSError:
            return False
    return False


def run_cmd(argv: list[str], timeout: float = 30, cwd: str | None = None) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, timeout=timeout, cwd=cwd, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        return p.returncode, (p.stdout or b"").decode("utf-8", "replace") + (p.stderr or b"").decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return 124, f"timeout {timeout}s"
    except OSError as ex:
        return 127, str(ex)


def http_json(url: str, body: dict | None = None, timeout: float = 5) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def launcher(path: str) -> list[str]:
    """argv prefix that runs a CLI file (PowerShell shims need pwsh, .cmd needs cmd /c)."""
    low = path.lower()
    if low.endswith(".ps1"):
        return [shutil.which("pwsh") or shutil.which("powershell") or "pwsh", "-NoProfile", "-File", path]
    if low.endswith((".cmd", ".bat")):
        return ["cmd.exe", "/d", "/s", "/c", path]
    return [path]


def _extra_bin_dirs() -> list[str]:
    """Linux/macOS: places where CLI agents land that a minimal PATH (systemd --user, cron) often lacks."""
    if sys.platform == "win32":
        return []
    dirs = [HOME / ".local" / "bin", HOME / ".npm-global" / "bin", HOME / "bin", HOME / ".claude" / "local",
            HOME / ".bun" / "bin", HOME / ".cargo" / "bin", Path("/usr/local/bin"), Path("/opt/homebrew/bin")]
    try:
        dirs += sorted((HOME / ".nvm" / "versions" / "node").glob("*/bin"), reverse=True)  # npm i -g under nvm
    except OSError:
        pass
    return [str(d) for d in dirs if d.is_dir()]


def which(names: list[str]) -> str | None:
    path = os.pathsep.join([os.environ.get("PATH", ""), *_extra_bin_dirs()])
    for n in names:
        p = shutil.which(n) or shutil.which(n, path=path)
        if p:
            return p
    return None


def first_file(paths: list[Path]) -> str | None:
    for p in paths:
        try:
            if p.is_file():
                return str(p)
        except OSError:
            pass
    return None


def strip_think(text: str) -> str:
    return re.sub(r"(?s)<think>.*?</think>\s*", "", text or "").strip()


def usage_doc(inp=0, out=0, cr=0, cw=0, reasoning=0, known=True, cost=None, source="") -> dict:
    d = {"input_tokens": int(inp or 0), "output_tokens": int(out or 0), "cache_read_tokens": int(cr or 0),
         "cache_write_tokens": int(cw or 0), "reasoning_tokens": int(reasoning or 0), "usage_known": bool(known),
         "usage_source": source}
    if cost is not None:
        d["cost_usd"] = cost
    return d


# ---------------------------------------------------------------------------------------------------------- adapters
class Adapter:
    id = ""
    label = ""
    can_write = True
    usage = "unknown"          # exact | approx | unknown
    tools = True               # can read the workspace itself (False = orchd inlines context into the prompt)
    note = ""

    def locate(self, hint: dict) -> str | None:
        return None

    def version(self, path: str) -> str:
        code, out = run_cmd(launcher(path) + ["--version"], timeout=20)
        line = next((l.strip() for l in out.splitlines() if l.strip()), "")
        return line[:80] if code == 0 else ""

    def models(self, path: str) -> tuple[list[dict], str, str]:
        """-> (models, source, error)"""
        return [], "none", ""

    def auth(self, path: str) -> dict | None:
        """-> {"ok": bool, "method": str, "note": str} when the CLI can tell; None = not checked."""
        return None

    def command(self, path: str, model: str, prompt: str, workspace: str, write: bool) -> list[str]:
        raise NotImplementedError

    def generate(self, model: str, prompt: str, timeout: float = 1800) -> tuple[str, dict, dict]:
        """Direct API call for adapters without tools (tools = False)."""
        raise NotImplementedError

    def parse(self, stdout: bytes, stderr: bytes) -> tuple[str, dict, dict]:
        """-> (text, usage, meta{success, session_id, ...})"""
        t = stdout.decode("utf-8", "replace")
        return t, usage_doc(known=False, source="нет данных"), {"success": True}


class CursorAdapter(Adapter):
    id, label, usage = "cursor", "Cursor Agent (cursor-agent)", "exact"
    note = "роли через team-feature run_engine.py --usage (stream-json); свои задания orchd — тем же stream-json"

    def locate(self, hint):
        # LOCALAPPDATA first: the official install (logged in); hint (team-feature engines.json) and the old HOME/tools copy are fallbacks
        cands = [LOCALAPPDATA / "cursor-agent" / "cursor-agent.ps1"]
        cands += [Path(hint["cursor_agent"])] if hint.get("cursor_agent") else []
        cands += [HOME / "tools" / "cursor-local" / "cursor-agent" / "cursor-agent.ps1", HOME / ".local" / "bin" / "cursor-agent"]
        return first_file(cands) or which(["cursor-agent", "cursor-agent.ps1", "cursor-agent.cmd"])

    def models(self, path):
        code, out = run_cmd(launcher(path) + ["--list-models"], timeout=90)
        ms = []
        for line in out.splitlines():
            m = re.match(r"^\s*([A-Za-z0-9][\w.\-]*)\s+-\s+(.+?)\s*$", line)
            if m:
                lab = re.sub(r"[^\w\s().,/+\-]", "", m.group(2)).strip()  # drop zero-width/mojibake tails
                ms.append({"id": m.group(1), "label": re.sub(r"\s*\((current|default)\)", "", lab).strip()})
        return ms, "cli: --list-models", ("" if ms else (out.strip()[-300:] or f"exit {code}"))

    def command(self, path, model, prompt, workspace, write):
        return launcher(path) + ["-p", "--trust", "--workspace", workspace, "--model", model, "--output-format", "stream-json"] \
            + (["--force"] if write else ["--mode", "ask"]) + [prompt]

    def parse(self, stdout, stderr):
        text, meta = parse_cursor_stream(stdout)
        u = meta.get("usage_raw") or {}
        g = lambda *ks: next((int(u[k]) for k in ks if isinstance(u.get(k), (int, float))), 0)  # noqa: E731
        usage = usage_doc(g("inputTokens", "input_tokens"), g("outputTokens", "output_tokens"),
                          g("cacheReadTokens", "cache_read_tokens"), g("cacheWriteTokens", "cache_write_tokens"),
                          g("reasoningTokens", "reasoning_tokens"), known=bool(u), source="cursor-agent stream-json")
        return text, usage, meta


def parse_cursor_stream(raw: bytes) -> tuple[str, dict]:
    """Same semantics as team-feature run_engine.parse_stream (kept local so orchd works without importing it)."""
    passthrough, le, result, init, tools = [], "", None, None, 0
    for line in raw.decode("utf-8", "replace").splitlines():
        s = line.strip()
        if not s:
            continue
        ev = None
        if s.startswith("{"):
            try:
                ev = json.loads(s)
            except ValueError:
                ev = None
        if not isinstance(ev, dict) or "type" not in ev:
            passthrough.append(line + "\n")
            continue
        t, sub = ev.get("type"), ev.get("subtype")
        if t == "assistant":
            for c in (ev.get("message") or {}).get("content") or []:
                if isinstance(c, dict) and c.get("type") == "text":
                    le += c.get("text") or ""
        elif t == "tool_call" and sub == "started":
            tools += 1
            le = ""
        elif t == "result":
            result = ev
        elif t == "system" and sub == "init":
            init = ev
    r = result or {}
    ok = bool(result) and r.get("subtype") == "success" and not r.get("is_error")
    text = "".join(passthrough) + (le + "\n" if ok else "")
    return text, {"success": ok, "session_id": (result or {}).get("session_id") or (init or {}).get("session_id"), "request_id": (result or {}).get("request_id"),
                  "usage_raw": (result or {}).get("usage"), "tool_calls": tools}


class ClaudeAdapter(Adapter):
    id, label, usage = "claude", "Claude Code (claude)", "exact"
    ALIASES = [("sonnet", "Sonnet (последняя)"), ("opus", "Opus (последняя)"), ("haiku", "Haiku (последняя)"),
               ("opusplan", "Opus в plan, Sonnet в работе"), ("sonnet[1m]", "Sonnet 1M контекст")]

    FAMILIES = ("opus", "sonnet", "haiku")

    def __init__(self, prices_path: Path | None = None):
        self.prices_path = prices_path

    @staticmethod
    def desktop_bundled() -> str | None:
        """Claude Code bundled with the Claude Desktop app (MSIX):
        %LOCALAPPDATA%/Claude-Data/<pkg>/claude-code/<version>/<hash>/claude.exe — newest version wins."""
        best: tuple[tuple[int, ...], float, str] | None = None
        for exe in LOCALAPPDATA.glob("Claude-Data/*/claude-code/*/*/claude.exe"):
            try:
                ver = tuple(int(x) for x in re.findall(r"\d+", exe.parent.parent.name)[:4])
                key = (ver, exe.stat().st_mtime, str(exe))
            except (OSError, ValueError):
                continue
            if best is None or key > best:
                best = key
        return best[2] if best else None

    def locate(self, hint):
        p = which(["claude", "claude.exe", "claude.cmd"]) or first_file([
            HOME / ".local" / "bin" / "claude.exe", HOME / ".local" / "bin" / "claude", HOME / ".claude" / "local" / "claude.exe",
            HOME / ".claude" / "local" / "claude", APPDATA / "npm" / "claude.cmd", LOCALAPPDATA / "Programs" / "claude" / "claude.exe"]) \
            or self.desktop_bundled()
        if p:
            return p
        if sys.platform == "win32" and shutil.which("wsl.exe"):  # Claude Code installed inside a WSL distro
            code, out = run_cmd(["wsl.exe", "-l", "-q"], timeout=10)
            distros = [d.strip().replace("\x00", "") for d in out.replace("\x00", "").splitlines() if d.strip()]
            for d in distros:
                if d.lower().startswith("docker"):
                    continue
                c2, o2 = run_cmd(["wsl.exe", "-d", d, "--", "bash", "-lc", "command -v claude"], timeout=15)
                if c2 == 0 and o2.strip():
                    return f"wsl:{d}:{o2.strip().splitlines()[-1]}"
        return None

    def _argv(self, path):
        if path.startswith("wsl:"):
            _, d, p = path.split(":", 2)
            return ["wsl.exe", "-d", d, "--", p]
        return launcher(path)

    def version(self, path):
        code, out = run_cmd(self._argv(path) + ["--version"], timeout=20)
        return out.strip().splitlines()[0][:80] if code == 0 and out.strip() else ""

    def priced_ids(self) -> list[str]:
        """Full Claude model ids known to prices.json (claude-<family>-<major>[-<minor>]), newest first per family."""
        try:
            keys = json.loads(Path(self.prices_path).read_text(encoding="utf-8-sig")).get("models", {}).keys() if self.prices_path else []
        except (OSError, ValueError):
            keys = []
        out = []
        for k in keys:
            m = re.fullmatch(r"claude-(opus|sonnet|haiku)-(\d+)(?:-(\d+))?", k)
            if m:
                out.append((m.group(1), int(m.group(2)), int(m.group(3) or 0), k))
        return [k for *_, k in sorted(out, key=lambda x: (self.FAMILIES.index(x[0]), -x[1], -x[2]))]

    def models(self, path):
        full = self.priced_ids()
        latest = {}
        for k in full:
            fam = k.split("-")[1]
            latest.setdefault(fam, k)
        ms = []
        for a, l in self.ALIASES:
            fam = re.match(r"opus|sonnet|haiku", a)
            pa = latest.get(fam.group(0)) if fam else None
            if a == "opusplan":
                pa = latest.get("opus")
            ms.append({"id": a, "label": l + (f" ≈ {pa}" if pa else ""), **({"price_as": pa} if pa else {})})
        ms += [{"id": k, "label": "полный id (из prices.json)"} for k in full]
        return ms, "алиасы Claude Code + полные id из prices.json", ""

    def auth(self, path):
        code, out = run_cmd(self._argv(path) + ["auth", "status"], timeout=20)
        try:
            d = json.loads(out[out.find("{"):]) if "{" in out else {}
        except ValueError:
            d = {}
        if not d:
            return {"ok": None, "method": "", "note": "claude auth status не ответил"}
        ok = bool(d.get("loggedIn"))
        return {"ok": ok, "method": d.get("authMethod") or "", "expires": d.get("loginExpiresAt"),
                "note": "" if ok else "не выполнен вход: один раз запусти claude в терминале и войди (/login)"}

    def command(self, path, model, prompt, workspace, write):
        return self._argv(path) + ["-p", "--model", model, "--output-format", "json", "--permission-mode",
                                   "acceptEdits" if write else "plan", prompt]

    def parse(self, stdout, stderr):
        s = stdout.decode("utf-8", "replace").strip()
        try:
            d = json.loads(s[s.find("{"):]) if "{" in s else {}
        except ValueError:
            d = {}
        u = d.get("usage") or {}
        usage = usage_doc(u.get("input_tokens"), u.get("output_tokens"), u.get("cache_read_input_tokens"),
                          u.get("cache_creation_input_tokens"), known=bool(u), cost=d.get("total_cost_usd"), source="claude --output-format json")
        ok = bool(d) and not d.get("is_error") and d.get("subtype", "success") == "success"
        return (d.get("result") or s) + "\n", usage, {"success": ok, "session_id": d.get("session_id")}


class OllamaAdapter(Adapter):
    id, label, usage, can_write, tools = "ollama", "Ollama (локальные модели)", "exact", False, False
    note = "без инструментов: только read-only роли; orchd сам кладёт в промпт файлы/diff; usage = prompt_eval_count/eval_count"

    def locate(self, hint):
        return which(["ollama", "ollama.exe"]) or first_file([LOCALAPPDATA / "Programs" / "Ollama" / "ollama.exe"]) or \
            (OLLAMA_URL if self._api_up() else None)

    def _api_up(self) -> bool:
        try:
            http_json(OLLAMA_URL + "/api/version", timeout=2)
            return True
        except Exception:  # noqa: BLE001
            return False

    def version(self, path):
        try:
            return "ollama " + http_json(OLLAMA_URL + "/api/version", timeout=3).get("version", "")
        except Exception:  # noqa: BLE001
            return super().version(path) if not path.startswith("http") else ""

    def models(self, path):
        try:
            d = http_json(OLLAMA_URL + "/api/tags", timeout=5)
            ms = [{"id": m["name"], "label": " ".join(x for x in [(m.get("details") or {}).get("parameter_size"),
                                                                (m.get("details") or {}).get("quantization_level")] if x),
                   "local": True, "size": m.get("size"), "caps": m.get("capabilities") or []} for m in d.get("models", [])]
            return ms, "api: 127.0.0.1:11434/api/tags", ""
        except Exception as ex:  # noqa: BLE001
            if path.startswith("http"):
                return [], "none", f"API недоступно: {ex}"
            code, out = run_cmd(launcher(path) + ["list"], timeout=20)
            ms = [{"id": l.split()[0], "label": "", "local": True} for l in out.splitlines()[1:] if l.strip()]
            return ms, "cli: ollama list", ("" if code == 0 else out[-300:])

    def generate(self, model: str, prompt: str, timeout: float = 1800) -> tuple[str, dict, dict]:
        body = {"model": model, "prompt": prompt, "stream": False, "think": False, "options": {"num_ctx": 16384}}
        try:
            d = http_json(OLLAMA_URL + "/api/generate", body, timeout=timeout)
        except urllib.error.HTTPError as ex:  # older servers reject "think"
            if ex.code != 400:
                raise
            body.pop("think")
            d = http_json(OLLAMA_URL + "/api/generate", body, timeout=timeout)
        usage = usage_doc(d.get("prompt_eval_count"), d.get("eval_count"), known=True, cost=0.0, source="ollama /api/generate")
        return strip_think(d.get("response", "")) + "\n", usage, {"success": bool(d.get("done")), "duration_ms": (d.get("total_duration") or 0) // 1_000_000}


class AiderAdapter(Adapter):
    id, label, usage = "aider", "Aider", "approx"
    note = "модели — алиасы aider + ollama_chat/* + провайдеры с ключами в env; usage из строки «Tokens: … sent, … received»"
    ALIASES = {"ANTHROPIC_API_KEY": ["sonnet", "opus", "haiku"], "OPENAI_API_KEY": ["4o", "4.1", "o3-mini"],
               "DEEPSEEK_API_KEY": ["deepseek"], "GEMINI_API_KEY": ["flash", "gemini"], "OPENROUTER_API_KEY": ["openrouter/auto"],
               "XAI_API_KEY": ["grok3"]}

    def locate(self, hint):
        return which(["aider", "aider.exe"]) or first_file([HOME / ".local" / "bin" / "aider.exe"])

    def models(self, path):
        ms = []
        for key, al in self.ALIASES.items():
            if _env_key(key):
                ms += [{"id": a, "label": f"алиас ({key.split('_')[0].lower()})"} for a in al]
        try:
            for m in http_json(OLLAMA_URL + "/api/tags", timeout=3).get("models", []):
                ms.append({"id": "ollama_chat/" + m["name"], "label": "локальная через ollama", "local": True})
        except Exception:  # noqa: BLE001
            pass
        return ms, "алиасы + ollama + ключи провайдеров в env", ""

    def command(self, path, model, prompt, workspace, write):
        argv = launcher(path) + ["--model", model, "--yes-always", "--no-auto-commits", "--no-dirty-commits", "--no-pretty", "--no-stream",
                                 "--no-show-model-warnings", "--no-check-update", "--analytics-disable", "--message", prompt]
        return argv + ([] if write else ["--chat-mode", "ask"])

    def parse(self, stdout, stderr):
        t = stdout.decode("utf-8", "replace")
        sent = recv = 0
        found = False
        for m in re.finditer(r"Tokens:\s*([\d.,]+)(k?)\s*sent,\s*([\d.,]+)(k?)\s*received", t):
            found = True
            f = lambda n, k: float(n.replace(",", "")) * (1000 if k else 1)  # noqa: E731
            sent += f(m.group(1), m.group(2))
            recv += f(m.group(3), m.group(4))
        return t, usage_doc(sent, recv, known=found, source="aider stdout (≈)"), {"success": True}


class OpenCodeAdapter(Adapter):
    id, label, usage = "opencode", "opencode", "exact"
    note = "opencode run --format json; read-only = агент plan"

    def locate(self, hint):
        return which(["opencode", "opencode.cmd", "opencode.ps1"]) or first_file([APPDATA / "npm" / "opencode.cmd"])

    def models(self, path):
        code, out = run_cmd(launcher(path) + ["models"], timeout=60)
        ms = [{"id": l.strip(), "label": "бесплатная" if l.strip().endswith("-free") else ("локальная" if l.startswith("ollama/") else ""),
               "local": l.startswith("ollama/")} for l in out.splitlines() if re.match(r"^[\w.\-]+/[\w.:\-]+$", l.strip())]
        return ms, "cli: opencode models", ("" if ms else out.strip()[-300:])

    def command(self, path, model, prompt, workspace, write):
        return launcher(path) + ["run", "--model", model, "--format", "json"] + ([] if write else ["--agent", "plan"]) + [prompt]

    def parse(self, stdout, stderr):
        texts, inp, out, cr, cw, rs, cost, seen = [], 0, 0, 0, 0, 0, 0.0, False
        for line in stdout.decode("utf-8", "replace").splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            part = ev.get("part") or {}
            if part.get("type") == "text" and part.get("text"):
                texts.append(part["text"])
            tok = part.get("tokens") or ev.get("tokens")
            if isinstance(tok, dict):
                seen = True
                inp += int(tok.get("input") or 0)
                out += int(tok.get("output") or 0)
                rs += int(tok.get("reasoning") or 0)
                c = tok.get("cache") or {}
                cr += int(c.get("read") or 0)
                cw += int(c.get("write") or 0)
                cost += float(part.get("cost") or 0)
        return "\n".join(texts) + "\n", usage_doc(inp, out, cr, cw, rs, known=seen, cost=cost if seen else None,
                                                  source="opencode --format json"), {"success": bool(texts)}


class CodexAdapter(Adapter):
    id, label, usage = "codex", "OpenAI Codex CLI", "exact"
    MODELS = ["gpt-5-codex", "gpt-5", "gpt-5-mini", "o4-mini"]

    def locate(self, hint):
        return which(["codex", "codex.cmd", "codex.exe"]) or first_file([APPDATA / "npm" / "codex.cmd"])

    def models(self, path):
        return [{"id": m, "label": "известная модель"} for m in self.MODELS], "список адаптера (codex не умеет перечислять)", ""

    def command(self, path, model, prompt, workspace, write):
        return launcher(path) + ["exec", "--json", "-m", model, "-C", workspace, "-s", "workspace-write" if write else "read-only",
                                 "--skip-git-repo-check", prompt]

    def parse(self, stdout, stderr):
        texts, u = [], {}
        for line in stdout.decode("utf-8", "replace").splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            item = ev.get("item") or ev.get("msg") or {}
            if item.get("type") in ("agent_message", "assistant_message") and item.get("text"):
                texts.append(item["text"])
            if isinstance(ev.get("usage"), dict):
                u = ev["usage"]
        return "\n".join(texts[-1:]) + "\n", usage_doc(u.get("input_tokens"), u.get("output_tokens"), u.get("cached_input_tokens"),
                                                       known=bool(u), source="codex exec --json"), {"success": bool(texts)}


class GeminiAdapter(Adapter):
    id, label, usage = "gemini", "Gemini CLI", "exact"
    MODELS = ["gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.5-flash-lite"]

    def locate(self, hint):
        return which(["gemini", "gemini.cmd"]) or first_file([APPDATA / "npm" / "gemini.cmd"])

    def models(self, path):
        return [{"id": m, "label": "известная модель"} for m in self.MODELS], "список адаптера (gemini не умеет перечислять)", ""

    def command(self, path, model, prompt, workspace, write):
        return launcher(path) + ["-m", model, "--output-format", "json"] + (["--yolo"] if write else []) + ["-p", prompt]

    def parse(self, stdout, stderr):
        s = stdout.decode("utf-8", "replace")
        try:
            d = json.loads(s[s.find("{"):])
        except ValueError:
            return s, usage_doc(known=False), {"success": bool(s.strip())}
        inp = out = cr = 0
        for m in ((d.get("stats") or {}).get("models") or {}).values():
            t = m.get("tokens") or {}
            inp += int(t.get("prompt") or 0)
            out += int(t.get("candidates") or 0)
            cr += int(t.get("cached") or 0)
        return (d.get("response") or "") + "\n", usage_doc(inp, out, cr, known=bool(inp or out), source="gemini --output-format json"), \
            {"success": "error" not in d}


ADAPTERS: dict[str, Adapter] = {a.id: a for a in (CursorAdapter(), ClaudeAdapter(), OllamaAdapter(), AiderAdapter(), OpenCodeAdapter(),
                                                    CodexAdapter(), GeminiAdapter())}


# ---------------------------------------------------------------------------------------------------------- registry
# Model tiers. Schemes say "@smart"/"@fast" (or leave the model empty = the role's tier); the concrete model lives here only.
# Evidence (94 team-feature runs, 2026-10-27…11-20): coders/accepter ran on composer-2.5 throughout; reviewer moved from
# cursor-grok-4.5-high (10 BLOCKERS / 92 reviews) to grok-4.7-medium (68 / 119) on 2026-10-30; QA ran on cursor-grok-4.5-high.
TIERS = ("smart", "fast")
SEED_DEFAULTS: dict = {
    "version": 2,
    "tiers": {"smart": {"cli": "cursor", "model": "grok-4.7-medium"},
              "fast": {"cli": "cursor", "model": "composer-2.5"}},
    "roles": {"qa": "smart", "designer": "smart", "reviewer": "smart", "coder": "fast", "accepter": "fast", "scout": "fast"},
    "per_cli": {"claude": {"*": "sonnet"}},
}


class Registry:
    """Discovered engines cache (data/engine_registry.json) + per-CLI default models (data/engine_defaults.json)."""

    def __init__(self, data_dir: Path, hint: dict | None = None, log: Callable[[str], None] | None = None,
                 adapters: dict[str, Adapter] | None = None, seed_from: Path | None = None):
        self.path = Path(data_dir) / "engine_registry.json"
        self.ppath = Path(data_dir) / "engine_paths.json"  # optional manual overrides {"claude": "C:\\...\\claude.exe"}
        self.dpath = Path(data_dir) / "engine_defaults.json"
        self.hint = hint or {}
        self.log = log or (lambda m: None)
        self.adapters = adapters or ADAPTERS
        self.lock = threading.Lock()
        self.refreshing = False
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {"ts": None, "engines": []}
        try:
            raw = json.loads(self.dpath.read_text(encoding="utf-8"))
            self.defaults = self.normalize(raw)
            if self.defaults != raw:
                self._write(self.dpath, self.defaults)
        except (OSError, ValueError):
            self.defaults = self._seed(seed_from)

    def _seed(self, engines_json: Path | None = None) -> dict:
        """First start: built-in tiers (team-feature engines.json is no longer consulted for model choice)."""
        d = json.loads(json.dumps(SEED_DEFAULTS))
        self._write(self.dpath, d)
        return d

    @staticmethod
    def normalize(d: dict) -> dict:
        """Old format {cli: {role|*: model}} -> v2 {tiers, roles, per_cli}; v2 is cleaned (unknown keys/roles dropped)."""
        base = json.loads(json.dumps(SEED_DEFAULTS))
        if d.get("version") == 2:
            tiers = {t: {"cli": str((d.get("tiers") or {}).get(t, {}).get("cli") or base["tiers"][t]["cli"]),
                         "model": str((d.get("tiers") or {}).get(t, {}).get("model") or base["tiers"][t]["model"])} for t in TIERS}
            roles = {r: v for r, v in (d.get("roles") or {}).items() if r in ROLES and v in TIERS}
            per = {c: {k: v for k, v in (m or {}).items() if (k == "*" or k in ROLES) and v} for c, m in (d.get("per_cli") or {}).items()}
            return {"version": 2, "tiers": tiers, "roles": {**base["roles"], **roles}, "per_cli": {c: m for c, m in per.items() if m}}
        per = {c: {k: v for k, v in (m or {}).items() if (k == "*" or k in ROLES) and v} for c, m in d.items() if isinstance(m, dict)}
        per.pop("cursor", None)  # cursor roles are expressed by the tiers now
        base["per_cli"] = {**base["per_cli"], **{c: m for c, m in per.items() if m}}
        return base

    def tier(self, name: str) -> dict:
        return (self.defaults.get("tiers") or {}).get(name) or SEED_DEFAULTS["tiers"].get(name) or {}

    def role_tier(self, role: str) -> str:
        return (self.defaults.get("roles") or {}).get(role) or ("smart" if role in ("qa", "reviewer") else "fast")

    def effective(self, cli: str) -> dict:
        """Per-role default models of one CLI as the UI shows them ("*" = fallback)."""
        out = {}
        for r in ("*",) + ROLES:
            m = self.default_model(cli, r)
            if m:
                out[r] = m
        return out

    @staticmethod
    def _write(p: Path, d: dict) -> None:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)

    # --- discovery
    def probe(self, a: Adapter) -> dict:
        t0 = time.time()
        e = {"id": a.id, "label": a.label, "adapter": True, "can_write": a.can_write, "tools": a.tools, "usage": a.usage, "note": a.note,
             "found": False, "path": None, "version": "", "models": [], "models_source": "", "models_error": "", "checked": utcnow()}
        try:
            p = None
            try:
                ov = json.loads(self.ppath.read_text(encoding="utf-8-sig")).get(a.id)
            except (OSError, ValueError, AttributeError):
                ov = None
            if ov and Path(ov).is_file():
                p, e["path_source"] = str(ov), "engine_paths.json"
            else:
                p = a.locate(self.hint)
            if p:
                e.update(found=True, path=p)
                e["version"] = a.version(p)
                ms, src, err = a.models(p)
                e.update(models=ms, models_source=src, models_error=err)
                au = a.auth(p)
                if au is not None:
                    e["auth"] = au
        except Exception as ex:  # noqa: BLE001
            e["models_error"] = f"probe failed: {ex!r}"[:300]
        e["probe_ms"] = int((time.time() - t0) * 1000)
        return e

    def refresh(self) -> dict:
        with self.lock:
            if self.refreshing:
                return self.data
            self.refreshing = True
        try:
            with ThreadPoolExecutor(max_workers=8) as ex:
                engines = list(ex.map(self.probe, self.adapters.values()))
            known = {n for a in self.adapters.values() for n in (a.id,)}
            for n in PATH_ONLY:
                p = shutil.which(n)
                if p and n not in known:
                    engines.append({"id": n, "label": n, "adapter": False, "found": True, "path": p, "models": [], "can_write": False,
                                    "usage": "unknown", "note": "найден в PATH, адаптера нет — в схемах недоступен", "checked": utcnow()})
            prev = {e["id"]: e for e in self.data.get("engines", [])}
            for e in engines:  # keep last smoke-test result
                if prev.get(e["id"], {}).get("test"):
                    e["test"] = prev[e["id"]]["test"]
            self.data = {"ts": utcnow(), "engines": engines}
            self._write(self.path, self.data)
            self.log("engines: " + ", ".join(f"{e['id']}={len(e['models'])}" for e in engines if e.get("found")))
            return self.data
        finally:
            self.refreshing = False

    def refresh_async(self) -> None:
        threading.Thread(target=self.refresh, daemon=True, name="engine-discovery").start()

    # --- queries
    def engine(self, cli: str) -> dict | None:
        return next((e for e in self.data.get("engines", []) if e["id"] == cli), None)

    def has_model(self, cli: str, model: str) -> bool | None:
        e = self.engine(cli)
        if not e or not e.get("found"):
            return False
        ids = {m["id"] for m in e.get("models") or []}
        if not ids:
            return None  # unknown list: accept
        if cli == "claude" and (model.startswith("claude-") or model in ids):
            return True
        return model in ids

    def default_model(self, cli: str, role: str) -> str | None:
        t = self.tier(self.role_tier(role) if role in ROLES else "fast")
        if t.get("cli") == cli and t.get("model"):
            return t["model"]
        d = (self.defaults.get("per_cli") or {}).get(cli) or {}
        m = d.get(role) or d.get("*")
        if m:
            return m
        e = self.engine(cli) or {}
        return (e.get("models") or [{}])[0].get("id")

    def set_tiers(self, tiers: dict | None = None, roles: dict | None = None) -> dict:
        d = json.loads(json.dumps(self.defaults))
        for t, v in (tiers or {}).items():
            if t not in TIERS:
                raise ValueError(f"нет уровня {t}")
            cli, model = str(v.get("cli") or "cursor"), str(v.get("model") or "").strip()
            if cli not in self.adapters or not model:
                raise ValueError(f"{t}: нужен CLI из списка и модель")
            d["tiers"][t] = {"cli": cli, "model": model}
        for r, t in (roles or {}).items():
            if r not in ROLES or t not in TIERS:
                raise ValueError(f"роль {r} → {t}: недопустимо")
            d["roles"][r] = t
        self.defaults = self.normalize(d)
        self._write(self.dpath, self.defaults)
        return self.defaults

    def set_defaults(self, cli: str, values: dict) -> dict:
        if cli not in self.adapters:
            raise ValueError(f"нет адаптера {cli}")
        clean = {k: (str(v).strip() or None) for k, v in values.items() if k in ("*",) + ROLES}
        per = self.defaults.setdefault("per_cli", {})
        cur = dict(per.get(cli) or {})
        for k, v in clean.items():
            if v:
                cur[k] = v
            else:
                cur.pop(k, None)
        if cur:
            per[cli] = cur
        else:
            per.pop(cli, None)
        self._write(self.dpath, self.defaults)
        return self.defaults

    def record_test(self, cli: str, result: dict) -> None:
        for e in self.data.get("engines", []):
            if e["id"] == cli:
                e["test"] = result
        self._write(self.path, self.data)

    def resolve(self, stage: dict | None, role: str) -> tuple[str, str | None]:
        stage = stage or {}
        cli = stage.get("cli") or "cursor"
        model = stage.get("model")
        if isinstance(model, str) and model.startswith("@"):  # tier reference: the tier decides CLI and model
            t = self.tier(model[1:])
            if t:
                return t.get("cli") or cli, t.get("model")
            return cli, None
        return cli, model or self.default_model(cli, role)

    def check_stage(self, where: str, stage: dict | None, role: str) -> list[str]:
        """Warnings (not errors): the scheme may reference a CLI/model that is not installed right now."""
        stage = stage or {}
        cli, model = self.resolve(stage, role)
        w = []
        sm = stage.get("model")
        if isinstance(sm, str) and sm.startswith("@") and sm[1:] not in TIERS:
            return [f"{where}: неизвестный уровень «{sm}» (есть @smart, @fast)"]
        a = self.adapters.get(cli)
        if a is None:
            return [f"{where}: CLI «{cli}» не поддерживается (нет адаптера)"]
        e = self.engine(cli)
        if not e or not e.get("found"):
            w.append(f"{where}: CLI «{cli}» сейчас не найден на этом компьютере")
        elif model and self.has_model(cli, model) is False:
            w.append(f"{where}: модели «{model}» нет в списке {cli} (обнови список на странице «Движки»)")
        if not model:
            w.append(f"{where}: не задана модель и нет модели по умолчанию для {cli}")
        if role in WRITE_ROLES and not a.can_write:
            w.append(f"{where}: {cli} не умеет править файлы — для роли {role} не подойдёт")
        return w
