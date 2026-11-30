"""Import D1 annotations and score an offline event-group export."""

from __future__ import annotations

import argparse
import json
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import d1_input
from .d1_input import D1_SHEET, FIRST_DATA_ROW, Groups, InputError, load_predictions, load_reference

# ---------------------------------------------------------------------------
# 门禁阈值（#45 · 2026-12-01）
#
# 此前 D1 只输出 precision/recall/f1，没有"过不过"的判定，和 rag 评测的 GATE
# 不一致。这里的阈值按**用户可感知的代价**定，而不是"看起来好看"：
#
#   · precision（成员纯度）≥ 0.95：预测组里混进别的照片 = 把不相干的两件事
#     合成一件，用户在时间线上直接看得见，而且合并后很难靠单张撤回；
#     这是最伤体验的一类错，所以卡得最紧。留 5% 给标注边界（同一张照片
#     人工也可能有分歧）。
#   · recall（覆盖）≥ 0.80：漏归的照片会落到"未分组"，用户还能找到原图，
#     可恢复；且当前参考表本身标注共识未核验（report 里
#     reference_status=consensus_and_materials_unverified），recall 不宜卡死。
#   · f1 ≥ 0.85：综合底线，防止 precision/recall 一高一低互相掩盖。
#   · min_reference_groups：参考表少于 1 组时无从判定（fail-closed）。
#
# 只导入参考表（state=imported、没有 predictions）时不出门禁结论：
# gates=None、gate_pass=None、退出码 0 —— 导入是合法用法，不是评测。
THRESHOLDS = {
    "precision": 0.95,
    "recall": 0.80,
    "f1": 0.85,
    "min_reference_groups": 1,
}


def _metrics(tp: int, fp: int, fn: int) -> dict:
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None,
    }


def score_groups(expected: Groups, predicted: Groups) -> dict:
    """Match groups one-to-one by the maximum number of shared photo IDs."""
    from scipy.optimize import linear_sum_assignment

    expected_ids = sorted(expected)
    predicted_ids = sorted(predicted)
    overlaps = [[len(expected[e] & predicted[p]) for p in predicted_ids] for e in expected_ids]
    pairs = {}
    if expected_ids and predicted_ids:
        rows, cols = linear_sum_assignment(overlaps, maximize=True)
        pairs = {expected_ids[r]: predicted_ids[c] for r, c in zip(rows, cols, strict=True) if overlaps[r][c]}

    matched_predictions = set(pairs.values())
    expected_photos = set().union(*expected.values())
    predicted_photos = set().union(*predicted.values())
    by_expected = []
    total_matches = 0
    split_groups = []
    for row_index, event_id in enumerate(expected_ids):
        truth = expected[event_id]
        match = pairs.get(event_id)
        observed = predicted[match] if match is not None else set()
        shared = len(truth & observed)
        total_matches += shared
        overlapping = [predicted_ids[i] for i, count in enumerate(overlaps[row_index]) if count]
        if len(overlapping) > 1:
            split_groups.append({"expected_id": event_id, "predicted_ids": overlapping})
        by_expected.append(
            {
                "expected_id": event_id,
                "matched_predicted_id": match,
                "missing_photo_ids": sorted(truth - observed),
                "extra_photo_ids": sorted(observed - truth),
                **_metrics(shared, len(observed) - shared, len(truth) - shared),
            }
        )

    merged_groups = []
    for col_index, prediction_id in enumerate(predicted_ids):
        overlapping = [expected_ids[i] for i, counts in enumerate(overlaps) if counts[col_index]]
        if len(overlapping) > 1:
            merged_groups.append({"predicted_id": prediction_id, "expected_ids": overlapping})

    return {
        "micro": _metrics(total_matches, len(predicted_photos) - total_matches, len(expected_photos) - total_matches),
        "by_expected_group": by_expected,
        "split_groups": split_groups,
        "merged_groups": merged_groups,
        "unmatched_predicted_groups": [
            {"id": group_id, "photo_ids": sorted(predicted[group_id])}
            for group_id in predicted_ids
            if group_id not in matched_predictions
        ],
        "unassigned_photo_ids": sorted(expected_photos - predicted_photos),
        "unknown_photo_ids": sorted(predicted_photos - expected_photos),
    }


