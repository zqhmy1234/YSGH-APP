"""Reciprocal Rank Fusion (T20/T21) — 纯算法，不碰 DB / Qdrant / 传输层。

不变量（目标 Harness 设计 v2 §5.3 + 拍板 §32.3）：

1. ``k = 60``；**每个 alternate 独立一票**。主查询与 N 个改写共 N+1 个独立投票，
   不合并成一次查询、也不把改写当成"加权关键词"混进同一路。
2. 双列独立：原文列 ``S1..``、摘要列 ``W1..`` 各自调用本模块，独立排序、独立
   截断；本模块不知道"列"的存在，调用方各传各的候选与票数。
3. rerank 在 RRF **之后**做列内精排，**不参与投票**：``rerank_within_column``
   只改变呈现顺序，``FusedItem.rrf_score / rrf_rank`` 冻结不变，供审计证明
   精排没有改动投票名次、也没有把 W 列压进 S 列。
4. 时间只加权：``time_proximity_weight`` 返回 (0, 1] 的权重，窗口外条目只是
   权重低，**绝不从候选集里删除**。

本模块可被单测独立导入（无第三方存储依赖），::

    fused = rrf_fuse([["a", "b"], ["b", "a"], ["c"]])
    assert fused[0].id == "b"          # b: 1/61+1/62 > a: 1/62+1/61? 见单测
"""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time

RRF_K = 60
MAX_ALTERNATES = 6
_MIN_TIME_WEIGHT = 0.05  # 时间窗外仍保留 5% 权重——"只加权不硬过滤"的数值底线


@dataclass(frozen=True)
class FusedItem:
    """一条 RRF 融合后的候选；投票名次一旦产生便不可变。"""

    id: str
    rrf_score: float
    rrf_rank: int
    votes: int
    ranks: tuple[int | None, ...] = field(default=())


def normalize_alternates(alternates: Iterable[str] | None, *, max_count: int = MAX_ALTERNATES) -> list[str]:
    """清洗改写词：去空、去重、上限 6。每个返回项都是一票。

    ``max_count`` 显式校验，防止调用方私自放大票数破坏"≤6"契约。
    """
    if max_count < 0 or max_count > MAX_ALTERNATES:
        raise ValueError(f"alternates 上限为 {MAX_ALTERNATES}，收到 {max_count}")
    seen: set[str] = set()
    out: list[str] = []
    for raw in alternates or ():
        text = (raw or "").strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out[:max_count]


def rrf_fuse(
    rankings: Sequence[Sequence[str]],
    *,
    k: int = RRF_K,
    weights: Sequence[float] | None = None,
    limit: int | None = None,
) -> list[FusedItem]:
    """标准 RRF 融合：``score = Σ_i w_i / (k + rank_i)``。

    Args:
        rankings: 每条 list 是一个**独立投票**（一个 query 的一个通道），
            元素为候选 id，顺序即该票的相关性名次（从 1 开始计算）。
        k: RRF 常数，默认 60（拍板值）。
        weights: 每票权重，缺省全 1.0。权重只影响融合分，不改变单票名次。
        limit: 截断条数，None = 全返回（由调用方按列独立截断）。

    Returns:
        按融合分降序的 ``FusedItem``；同分时按 id 排序保证确定性（可复现门禁）。
        每个 item 的 ``ranks`` 长度 == 票数，未出现在某票中的名次为 None。

    Raises:
        ValueError: ``weights`` 与 ``rankings`` 长度不一致，或 k <= 0。
    """
    if k <= 0:
        raise ValueError(f"RRF k 必须为正数，收到 {k}")
    if weights is not None and len(weights) != len(rankings):
        raise ValueError(f"weights 长度 {len(weights)} 与票数 {len(rankings)} 不一致")

    vote_count = len(rankings)
    scores: dict[str, float] = {}
    rank_map: dict[str, list[int | None]] = {}
    for vote_idx, ranking in enumerate(rankings):
        weight = 1.0 if weights is None else float(weights[vote_idx])
        seen_in_vote: set[str] = set()
        for rank, cid in enumerate(ranking or (), 1):
            if cid in seen_in_vote:
                continue  # 同一票里重复 id 只算一次，防止重复投票
            seen_in_vote.add(cid)
            scores[cid] = scores.get(cid, 0.0) + weight / (k + rank)
            slots = rank_map.setdefault(cid, [None] * vote_count)
            slots[vote_idx] = rank

    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    if limit is not None:
        ordered = ordered[: max(0, limit)]
    return [
        FusedItem(
            id=cid,
            rrf_score=round(score, 8),
            rrf_rank=rank,
            votes=sum(1 for r in rank_map[cid] if r is not None),
            ranks=tuple(rank_map[cid]),
        )
        for rank, (cid, score) in enumerate(ordered, 1)
    ]


