#!/usr/bin/env bash
# Architecture guard for the restored single runtime.
# Usage: scripts/dev/arch_guard.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT/agent"

echo "[1/1] legacy runtime boundary"
PYTHONPATH=src .venv/bin/python - <<'PY'
import ast
from pathlib import Path

src = Path("src")
removed = {
    "harness",
    "api",
    "adapters",
    "ports",
    "jobs",
    "judge",
    "prompts",
    "memory",
    "platform_support",
}
bad = []
for path in src.rglob("*.py"):
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    for node in ast.walk(tree):
        mod = ""
        if isinstance(node, ast.Import):
            mod = node.names[0].name
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
        top = mod.split(".")[0]
        if top in removed:
            bad.append(f"{path}: imports removed package {mod}")
        if top == "agentv3":
            bad.append(f"{path}: imports deleted agentv3")
    if "12356" in text:
        bad.append(f"{path}: hotline literal")

if bad:
    raise SystemExit(f"legacy boundary violation: {bad}")
print("legacy imports: clean; hotline literals: none")
PY

echo "arch guard: PASS"
