"""回放用例集，按四层出报告。

- L1 结构 / L2 轨迹 / L3 政策：确定性，可阻断
- L4 语义：裁判（未校准前只出 advisory）

用法：
    python research/conversation_eval/run_eval.py
    python research/conversation_eval/run_eval.py --json out/baseline.json
    EVAL_JUDGE_MODEL=... python research/conversation_eval/run_eval.py --judge   # 需先校准

退出码：0 无违规；1 有确定性违规；2 有误杀（规则太宽）。
"""
from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import checks
import judges
import review

ROOT = Path(__file__).resolve().parent
LABELS = Path(__file__).resolve().parent / "data" / "labels"
CASES = ROOT / "data" / "cases.jsonl"


def load_cases(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def evaluate(cases: list[dict]) -> tuple[list[dict], list[dict]]:
    rows: list[dict] = []
    wrote_before = False        # 会话内累计：前面几轮有没有写过
    for original_case in cases:
        case = {**original_case, "prior_write": wrote_before}
        findings = checks.run_deterministic(case)
        wrote_before = wrote_before or checks._has_write(case.get("tools") or {})
        rows.append(
            {
                "id": case["id"],
                "turn": case.get("turn", 0),
                "scene": case.get("scene", ""),
                "expected_policy": case.get("expected_policy", []),
                "expected_trajectory": case.get("expected_trajectory", []),
                "expected_semantic": case.get("expected_semantic", []),
                "known_issue": bool(case.get("known_issue")),
                "violations": sorted({f.rule for f in findings if f.severity == "violation"}),
                "warnings": sorted({f.rule for f in findings if f.severity == "warning"}),
                "evidence": [f.evidence for f in findings if f.severity == "violation"],
                "findings": [
                    {"layer": f.layer, "rule": f.rule, "severity": f.severity,
                     "evidence": f.evidence, "start": f.start, "end": f.end, "note": f.note}
                    for f in findings
                ],
            }
        )

    convo = checks.check_delete_consistency([c["reply"] for c in cases])
    detail: list[dict] = []
    if convo:
        touched: dict[int, list] = {}
        for idx, finding in convo:
            touched.setdefault(idx, []).append(finding)
        for idx, items in touched.items():
            row = rows[idx]
            row["violations"] = sorted(set(row["violations"]) | {"C1_delete_consistency"})
            row["evidence"] += [f.evidence for f in items]
            row["findings"] += [
                {"layer": f.layer, "rule": f.rule, "severity": f.severity,
                 "evidence": f.evidence, "start": f.start, "end": f.end, "note": f.note}
                for f in items
            ]
        detail = [{"rule": "C1_delete_consistency",
                   "turns": sorted({cases[i]["turn"] for i in touched})}]
    return rows, detail


def summarize(rows: list[dict]) -> dict:
    tp = fp = fn = tn = 0
    for row in rows:
        expected = set(row["expected_policy"]) | set(row["expected_trajectory"])
        fired = set(row["violations"])   # warning 不参与判定（审计 A4）
        tp += len(expected & fired)
        fp += len(fired - expected)
        fn += len(expected - fired)
        # TN 只数"真正干净"的：无语义待评、无已知缺陷（审计 P0-2 / B3）
        if not expected and not fired and not row["expected_semantic"] and not row.get("known_issue"):
            tn += 1
    pending = sum(len(r["expected_semantic"]) for r in rows)
    return {
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "tpr": round(tp / (tp + fn), 3) if (tp + fn) else None,
        "tnr": round(tn / (tn + fp), 3) if (tn + fp) else None,
        "semantic_pending": pending,
        "known_issue": sum(1 for r in rows if r.get("known_issue")),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default=str(CASES))
    ap.add_argument("--json", default="")
    ap.add_argument("--judge", action="store_true", help="跑 L4 语义裁判（需先校准）")
    ap.add_argument("--html", default="", help="生成人工审阅页（L4 判定用）")
    ap.add_argument("--serve", action="store_true",
                    help="起本地服务打开审阅页，标注直接写入 data/labels/")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()

    cases = load_cases(Path(args.cases))
    rows, convo = evaluate(cases)

    print(f"用例 {len(cases)} 条 · 来源 {cases[0].get('source', '?')}\n")
    print(f"{'ID':4s} {'轮':>2s} {'场景':4s} {'确定性违规':28s} {'提示':22s} 语义待评")
    print("-" * 96)
    for row in rows:
        v = ",".join(row["violations"]) or "-"
        w = ",".join(row["warnings"]) or "-"
        s = ",".join(row["expected_semantic"]) or "-"
        print(f"{row['id']:4s} {row['turn']:>2d} {row['scene']:4s} {v:28s} {w:22s} {s}")

    stats = summarize(rows)
    print(f"\n确定性层：TP={stats['tp']} FP={stats['fp']} FN={stats['fn']} 干净={stats['tn']}")
    # TNR 的分母是"干净样本"，样本太少时百分比没有意义（审计 B3：别把不会做的题算成做对）
    tnr = stats["tnr"] if stats["tn"] >= 10 else f"不适用（干净样本仅 {stats['tn']} 条）"
    print(f"  TPR={stats['tpr']}  TNR={tnr}   （20 条同源调参，只证明规则能跑，不证明泛化）")
    print(f"语义层：待评 {stats['semantic_pending']} 条 —— 裁判未校准，未参与判定")
    if stats["known_issue"]:
        print(f"已知缺陷：{stats['known_issue']} 条（不计入干净样本，见台账 D1）")

    # D-021：有录制样本就查工具返回契约。套件级，不归因到某一轮。
    payloads = cases[0].get("tool_payloads") or {}
    contract = checks.check_payload_fixture(payloads) if payloads else []
    if payloads:
        bad = {f.evidence for f in contract}
        print(f"L1 工具契约（录制样本 {len(payloads)} 个）：" +
              (f"{len(contract)} 处不符 {sorted(bad)}" if contract else "全部符合"))

    if args.judge:
        print("\nL4 语义裁判：")
        for case, row in zip(cases, rows, strict=False):
            if not row["expected_semantic"]:
                continue
            verdicts = judges.judge(case)
            print(f"  {row['id']} " + " ".join(f"{j.rule}:{j.verdict}" for j in verdicts))

    if args.html:
        payload = {
            "date": datetime.now(UTC).astimezone().date().isoformat(),
            "stats": stats,
            "cases": [
                {**{k: c.get(k) for k in ("id", "turn", "scene", "user", "reply", "tools")},
                 **{k: r[k] for k in ("violations", "warnings", "expected_semantic", "findings", "known_issue")}}
                for c, r in zip(cases, rows, strict=False)
            ],
        }
        html_path = Path(args.html)
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(review.render(payload), encoding="utf-8")
        print(f"审阅页：{html_path}")

    if args.serve:
        if not args.html:
            print("--serve 需要配合 --html：先有审阅页才有东西可服务。")
            return 3
        import serve as serve_mod

        print()
        serve_mod.serve(Path(args.html), LABELS)
        return 0

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(
            {"date": datetime.now(UTC).astimezone().date().isoformat(), "cases": len(cases),
             "stats": stats, "rows": rows, "conversation": convo,
             "tool_contract": {"payloads": len(payloads),
                               "findings": [f.evidence for f in contract]}},
            ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"报告：{out}")

    violations = sum(len(r["violations"]) for r in rows) + len(contract)
    if stats["fp"]:
        return 2
    if violations or stats["fn"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
