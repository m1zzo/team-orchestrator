"""Create/refresh the scratch git repo for the orchd E2E (only under <repo>/scratch)."""
import subprocess
from pathlib import Path

R = Path(__file__).resolve().parent.parent / "scratch" / "e2e"
assert str(R).lower().startswith(r"g:\team-orchestrator\scratch")
R.mkdir(parents=True, exist_ok=True)
git = lambda *a: subprocess.run(["git", "-C", str(R), *a], check=True, capture_output=True, text=True).stdout  # noqa: E731
if not (R / ".git").exists():
    subprocess.run(["git", "init", "-q", "-b", "main", str(R)], check=True)
    (R / "calc.py").write_text('def add(a, b):\n    return a + b\n', encoding="utf-8")
    (R / "ops.py").write_text('def neg(a):\n    return -a\n', encoding="utf-8")
    (R / "README.md").write_text("# scratch repo for team-orch E2E\n", encoding="utf-8")
if not (R / "mathlib").exists():
    (R / "mathlib").mkdir()
    (R / "mathlib" / "__init__.py").write_text("", encoding="utf-8")
    (R / "mathlib" / "calc.py").write_text('"""Tiny math helpers."""\n\n\ndef add(a, b):\n    return a + b\n', encoding="utf-8")
    (R / "docs").mkdir(exist_ok=True)
    (R / "docs" / "usage.md").write_text("# Usage\n\n`from mathlib.calc import add`\n", encoding="utf-8")
(R / ".gitignore").write_text("__pycache__/\n.cursor/\n", encoding="utf-8")
git("checkout", "--", ".")  # drop leftovers of earlier E2E runs (scratch only)
git("add", "-A")
if git("status", "--porcelain").strip():
    git("-c", "user.name=orch-e2e", "-c", "user.email=orch-e2e@localhost", "commit", "-q", "-m", "scratch: mathlib + docs areas")
print(git("log", "--oneline", "-3"))
