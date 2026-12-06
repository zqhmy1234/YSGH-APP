"""C-13 three-layer fidelity gradient: pure-Python definitions and recall evidence classifier.

Kept free of LangChain/LangGraph imports so fidelity rules, recall evidence-state
classification, and outbound payload inspection can run both in lightweight local
environments and in the full Agent suite.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class FidelityLayerSpec:
    """Declarative contract for one layer of the three-layer fidelity gradient."""

    layer: str
    label: str
    fidelity: str
    authoritative_sources: tuple[str, ...]
    retained: tuple[str, ...]
    allowed_loss: tuple[str, ...]
    anchors: tuple[str, ...]


FIDELITY_LAYERS: tuple[FidelityLayerSpec, ...] = (
    FidelityLayerSpec(
        layer="near_field",
        label="近场原文",
        fidelity="verbatim",
        authoritative_sources=(
            "backend:chat_messages",
            "agent:AgentState.messages(checkpointer, MAX_MESSAGES=1200)",
            "backend:_recent_history_with_omitted(seed<=40条/6000字,按完整轮次最新优先,单轮超限保用户原文)",
        ),
        retained=(
            "最近 KEEP_TURNS=6 个真实用户轮次的用户原文与助手可见回复",
            "用户最后一次纠正原文",
            "本轮工具回执完整结果（search_memories 仅去重 memories 重复正文，保留全部锚点）",
        ),
        allowed_loss=(
            "跨轮后的旧工具回执原文（C-04 投影为单行 [历史回执]... | ref=call:<id>）",
            "近场 6 轮之外超 240 字旧助手回复中段（C-01 骨架化，旧用户原话仍完整）",
            "隐藏推理链 reasoning_content（不入可见回复和摘要语料）",
        ),
        anchors=("chat_messages.id", "message.id", "ref=call:<tool_call_id>"),
    ),
    FidelityLayerSpec(
        layer="mid_term",
        label="中期事件卡与滚动结构化摘要",
        fidelity="lossy_structured",
        authoritative_sources=(
            "agent:HistoryCompaction(history_summary 五键JSON <=1200字)",
            "backend:events/event_items -> GET /api/v1/events/agent -> list_recent_events",
            "backend:read_snapshot -> memory_snapshot(最近5条活跃叙事)",
        ),
        retained=(
            "滚动摘要五键：已确认事实 / 约束 / 否定决策（含原因） / 未完成 / 当前状态",
            "事件卡定位五元组：event_id / title / start_time / item_count / status",
            "最新用户纠正优先；已关闭/取消事项从「未完成」移出（权威账本仍为 C-09/C-10）",
        ),
        allowed_loss=(
            "逐字原话、寒暄措辞、过程细节与工具原始 JSON",
            "事件内成员照片原图/缩略图、语音全文与成员长正文",
            "已被用户纠正取代的旧结论与已关闭事项",
        ),
        anchors=("history_summary.first_remaining_id", "event_id", "valid_from"),
    ),
    FidelityLayerSpec(
        layer="long_term",
        label="长期检索",
        fidelity="lossy_anchored_recall",
        authoritative_sources=(
            "backend:RecallKernel(POST /api/v1/search/agent)",
            "backend:_pg_exact_search(PG keyword + event_items)",
            "agent:search_memories + project_recall_history + build_evidence_refs",
        ),
        retained=(
            "原文列 hits(S1.., 有正文为 original, 仅定位线索为 locator) 与摘要列 summaries(W1.., summary) 独立排序截断",
            (
                "溯源锚点：cite_as / evidence_id / entry_id / content_id / "
                "event_id / event_title / channel / taken_at / snippet"
            ),
            "三态与缺口：grounded / partial / empty / unavailable + gap + clarify + fidelity_state",
        ),
        allowed_loss=(
            "Top-K 与 CANDIDATE_WINDOW=50 之外的远古候选",
            "snippet 200 字以外的摘录尾部（当轮 hits.text 仍保留原文）",
            "次轮起检索工具回执正文（C-04 压缩为单行 [历史回执]）",
        ),
        anchors=("cite_as(S1../W1..)", "evidence_id", "entry_id", "content_id", "event_id"),
    ),
)

FIDELITY_STATES: frozenset[str] = frozenset(
    {
        "clarify",
        "source_locatable",
        "locator_only",
        "summary_only",
        "source_unavailable",
        "partial_with_gap",
        "empty",
        "partial",
    }
)


def _is_original_text_hit(hit: Mapping[str, Any]) -> bool:
    """Return True only when an S-column hit carries actual verbatim text."""
    source_kind = str(hit.get("source_kind") or "").strip()
    if source_kind and source_kind != "original":
        return False
    text = str(hit.get("text") or "").strip()
    snippet = str(hit.get("snippet") or "").strip()
    return bool(text or snippet)


def classify_recall_fidelity(
    *,
    status: str,
    hits: Sequence[Mapping[str, Any]],
    summaries: Sequence[Mapping[str, Any]],
    gap: Sequence[str],
    clarify: str | None = None,
    degraded: bool = False,
) -> tuple[str, str]:
    """Classify long-term recall into a C-13 fidelity state and honest model hint.

    Distinguishes:
      1. ``source_locatable``: S-column ``hits`` with actual verbatim text and no channel gap.
      2. ``locator_only``: only title/media anchors hit (e.g. photo matched via event title, no text).
      3. ``summary_only``: only ``summaries`` (column W) hit, no original quotes.
      4. ``source_unavailable`` / ``partial_with_gap``: whole-backend degradation vs channel gap
         where another channel still returned usable evidence.
    """
    if clarify:
        return "clarify", f"查询较模糊，请先向用户澄清：{clarify}"

    has_any_hits = bool(hits)
    has_original_hits = any(_is_original_text_hit(hit) for hit in hits)
    has_summaries = bool(summaries)
    has_gap = bool(gap)
    has_backend_gap = any(str(code).startswith("backend_unavailable") for code in gap)
    is_backend_degraded = status == "unavailable" or has_backend_gap or (degraded and not has_gap)

    if is_backend_degraded:
        return (
            "source_unavailable",
            "这是本地降级或服务不可用结果，来源暂不可达；不得声称已全面检索，也不要说成「没有记录」或编造原话。",
        )

    if has_gap:
        if not has_any_hits and not has_summaries:
            return (
                "source_unavailable",
                "部分或全部检索通道不可用，暂时无法定位原文；请如实说明现在查不全，不要说成「没有记录」，也不要编造原话。",
            )
        if has_original_hits:
            return (
                "partial_with_gap",
                "部分检索通道失败，结果可能不完整；可先按已定位的原文片段如实回答，并说明可能漏掉其他记录。",
            )
        if has_summaries:
            return (
                "partial_with_gap",
                "部分检索通道失败，且当前只命中了摘要或卡片、缺少完整原话；请说明记得不太全，需要原话或精确细节时不要补造。",
            )
        return (
            "partial_with_gap",
            "部分检索通道失败，且当前只命中了事件或照片等定位线索、没有正文原文；可说明已找到相关线索并提示结果可能不全，无法据此复述原话。",
        )

    if has_original_hits:
        return (
            "source_locatable",
            (
                "已定位到原文列（带 cite_as 与 evidence_id 锚点）；"
                "可据返回原文片段如实回答，不要超出片段补造未出现的细节。"
            ),
        )

    if has_any_hits and not has_summaries:
        return (
            "locator_only",
            (
                "当前只命中了事件标题或照片等定位线索（已保留事件和媒体锚点），没有正文原文；"
                "可说明定位到了对应事件或照片，但无法据此复述原话，不要编造对话细节。"
            ),
        )

    if has_summaries:
        return (
            "summary_only",
            "当前只命中了摘要或卡片，没有定位到完整原话；需要原话或精确细节时请说明只记着大概、细节可能不准，不要把摘要当原话复述。",
        )

    if status == "empty":
        return "empty", "已确认没有匹配记忆，可以如实告诉用户。"

    return "partial", "只召回到了部分记忆，请按已有证据谨慎表达，不补造细节。"


def extract_recall_anchors(payload: Mapping[str, Any]) -> list[dict[str, str]]:
    """Extract normalized anchor tuples from a ``search_memories`` JSON payload for audit."""
    anchors: list[dict[str, str]] = []
    for col_key, default_col in (("hits", "S"), ("summaries", "W")):
        items = payload.get(col_key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, Mapping):
                continue
            has_text = bool(str(item.get("text") or "").strip() or str(item.get("snippet") or "").strip())
            default_kind = "summary" if default_col == "W" else ("original" if has_text else "locator")
            anchors.append(
                {
                    "cite_as": str(item.get("cite_as") or ""),
                    "column": str(item.get("column") or default_col),
                    "source_kind": str(item.get("source_kind") or default_kind),
                    "evidence_id": str(item.get("evidence_id") or ""),
                    "entry_id": str(item.get("entry_id") or ""),
                    "content_id": str(item.get("content_id") or ""),
                    "content_type": str(item.get("content_type") or ""),
                    "event_id": str(item.get("event_id") or ""),
                    "event_title": str(item.get("event_title") or ""),
                    "channel": str(item.get("channel") or ""),
                }
            )
    return anchors


__all__ = [
    "FIDELITY_LAYERS",
    "FIDELITY_STATES",
    "FidelityLayerSpec",
    "classify_recall_fidelity",
    "extract_recall_anchors",
]
