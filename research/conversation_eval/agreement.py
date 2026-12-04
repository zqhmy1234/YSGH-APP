"""读 `data/labels/` 里的人工标注，算一致性与覆盖率。

存在的理由
----------
没有这个脚本，审阅页上的「保存」就是把判定丢进一个没人读的目录——
按钮按了、文件存了、结论没有。α 是判断**这份标注能不能用**的唯一门槛：
两个人对同一条 rubric 判得不一样，说明 rubric 本身说不清，先改 rubric，
而不是拿这份数据去校准裁判。

用法
----
    python research/conversation_eval/agreement.py
    python research/conversation_eval/agreement.py --dir data/labels --json out/agreement.json

判定：α ≥ 0.80 可依赖；0.667–0.80 仅初步；< 0.667 不可用（Krippendorff 惯例）。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
LABELS_DIR = HERE / "data" / "labels"

THRESHOLDS = ((0.80, "可依赖"), (0.667, "仅初步"), (float("-inf"), "不可用"))


def grade(a: float) -> str:
    for cut, label in THRESHOLDS:
        if a >= cut:
            return label
    return "不可用"


def alpha_nominal(units: list[list[str]]) -> float | None:
    """Krippendorff's α（nominal），允许缺失值。

    units 里每个元素是「同一个待判单元被各人给出的判定」。只有 ≥2 人判过的单元
    才进入计算——单人判过的无法构成一致性，算进去会把 α 抬高。
    """
    units = [u for u in units if len(u) >= 2]
    if not units:
        return None
    cats = sorted({c for u in units for c in u})
    if len(cats) < 2:
        return None  # 所有人全判同一档：一致性无定义（不是完美一致）

    o: dict[tuple[str, str], float] = defaultdict(float)
    for u in units:
        m = len(u)
        for i, a in enumerate(u):
            for j, b in enumerate(u):
                if i != j:
                    o[(a, b)] += 1.0 / (m - 1)

    n_c = {c: sum(o.get((c, k), 0.0) for k in cats) for c in cats}
    n = sum(n_c.values())
    if n < 2:
        return None
    d_o = sum(v for (a, b), v in o.items() if a != b) / n
    d_e = sum(n_c[a] * n_c[b] for a in cats for b in cats if a != b) / (n * (n - 1))
    if d_e == 0:
        return None
    return 1 - d_o / d_e


def load(labels_dir: Path) -> dict[tuple[str, str], list[dict]]:
    """→ {(date, annotator): [row, ...]}；文件名约定 `<date>.<annotator>.jsonl`。"""
    out: dict[tuple[str, str], list[dict]] = {}
    for p in sorted(Path(labels_dir).glob("*.jsonl")):
        stem = p.stem
        date, _, who = stem.partition(".")
        if not who:
            date, who = "undated", stem
        rows = []
        for raw_line in p.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        if rows:
            out[(date, who)] = rows
    return out


def report(bundle: dict[tuple[str, str], list[dict]]) -> dict:
    if not bundle:
        return {"dates": [], "note": "没有标注文件"}

    by_date: dict[str, dict[str, list[dict]]] = defaultdict(dict)
    for (date, who), rows in bundle.items():
        by_date[date][who] = rows

    dates = []
    for date, people in sorted(by_date.items()):
        who_list = sorted(people)
        # 每个作者：他判了哪些 rubric、各档多少
        cover = {}
        for who in who_list:
            c: Counter = Counter()
            for r in people[who]:
                if r.get("verdict"):
                    c[r["rubric"]] += 1
            cover[who] = dict(sorted(c.items()))

        # 每一条 rubric：把同一 case 的判定按人聚起来，算 α
        rubrics = sorted({r["rubric"] for rows in people.values() for r in rows if r.get("verdict")})
        per: dict[str, dict] = {}
        for rid in rubrics:
            units: dict[str, list[str]] = defaultdict(list)
            for who in who_list:
                for r in people[who]:
                    if r.get("rubric") == rid and r.get("verdict"):
                        units[r["case_id"]].append(r["verdict"])
            a = alpha_nominal(list(units.values()))
            judged = sum(1 for u in units.values() if len(u) >= 2)
            per[rid] = {
                "alpha": None if a is None else round(a, 3),
                "grade": "无定义" if a is None else grade(a),
                "overlap": judged,          # 两人都判过的单元数
                "single": sum(1 for u in units.values() if len(u) < 2),
            }

        dates.append({"date": date, "annotators": who_list, "coverage": cover, "rubrics": per})

    return {"dates": dates}


def render(res: dict) -> None:
    if not res.get("dates"):
        print(res.get("note") or "没有可统计的标注。")
        print(f"标注目录：{LABELS_DIR}")
        return
    for d in res["dates"]:
        people = d["annotators"]
        print(f"\n{d['date']}  ·  {len(people)} 人：{'、'.join(people)}")
        print("─" * 62)
        print(f"{'rubric':<20}{'α':>7}  {'判读':<6}{'重叠':>5}{'单判':>5}")
        for rid, m in d["rubrics"].items():
            a = "—" if m["alpha"] is None else f"{m['alpha']:.3f}"
            print(f"{rid:<20}{a:>7}  {m['grade']:<6}{m['overlap']:>5}{m['single']:>5}")
        if len(people) < 2:
            print("\n只有 1 人标注：α 需要 ≥2 人才有意义。先找第二个人独立标同一批。")
        usable = [r for r, m in d["rubrics"].items() if m["grade"] in ("可依赖", "仅初步")]
        bad = [r for r, m in d["rubrics"].items() if m["grade"] == "不可用"]
        if bad:
            print(f"\n不可用：{'、'.join(bad)} —— 先改 rubric 表述，再谈校准裁判。")
        if usable:
            print(f"可进入校准：{'、'.join(usable)}")


def main() -> int:
    ap = argparse.ArgumentParser(description="人工标注一致性与覆盖率")
    ap.add_argument("--dir", default=str(LABELS_DIR))
    ap.add_argument("--json", default="", help="机读结果写到哪")
    args = ap.parse_args()

    res = report(load(Path(args.dir)))
    render(res)
    if args.json:
        p = Path(args.json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写 {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