def rerank_within_column(
    items: Sequence[FusedItem],
    scorer: Callable[[FusedItem], float],
    *,
    limit: int | None = None,
) -> list[FusedItem]:
    """RRF 之后的**列内精排**（拍板 §32.3：精排不参与投票）。

    只按 ``scorer`` 分数重排**呈现顺序**，每条候选的 ``rrf_score / rrf_rank``
    原样保留，因此精排永不改变 RRF 投票名次，也不会把两个列混成一个分数。
    ``scorer`` 为 None（或抛异常）时调用方不应调用本函数；此处仅做稳定排序：
    同分按 ``rrf_rank`` 升序（即 RRF 原序），绝不随机打乱。

    Args:
        items: 本列 RRF 之后的候选（已按 rrf_rank 排好）。
        scorer: 列内精排打分函数，返回越大越靠前；典型实现是
            ``rerank_score + time_proximity_weight``。
        limit: 列内独立截断条数；None = 不截断。
    """
    decorated = [(float(scorer(item)), item) for item in items]
    decorated.sort(key=lambda pair: (-pair[0], pair[1].rrf_rank, pair[1].id))
    out = [item for _, item in decorated]
    return out[:limit] if limit is not None else out


def time_proximity_weight(
    taken_at: datetime | date | None,
    time_from: datetime | date | None,
    time_to: datetime | date | None,
    *,
    decay_days: float = 730.0,
) -> float:
    """时间窗权重（T19）：窗口内 1.0，窗口外按距离指数衰减，最低 ``_MIN_TIME_WEIGHT``。

    **只加权，不过滤**：即使相隔多年也返回正权重，调用方不得据此删除候选。
    没有任何时间提示（from/to 均为空）或候选无时间时返回 1.0（中性）。

    类型归一化（2026-11-25 P0 修复）：候选与边界可能是 ``date`` 或 ``datetime``，
    Python 不允许二者直接比较。**逐边界**把两侧归一到同一类型（不是把候选
    一次性降级——那样 from 为 datetime、to 为 date 的混合窗口仍会在 from 侧
    抛 TypeError）。归一化只用于比较与距离计算，不改写入参、不改返回语义。

    亚天精度：两侧**都是 datetime** 时用 ``total_seconds()/86400``，让"14:00
    的候选 vs 12:00 的窗口上界"得到真实的 0.083 天距离；任一侧是纯 date
    时按整天计（日期粒度本就不含时刻信息）。原实现 ``isinstance(value, date)``
    因 datetime 是 date 子类而恒真，导致 total_seconds 分支永不可达（变异测试
    判死分支）；现改为显式 ``isinstance(x, datetime)`` 判别，精度分支真正生效。
    """
    if time_from is None and time_to is None:
        return 1.0
    if taken_at is None:
        return 1.0  # 不知道候选时间 ⇒ 不用时间惩罚它，避免误杀

    def _comparable(value: datetime | date, bound: datetime | date) -> tuple[datetime | date, datetime | date]:
        """把候选与单个边界归一到可比较的同类型对。"""
        if isinstance(bound, datetime):
            if isinstance(value, datetime):
                return value, bound
            # 纯 date 提升为 datetime 时继承边界 tzinfo，避免 naive/aware 比较抛 TypeError
            return datetime.combine(value, time.min, tzinfo=bound.tzinfo), bound
        # 边界是纯 date：候选带时刻时降为 date，按整天比较。
        if isinstance(value, datetime):
            return value.date(), bound
        return value, bound

    def _days_between(earlier: datetime | date, later: datetime | date) -> float:
        delta = later - earlier
        precise = isinstance(earlier, datetime) and isinstance(later, datetime)
        return delta.total_seconds() / 86400 if precise else float(delta.days)

    def _days_to_window() -> float:
        if time_from is not None:
            value, bound = _comparable(taken_at, time_from)
            if value < bound:
                return _days_between(value, bound)
        if time_to is not None:
            value, bound = _comparable(taken_at, time_to)
            if value > bound:
                # 候选在窗口上界之后：bound 是 earlier，候选是 later（顺序不能反，
                # 否则得到负 timedelta，被 max(0.0, …) 钳成 0 ⇒ 权重恒 1.0）。
                return _days_between(bound, value)
        return 0.0

    distance = max(0.0, _days_to_window())
    if distance == 0.0:
        return 1.0
    weight = math.exp(-distance / max(1.0, decay_days))
    return round(max(_MIN_TIME_WEIGHT, min(1.0, weight)), 6)


__all__ = [
    "MAX_ALTERNATES",
    "RRF_K",
    "FusedItem",
    "normalize_alternates",
    "rerank_within_column",
    "rrf_fuse",
    "time_proximity_weight",
]
