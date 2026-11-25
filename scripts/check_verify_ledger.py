#!/usr/bin/env python3
"""VERIFY 239 项四态台账一致性门禁（功能清单第 27 项 B）。

背景：feature_list.json 把 VERIFY 标 status=completed，但权威台账
（26_C-6_239项测试四态台账）实际是「已过 5 / 未过 1 / 未执行 221 / 不适用 12」。
为防"把未执行偷改成已过"或"报告冒称全绿"，本脚本把台账四态与
机器快照对拍，任何漂移即阻断。

用法：python scripts/check_verify_ledger.py
退出码：0=一致 / 1=漂移 / 2=文件缺失
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "docs/parallel-dev-收尾/26_C-6_239项测试四态台账_20261023.md"
SNAPSHOT = ROOT / "docs/evidence/verify-239-four-state-snapshot.json"
STATES = ("已过", "未过", "未执行", "不适用")


def parse_ledger(text: str) -> dict[str, str]:
    rows = re.findall(
        r"^\| ([A-Z]+-\d{3}) \|[^|]*\|[^|]*\|[^|]*\|[^|]*\| "
        r"(已过|未过|未执行|不适用) \|",
        text,
        re.M,
    )
    return dict(rows)


def main() -> int:
    if not LEDGER.exists() or not SNAPSHOT.exists():
        print(f"[ERROR] 文件缺失：ledger={LEDGER.exists()} snapshot={SNAPSHOT.exists()}", file=sys.stderr)
        return 2
    current = parse_ledger(LEDGER.read_text(encoding="utf-8"))
    snap = json.loads(SNAPSHOT.read_text(encoding="utf-8"))

    problems: list[str] = []
    counts = Counter(current.values())
    if len(current) != snap["total"]:
        problems.append(f"总项数漂移：快照 {snap['total']} → 当前 {len(current)}")
    for state in STATES:
        if counts.get(state, 0) != snap["counts"].get(state, 0):
            problems.append(f"{state} 数漂移：快照 {snap['counts'].get(state, 0)} → 当前 {counts.get(state, 0)}")
    # 已过项 id 必须完全一致（这是最容易被偷改的字段）
    now_passed = sorted(k for k, v in current.items() if v == "已过")
    if now_passed != sorted(snap["passed_ids"]):
        problems.append(f"已过项 id 漂移：{snap['passed_ids']} → {now_passed}")

    if problems:
        for p in problems:
            print(f"[FAIL] {p}")
        print("台账四态发生变化——若为真实进展，请同步更新 snapshot 并附证据。", file=sys.stderr)
        return 1

    print(f"[OK] VERIFY 台账一致：{len(current)} 项，四态 {dict(counts)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