def gates(scores: dict | None, *, reference_groups: int) -> dict:
    """门禁判定（#45）：scores.micro → gates + gate_pass

    `scores` 为 None（只导入了参考表、没跑算法）时，gates 里全部指标与判定
    都是 None——**"没测"不等于"通过"**，也 deliberately 不算失败。
    指标为 None（分母 0，例如预测一条都没输出）时按"无法判定"处理，
    但此时 recall/f1 通常已经是 0 而不是 None，会照常判不通过。
    """
    micro = (scores or {}).get("micro") or {}

    def _ge(key: str) -> bool | None:
        value = micro.get(key)
        return None if value is None else value >= THRESHOLDS[key]

    checks = {
        "precision": micro.get("precision"),
        "recall": micro.get("recall"),
        "f1": micro.get("f1"),
        "reference_groups": reference_groups,
        "gate_precision": _ge("precision"),
        "gate_recall": _ge("recall"),
        "gate_f1": _ge("f1"),
        "threshold_precision": THRESHOLDS["precision"],
        "threshold_recall": THRESHOLDS["recall"],
        "threshold_f1": THRESHOLDS["f1"],
    }
    if scores is None:
        checks["gate_pass"] = None
        checks["skip_reason"] = "not_scored"
        return checks
    decided = [checks[key] for key in ("gate_precision", "gate_recall", "gate_f1") if checks[key] is not None]
    enough = reference_groups >= THRESHOLDS["min_reference_groups"]
    checks["gate_pass"] = bool(decided) and all(decided) and enough
    if not decided:
        checks["skip_reason"] = "no_decidable_gate"
    elif not enough:
        checks["skip_reason"] = "reference_groups_below_min"
    return checks


def _write_report(output: Path, report: dict) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    temporary = None
    try:
        with NamedTemporaryFile(dir=output.parent, mode="w", encoding="utf-8", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(serialized)
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True, help="D1 source XLSX")
    parser.add_argument("--predictions", type=Path, help="offline aggregation output JSON")
    parser.add_argument("--first-data-row", type=int, default=FIRST_DATA_ROW, help="first annotated row, default 12")
    parser.add_argument("--output", type=Path, required=True, help="destination JSON report")
    args = parser.parse_args()
    inputs = [path.resolve() for path in (args.workbook, args.predictions) if path is not None]
    if args.output.resolve() in inputs:
        parser.error("--output must differ from input paths")

    try:
        raw_workbook = args.workbook.read_bytes()
        reference = load_reference(raw_workbook, args.first_data_row)
        report = {
            "schema_version": 1,
            "benchmark": "d1_workbook_event_groups",
            "reference_status": "consensus_and_materials_unverified",
            "state": "imported",
            "source": {
                "sheet": D1_SHEET,
                "workbook_sha256": sha256(raw_workbook).hexdigest(),
                "first_data_row": args.first_data_row,
            },
            "implementation_sha256": {
                name: sha256(Path(path).read_bytes()).hexdigest()
                for name, path in (("input", d1_input.__file__), ("scoring", __file__))
            },
            "reference": {
                "photo_count": len(reference.photo_rows),
                "group_count": len(reference.groups),
                "groups": {group_id: sorted(photos) for group_id, photos in sorted(reference.groups.items())},
                "photo_rows": reference.photo_rows,
                "event_ids_with_multiple_names": reference.event_ids_with_multiple_names,
            },
            "predictions": None,
            "scores": None,
            "gates": None,
            "gate_pass": None,
        }
        if args.predictions is not None:
            raw_predictions = args.predictions.read_bytes()
            predictions = load_predictions(raw_predictions)
            report["state"] = "scored"
            report["predictions"] = {
                "kind": predictions.kind,
                "run_id": predictions.run_id,
                "sha256": sha256(raw_predictions).hexdigest(),
                "group_count": len(predictions.groups),
            }
            report["scores"] = score_groups(reference.groups, predictions.groups)
            # 门禁（#45）：只有真跑了算法才判定；导入态保持 None
            report["gates"] = gates(report["scores"], reference_groups=len(reference.groups))
            report["gate_pass"] = report["gates"]["gate_pass"]
        _write_report(args.output, report)
    except (InputError, OSError) as exc:
        parser.error(str(exc))

    print(f"D1 {report['state']}: {len(reference.photo_rows)} photos, {len(reference.groups)} reference event groups")
    gate = report["gates"]
    if gate is None:
        return 0  # 只导入参考表：没有算法输出，不出门禁结论
    print(
        f"[d1] 门禁 {'PASS' if gate['gate_pass'] else 'FAIL'}"
        f"（precision {gate['precision']} ≥{gate['threshold_precision']} | "
        f"recall {gate['recall']} ≥{gate['threshold_recall']} | "
        f"f1 {gate['f1']} ≥{gate['threshold_f1']}）"
    )
    return 0 if gate["gate_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
