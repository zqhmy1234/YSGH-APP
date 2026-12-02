"""文案骨架挑选（第 6 项 v6 §五，可直接编码的 6 步确定性算法）。

**纯函数、零 IO**：pool 由上层 worker 从 docs/copy_library/template_pool.json
读入后传入；本模块不读文件、不碰 DB、不调 LLM。

六步（与设计稿逐条对应）：
  1. scene：label∈{angry,other} 或 streak_days>=3 → companion，否则 ask；echo 整类排除；
  2. 时段硬过滤：deep = hour>=22 或 hour<5；deep 只留 time_range=["22","05"]，
     非 deep 排除所有带 time_range 的条目；
  3. 字段过滤：conditions.emotion / streak_days 存在则必须相等；下列专属条件键
     **整条排除**（不是通配！）：context / action / user_opened / user_open_to_talk /
     content_type / place_required / text_present / sensitive。唯一通配的是
     reason_explained（信号层不推断原因，由 Agent 看完整历史自行判断）；
  4. specificity = (有 emotion?1:0)+(有 streak_days?1:0)，按 (-spec, id) 稳定排序；
  5. 在 specificity 最高的一组里 `best[rotation_seq % len(best)]` 确定性轮转；
  6. 逐句过 tone_policy.禁止主动提及 10 词，命中的句子丢弃。

为什么要排除那 8 个条件键：它们是「回响/跟进」用途的专属条件。通配会让
ask_echo_voice（"去年今天的这段声音"）串进关怀——实测抓到过一次，故硬排除。
"""
from __future__ import annotations

# 与 docs/copy_library/care_copy.json 的 tone_policy.禁止主动提及 逐字一致。
# 纯函数不接受文件路径，故以模块常量注入；上层如需改词表可 monkeypatch 本常量。
FORBIDDEN_TOPICS: tuple[str, ...] = (
    "前任", "创伤", "离世", "失恋", "分手", "疾病", "离婚", "亲人去世", "职场PUA", "霸凌",
)

# 这些键属于回响/跟进场景，关怀层**整条排除**（不是通配）。
_EXCLUDED_CONDITION_KEYS = frozenset({
    "context",
    "action",
    "user_opened",
    "user_open_to_talk",
    "content_type",
    "place_required",
    "text_present",
    "sensitive",
})

_VALID_LABELS = frozenset({"sad", "angry", "other"})
_COMPANION_LABELS = frozenset({"angry", "other"})
_DEEP_START_HOUR = 22
_DEEP_END_HOUR = 5


def _scene(label: str, streak_days: int) -> str:
    """question vs companion：生气/其他负面、或连续 >=3 天，一律只陪伴不追问。"""
    if label in _COMPANION_LABELS or streak_days >= 3:
        return "companion"
    return "ask"


def _is_deep(local_hour: int) -> bool:
    return local_hour >= _DEEP_START_HOUR or local_hour < _DEEP_END_HOUR


def _matches(
    entry: dict,
    *,
    scene: str,
    label: str,
    streak_days: int,
    deep: bool,
) -> bool:
    """单条 pool 条目是否进入候选集（§五 第 1~3 步）。"""
    if entry.get("scene") != scene:
        return False
    conditions = entry.get("conditions") or {}
    if not isinstance(conditions, dict):
        return False
    if _EXCLUDED_CONDITION_KEYS.intersection(conditions):
        return False

    time_range = conditions.get("time_range")
    if deep:
        if time_range != ["22", "05"]:
            return False
    elif time_range:
        return False

    if "emotion" in conditions and conditions["emotion"] != label:
        return False
    if "streak_days" in conditions and conditions["streak_days"] != streak_days:
        return False
    # reason_explained 是唯一通配键：信号层判断不了，留给 Agent 看完整历史。
    return True


def _specificity(entry: dict) -> int:
    conditions = entry.get("conditions") or {}
    return (1 if "emotion" in conditions else 0) + (1 if "streak_days" in conditions else 0)


def _allowed(sentence: str) -> bool:
    return not any(word in sentence for word in FORBIDDEN_TOPICS)


def select_templates(
    pool: list[dict],
    *,
    rotation_seq: int,
    detected_label: str,
    streak_days: int,
    local_hour: int,
) -> list[str]:
    """挑一个模板及其全部 variants，返回待喂给 Agent 的骨架句列表。

    Args:
        pool: template_pool.json 的 `pool` 数组（由上层读入并传入，本函数零 IO）。
        rotation_seq: 用户内第几条信号（1 起），用 `% len(best)` 做确定性轮转；
            不用 UUID 主键取模（UUID 不可取模）。
        detected_label: 已归一化的情绪标签 sad / angry / other；其他值按 other 处理。
        streak_days: 近 3 天已发条数（0/1/>=3）。
        local_hour: 本地小时（0-23），用于深夜硬过滤。

    Returns:
        `[template, *variants]`（逐句过禁词后的子集）。无可用候选时返回 `[]`
        ——宁可让上层降级，也不返回一句会被 tone_policy 拦下的话。
    """
    label = detected_label if detected_label in _VALID_LABELS else "other"
    scene = _scene(label, streak_days)
    deep = _is_deep(local_hour)

    candidates = [
        entry
        for entry in pool
        if _matches(entry, scene=scene, label=label, streak_days=streak_days, deep=deep)
        # 第 6 步的一部分：模板本身命中禁词就不能作为 chosen，先剔掉。
        and _allowed(str(entry.get("template") or ""))
    ]
    if not candidates:
        return []

    best_specificity = max(_specificity(entry) for entry in candidates)
    best = sorted(
        (entry for entry in candidates if _specificity(entry) == best_specificity),
        key=lambda entry: str(entry.get("id") or ""),
    )
    chosen = best[rotation_seq % len(best)]

    sentences = [str(chosen.get("template") or "")]
    sentences.extend(str(item) for item in (chosen.get("variants") or []))
    return [sentence for sentence in sentences if _allowed(sentence)]


__all__ = ["FORBIDDEN_TOPICS", "select_templates"]
