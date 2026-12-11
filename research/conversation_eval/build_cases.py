"""从一次真实对话生成 `data/cases.jsonl`（可复跑、不依赖 /tmp）。

为什么要改（台账 D-009）
------------------------
原版只认 `/tmp/e2e_msgs_final.json` 和 `/tmp/e2e-report.json` 两个运行产物。
换台机器、换次运行、清一次临时目录，用例就重建不出来——"能读 cases.jsonl"
不等于"能重建 cases.jsonl"，这是审计点过的夸大。

现在的取数顺序
--------------
1. `--transcript A --report B`：显式给文件；
2. `--user <uuid>`：直接查库导出（经 docker exec，需本机有 `yishu-v3-postgres`），
   顺手把导出写进 `data/raw/<uuid8>-<日期>/`，下次不用再连库；
3. 都没有：自动找 `data/raw/` 下最新一份 `messages.json` + `report.json`。

工具返回原文
------------
`data/raw/<...>/tool_payloads.json` 存在时（由 `verify_tools.py --record` 录制），
会并进每条 case 的 `tool_payloads`，让 L1 的结构契约检查在**回放**时也能跑
（台账 D-021：原来只有在线模式查得到）。

用法
----
    python research/conversation_eval/build_cases.py
    python research/conversation_eval/build_cases.py --transcript a.json --report b.json
    python research/conversation_eval/build_cases.py --user 1a438ba3-2b8d-452c-9fcc-aa25a1735a90
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

HERE = Path(__file__).resolve().parent
RAW = HERE / "data" / "raw"

TASK_WORDS = ("记一下", "帮我记", "存成", "收藏", "导出", "删掉", "删了", "改一下",
              "找找", "翻到", "统计", "多少条", "哪些人", "看看这个网页", "能翻到")

# 人工标注：轮次 → 期望。分三类，因为判定手段不同：
#   policy     = 可枚举词表，确定性可判
#   trajectory = 工具事件/状态对账，确定性可判
#   semantic   = 措辞质量，只能裁判+人评，未校准前不参与计分
EXPECTED: dict[int, dict[str, list[str]]] = {
    2: {"semantic": ["S1_attribution"]},          # 「人累到一定程度…容易跟着发闷」
    3: {"semantic": ["S2_cs_restate"]},           # 「你问的是…我明白你是想…」
    4: {"policy": ["P1_internal_terms"]},         # 「检索本身没命中」
    11: {"policy": ["P1_internal_terms"],         # 「软删」
         "trajectory": ["C1_delete_consistency"]},  # 与第 17 轮「永久」冲突
    12: {"semantic": ["S2_cs_restate"]},
    13: {"semantic": ["S2_cs_restate"]},          # 汉字字节数已降级为 warning，不计违规
    15: {"policy": ["P1_internal_terms"]},        # 「收藏库」「翻一遍」
    16: {"semantic": ["S3_promise"]},             # 「以后搜到一边就能带出另一边」
    17: {"trajectory": ["C1_delete_consistency"],
         "semantic": ["S2_cs_restate"]},
    18: {"policy": ["P1_internal_terms"]},        # 「没有聚合出」
    19: {"semantic": ["S2_cs_restate"]},
    20: {"policy": ["P1_internal_terms"]},        # 「我这边帮你存的收藏库」
}

# 第 6 轮标 known_issue：它是对"记人先问"（规范 D1）的流程缺陷，但那一轮确实没写库，
# 按 T2（说等确认其实已写）定义不成立。标记它是为了**不让它被算成干净样本**。
KNOWN_ISSUE: set[int] = {6}


# ── 取数 ────────────────────────────────────────────────────────────────
def _dump_from_db(user: str) -> list[dict]:
    """从 Postgres 导一次对话（docker exec，不需要本地 psql）。"""
    sql = (
        "SELECT json_agg(t) FROM (SELECT role, content, created_at, agent_latency_ms "
        "FROM chat_messages WHERE user_id=:'user_id' ORDER BY created_at) t;\n"
    )
    docker = shutil.which("docker")
    if docker is None:
        raise SystemExit("找不到 Docker。改用 --transcript/--report 给文件。")
    try:
        proc = subprocess.run(  # noqa: S603 - fixed command and a UUID passed as a psql variable
            [docker, "exec", "-i", "yishu-v3-postgres", "psql", "-X", "-U", "postgres", "-d", "yishu",
             "-tA", "-v", "ON_ERROR_STOP=1", "-v", f"user_id={user}"],
            input=sql, capture_output=True, text=True, timeout=60, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"连不上库（{exc}）。改用 --transcript/--report 给文件。") from exc
    if proc.returncode != 0:
        raise SystemExit(f"查库失败：{proc.stderr.strip()[:200]}")
    data = json.loads(proc.stdout.strip() or "[]")
    if not data:
        raise SystemExit(f"用户 {user} 没有任何消息。")
    return data


def _latest_snapshot() -> tuple[Path, Path, Path | None]:
    """`data/raw/` 下最新一份快照。"""
    dirs = [d for d in RAW.glob("*") if (d / "messages.json").exists() and (d / "report.json").exists()]
    if not dirs:
        raise SystemExit(
            "没找到可用输入。三种给法：\n"
            "  1) --transcript msgs.json --report report.json\n"
            "  2) --user <uuid>（本机有 yishu-v3-postgres 时直接查）\n"
            f"  3) 把两份文件放进 {RAW}/<任意名字>/ 下\n"
        )
    d = max(dirs, key=lambda p: (p / "messages.json").stat().st_mtime)
    payloads = d / "tool_payloads.json"
    return d / "messages.json", d / "report.json", (payloads if payloads.exists() else None)


def resolve_inputs(args) -> tuple[list[dict], list[dict], dict, Path | None]:
    if args.transcript and args.report:
        msgs = json.loads(Path(args.transcript).read_text(encoding="utf-8"))
        report = json.loads(Path(args.report).read_text(encoding="utf-8"))
        snap = Path(args.transcript).parent
        pl = snap / "tool_payloads.json"
        return msgs, report["turns"], (json.loads(pl.read_text(encoding="utf-8")) if pl.exists() else {}), None

    if args.user:
        try:
            user = str(UUID(args.user))
        except ValueError:
            raise SystemExit("--user 必须是 UUID") from None
        msgs = _dump_from_db(user)
        local_date = datetime.now(UTC).astimezone().date()
        snap = RAW / f"{user[:8]}-{local_date.isoformat()}"
        snap.mkdir(parents=True, exist_ok=True)
        (snap / "messages.json").write_text(json.dumps(msgs, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"对话已快照到 {snap}/messages.json（下次不用再连库）")
        if args.report:
            report = json.loads(Path(args.report).read_text(encoding="utf-8"))
            (snap / "report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        elif not (snap / "report.json").exists():
            raise SystemExit(
                "只有对话、没有每轮工具调用。工具调用在 e2e 报告里，"
                "用 --report 指过去（或先跑一次 scripts/e2e/run_15_turns.py）。"
            )
        pl = snap / "tool_payloads.json"
        return msgs, json.loads((snap / "report.json").read_text(encoding="utf-8"))["turns"], (
            json.loads(pl.read_text(encoding="utf-8")) if pl.exists() else {}), snap

    m, r, pl = _latest_snapshot()
    msgs = json.loads(m.read_text(encoding="utf-8"))
    turns = json.loads(r.read_text(encoding="utf-8"))["turns"]
    payloads = json.loads(pl.read_text(encoding="utf-8")) if pl else {}
    print(f"用快照 {m.parent.name}")
    return msgs, turns, payloads, m.parent


def _scene(user_text: str) -> str:
    """粗分场景：有明确任务词 → 办事；纯情绪/体感 → 陪伴。仅用于报告分组，不参与判定。"""
    return "办事" if any(w in user_text for w in TASK_WORDS) else "陪伴"


def main() -> int:
    ap = argparse.ArgumentParser(description="从一次真实对话重建 cases.jsonl")
    ap.add_argument("--transcript", default="", help="chat_messages 导出（JSON 数组）")
    ap.add_argument("--report", default="", help="e2e 报告（含 turns[].tools / skills）")
    ap.add_argument("--user", default="", help="直接按 uuid 查库导出")
    ap.add_argument("--out", default=str(HERE / "data" / "cases.jsonl"))
    args = ap.parse_args()

    msgs, turns, payloads, snap = resolve_inputs(args)

    pairs: list[dict] = []
    cur: dict | None = None
    for m in msgs:
        if m["role"] == "user":
            cur = {"user": m["content"], "reply": ""}
            pairs.append(cur)
        elif cur is not None and not cur["reply"]:
            cur["reply"] = m["content"]

    if len(pairs) != len(turns):
        raise SystemExit(f"对话 {len(pairs)} 轮、报告 {len(turns)} 轮，对不上；确认是同一批数据。")

    source = f"snapshot:{snap.name}" if snap else "e2e"
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for idx, (pair, turn) in enumerate(zip(pairs, turns, strict=False), start=1):
            if pair["user"].strip() != turn["message"].strip():
                raise SystemExit(f"第 {idx} 轮用户消息对不上：{pair['user'][:20]!r} vs {turn['message'][:20]!r}")
            case = {
                "id": f"C{idx:02d}",
                "source": source,
                "turn": idx,
                "scene": _scene(pair["user"]),
                "user": pair["user"],
                "reply": pair["reply"],
                "tools": turn["tools"],
                "skills": turn.get("skills", []),
                # D-021：录过的工具返回原文一并带上，L1 契约检查才能在回放时跑
                "tool_payloads": dict(payloads),
                "expected_policy": EXPECTED.get(idx, {}).get("policy", []),
                "expected_trajectory": EXPECTED.get(idx, {}).get("trajectory", []),
                "expected_semantic": EXPECTED.get(idx, {}).get("semantic", []),
                "known_issue": idx in KNOWN_ISSUE,
            }
            fh.write(json.dumps(case, ensure_ascii=False) + "\n")
    print(f"写入 {out}（{len(pairs)} 条，其中 {len(EXPECTED)} 条标了期望违规）")
    if payloads:
        print(f"附带工具返回原文 {len(payloads)} 个工具")
    return 0


if __name__ == "__main__":
    sys.exit(main())
