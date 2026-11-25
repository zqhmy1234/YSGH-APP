"""Summarize a mutmut run from its .meta file.

Usage:
    backend/.venv312/bin/python research/mutation_testing/summarize.py \
        research/mutation_testing/mutmut-run/mutants/app/domain/search/rrf.py.meta

The script is intentionally dependency-free (stdlib only) so it can be used
from any Python 3.11+ interpreter, independent of the backend venv.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

# Mirrors mutmut.stats.status_by_exit_code (mutmut 3.8.1).
STATUS_BY_EXIT_CODE: dict[int | None, str] = {
    None: "not_checked",
    0: "survived",
    1: "killed",
    2: "interrupted",
    3: "killed",
    5: "no_tests",
    33: "no_tests",
    34: "skipped",
    35: "suspicious",
    36: "timeout",
    37: "caught_by_type_check",
    -24: "timeout",
    24: "timeout",
    152: "timeout",
    255: "timeout",
    -11: "segfault",
    -9: "segfault",
}


def load_statuses(meta_path: Path) -> dict[str, str]:
    """Return mutant-name -> human readable status."""
    data: dict[str, Any] = json.loads(meta_path.read_text(encoding="utf-8"))
    raw: dict[str, int | None] = data["exit_code_by_key"]
    return {name: STATUS_BY_EXIT_CODE.get(code, "suspicious") for name, code in raw.items()}


def main() -> None:
    """Print counts, score and the list of surviving mutants."""
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} <path-to-*-mutmut-meta-or-rrf.py.meta>")
    meta_path = Path(sys.argv[1])
    if not meta_path.is_file():
        raise SystemExit(f"meta file not found: {meta_path}")

    statuses = load_statuses(meta_path)
    counts = Counter(statuses.values())
    killed = counts["killed"]
    survived = counts["survived"]
    decided = killed + survived
    score = killed / decided if decided else 0.0

    print(f"mutants: {len(statuses)}")
    for status in ("killed", "survived", "suspicious", "timeout", "not_checked"):
        print(f"  {status}: {counts[status]}")
    print(f"mutation score: {score:.4f} ({score:.2%}) = {killed}/({killed}+{survived})")

    undecided = [name for name, status in statuses.items() if status in ("survived", "suspicious", "timeout")]
    if undecided:
        print("\nneeds analysis:")
        for name in undecided:
            print(f"  {statuses[name]}\t{name}")


if __name__ == "__main__":
    main()
