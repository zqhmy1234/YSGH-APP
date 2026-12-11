"""Recall Kernel（T20/T21/T22/T24/T32）——backend 侧 harness 召回内核。

职责边界（目标 Harness 设计 v2 §5）：

* dense / sparse 真身仍是 **Qdrant + BGE-M3**，keyword 是 **PostgreSQL 精确补充**；
  绝不引入 Linger 关键词内核，也不替换现有向量栈。
* 主查询 + 每个 alternate 是**独立一票**；RRF k=60（见 ``rrf.py``）。
* 原文列 ``S1..`` 与摘要列 ``W1..`` 独立排序、独立截断；rerank 在 RRF 之后
  做列内精排，**不参与投票**（拍板 §32.3）。
* 时间参数只参与列内精排权重（``time_proximity_weight``），没有对 taken_at 的硬过滤。
* 三态/缺口：dense/sparse/keyword 任一失败 ⇒ ``partial`` + gap code；
  只有原文列真查过才允许 ``empty``；歧义查询返回 clarify 而非硬猜。
* 敏感观察期（T32）：未届满前只走非敏感路径，不删旧明文列。

本模块不 import agent 侧任何东西，也不写库；纯读路径。
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from app.domain.search.pg_fallback import _pg_exact_search
from app.domain.search.rewrite import _TIME_PATTERNS
from app.domain.search.rrf import (
    FusedItem,
    normalize_alternates,
    rerank_within_column,
    rrf_fuse,
    time_proximity_weight,
)
from app.ports.search import MAX_ALTERNATES, SearchHit, SearchQuery, SearchResult

logger = logging.getLogger("yishu.rag.recall")

CANDIDATE_WINDOW = 50
GAP_DENSE = "channel:dense"
GAP_SPARSE = "channel:sparse"
GAP_KEYWORD = "channel:keyword"
GAP_LEDGER = "channel:ledger"
GAP_EMBED = "channel:embed"

# 歧义指代：没有时间/人物锚点时不能硬猜，必须澄清（T22）。
_AMBIGUOUS_RE = re.compile(
    r"(那(次|个|件|回|天|时候|东西|事儿)|上(次|回)|之前|刚才|当时|这个|那会儿)"
)
# 具体的实体/时间锚点：命中即认为查询足够明确，不需要澄清。
_ANCHOR_RE = re.compile(r"(\d{4}年|\d{1,2}月|\d{1,2}号|昨天|前天|去年|今年|上周|上个月|周[一二三四五六日末])")


@dataclass
class _Candidate:
    """候选元信息：rank/id 之外的溯源字段，RRF 只看 id。"""

    cid: str
    text: str = ""
    summary: str = ""
    taken_at: datetime | None = None
    evidence_id: str = ""
    entry_id: str = ""
    content_id: str = ""
    channel: str = ""
    exact_score: float = 0.0
    dense_score: float = 0.0
    sparse_score: float = 0.0
    content_type: str = "text"
    place: str | None = None
    event_id: str | None = None
    event_title: str | None = None
    time_weight: float = 1.0
    matched_fields: tuple[str, ...] = ()


def _gap_code(channel: str, exc: BaseException) -> str:
    """稳定的 gap code：通道名 + 异常类名，便于门禁断言与日志聚合。"""
    return f"{channel}:{type(exc).__name__}"


def _first_evidence_id(evidence: Any) -> str:
    first = evidence[0] if evidence and isinstance(evidence[0], dict) else None
    return str(first.get("id") or first.get("content_id") or "") if first else ""


def _row_taken_at(valid_from: Any, recorded_at: Any) -> datetime | None:
    if isinstance(valid_from, date) and not isinstance(valid_from, datetime):
        return datetime.combine(valid_from, datetime.min.time(), tzinfo=UTC)
    return valid_from or recorded_at


def _as_datetime(value: date | datetime | None, *, end: bool = False) -> datetime | None:
    """date → datetime（时间窗比较用），None 原样返回。"""
    if value is None or isinstance(value, datetime):
        return value
    return datetime.combine(value, datetime.max.time()) if end else datetime.combine(value, datetime.min.time())


def detect_ambiguity(query: SearchQuery) -> str | None:
    """歧义查询返回澄清问句；明确查询返回 None。

    判定条件保守：必须**同时**含指代性模糊词、且没有任何时间/数字锚点、
    没有 alternate 提供额外线索、没有显式 person_id。宁可少澄清，不对明确
    查询硬插一句"你是指哪次"（那会伤害正常召回体验）。
    """
    text = (query.q or "").strip()
    if not text or not _AMBIGUOUS_RE.search(text):
        return None
    if _ANCHOR_RE.search(text):
        return None
    if any(pattern.search(text) and pattern.search(text).start() == 0 for pattern, _ in _TIME_PATTERNS):
        return None
    if query.person_id or query.time_from or query.time_to or normalize_alternates(query.alternates):
        return None
    return f"你说的「{text}」是指哪一次？可以补充时间、地点或相关的人吗？"


class RecallKernel:
    """一次请求内的有状态召回编排器（无跨请求缓存、无写入）。"""

    def __init__(
        self,
        db: Any | None = None,
        *,
        user_id: str | None = None,
        collection: str | None = None,
    ) -> None:
        self._db = db
        self._user_id = user_id
        self._collection = collection

    # ---------------------------------------------------------------- public
    def search(self, query: SearchQuery) -> SearchResult:
        start = time.perf_counter()
        q = query
        gap: list[str] = []

        # T22：歧义优先澄清，不硬猜、不假装"没记录"。
        clarify = detect_ambiguity(q)
        if clarify:
            return SearchResult(
                query=q.q, intent="text", hits=[], summaries=[], total=0, has_more=False,
                latency_ms=int((time.perf_counter() - start) * 1000),
                status="partial", gap=[], gaps=[], clarify=clarify,
                reason="ambiguous_query", layers=list(q.layers),
            )

        queries = [q.q] + normalize_alternates(q.alternates)
        if len(queries) > MAX_ALTERNATES + 1:
            queries = queries[: MAX_ALTERNATES + 1]
        sensitivity_observation = q.sensitivity_mode == "observation"

        # 1) 三通道原始召回（每个 alternate 独立一票）。
        vector_votes: list[tuple[str, list[str]]] = []
        keyword_votes: list[tuple[str, list[str]]] = []
        meta: dict[str, _Candidate] = {}
        channels_ok: set[str] = set()
        channels_tried: set[str] = set()

        try:
            from app.infra.embedding import encode_query
            from app.infra.vector_store import get_store

            store = get_store()
            filters = self._vector_filters(q)
        except Exception as exc:  # noqa: BLE001 —— Qdrant/BGE-M3 不可用 ⇒ 两路都显式 gap
            gap.extend((_gap_code(GAP_DENSE, exc), _gap_code(GAP_SPARSE, exc)))
            logger.warning("dense/sparse 通道初始化失败（显式 gap）", exc_info=True)
        else:
            for text in queries:
                channels_tried.update(("dense", "sparse"))
                try:
                    dense_vec, sparse_vec = encode_query(text)
                except Exception as exc:  # noqa: BLE001
                    gap.extend((_gap_code(GAP_DENSE, exc), _gap_code(GAP_SPARSE, exc)))
                    continue
                d_ids, s_ids, failures = self._vector_votes(
                    store, dense_vec, sparse_vec, filters, text=text, meta=meta
                )
                gap.extend(failures)
                if not any(code.startswith(GAP_DENSE) for code in failures):
                    channels_ok.add("dense")
                if not any(code.startswith(GAP_SPARSE) for code in failures):
                    channels_ok.add("sparse")
                vector_votes.append((text, d_ids))
                vector_votes.append((text, s_ids))

        # 每通道单独 try：一个通道失败不影响另一通道（T24 的核心是"不静默伪装没记录"）。
        for text in queries:
            try:
                channels_tried.add("keyword")
                sub = q.model_copy(update={"q": text})
                rows = _pg_exact_search(sub, self._db, self._user_id, limit=CANDIDATE_WINDOW)
                ids = [str(r["content_id"]) for r in rows]
                for row in rows:
                    cid = str(row["content_id"])
                    raw_fields = row.get("matched_fields")
                    matched_fields = (
                        tuple(str(f) for f in raw_fields if f) if isinstance(raw_fields, (list, tuple)) else ()
                    )
                    self._put_meta(meta, cid, _Candidate(
                        cid=cid, text=str(row.get("text") or ""), taken_at=row.get("taken_at"),
                        content_id=cid, channel="keyword", exact_score=float(row.get("exact_score") or 0.0),
                        content_type=str(row.get("content_type") or "text"), place=row.get("place"),
                        event_id=row.get("event_id"), event_title=row.get("event_title"),
                        matched_fields=matched_fields,
                    ))
                keyword_votes.append((text, ids))
                channels_ok.add("keyword")
            except Exception as exc:  # noqa: BLE001
                gap.append(_gap_code(GAP_KEYWORD, exc))
                logger.warning("keyword 通道失败（显式 gap）", exc_info=True)

        # 2) canonical ledger：带 evidence 的原文 + 摘要（摘要列 W 的来源）。
        ledger_s_ids: list[str] = []
        ledger_w_ids: list[str] = []
        try:
            channels_tried.add("ledger")
            ledger_s_ids, ledger_w_ids = self._ledger_votes(
                q, queries, meta, sensitivity_observation=sensitivity_observation
            )
            channels_ok.add("ledger")
        except Exception as exc:  # noqa: BLE001
            gap.append(_gap_code(GAP_LEDGER, exc))
            logger.warning("ledger 通道失败（显式 gap）", exc_info=True)

        # 3) RRF：每个 alternate、每个通道都是独立一票（S / W 两列分别融合）。
        s_votes = self._build_votes(queries, vector_votes, keyword_votes, ledger_s_ids, column="S")
        w_votes = self._build_votes(queries, [], [], ledger_w_ids, column="W")
        s_fused = rrf_fuse([ids for _, ids in s_votes], k=60)
        w_fused = rrf_fuse([ids for _, ids in w_votes], k=60)

        # 4) T21：RRF 之后做列内精排（时间只加权）。精排不回写 RRF 分数/名次。
        #    现有双层 rerank 默认开，保留但**移到 RRF 之后**：每列各算一次分数，
        #    只作为列内呈现顺序的调整项，绝不回写 rrf_score/rrf_rank。
        rerank_scores_s = self._column_rerank_scores(q.q, s_fused, meta)
        rerank_scores_w = self._column_rerank_scores(q.q, w_fused, meta)
        time_from = _as_datetime(q.time_from)
        time_to = _as_datetime(q.time_to, end=True)

        def _scorer(item: FusedItem, scores: dict[str, float]) -> float:
            candidate = meta.get(item.id)
            taken_at = candidate.taken_at if candidate else None
            tw = time_proximity_weight(taken_at, time_from, time_to)
            exact = candidate.exact_score if candidate else 0.0
            if candidate is not None:
                candidate.time_weight = tw
            # RRF 主导（0.7 基底），时间/精确命中/rerank 只在同列内微调，
            # 不改投票名次、也不把两列分数混算。
            return item.rrf_score * (0.70 + 0.30 * tw) + 0.02 * exact + 0.05 * scores.get(item.id, 0.0)

        s_ranked = rerank_within_column(s_fused, lambda item: _scorer(item, rerank_scores_s), limit=q.limit)
        w_ranked = rerank_within_column(w_fused, lambda item: _scorer(item, rerank_scores_w), limit=q.limit)

        hits = self._to_hits(s_ranked, meta, column="S")
        summaries = self._to_hits(w_ranked, meta, column="W")

        # 5) 三态判定：任一通道失败 → partial；原文列真查过且无命中才允许 empty；
        #    仅命中无正文定位线索（如只命中事件标题的无文案照片）或仅命中摘要列 ⇒ partial。
        has_original_hits = any(
            h.source_kind == "original" and bool((h.text or h.snippet or "").strip())
            for h in hits
        )
        s_was_queried = "dense" in channels_tried or "keyword" in channels_tried
        raw_channels_ok = bool({"dense", "sparse", "keyword"} & channels_ok) or "ledger" in channels_ok
        if gap:
            status = "partial"
        elif not hits and not summaries and s_was_queried and raw_channels_ok:
            status = "empty"
        elif not has_original_hits:
            status = "partial" if (hits or summaries) else "empty"
        else:
            status = "grounded"

        if status == "grounded":
            reason = "原文列命中"
        elif status == "empty":
            reason = "原文列已查询且无命中"
        elif not gap and not has_original_hits and hits and not summaries:
            reason = "仅命中事件或媒体定位线索，缺少原文"
        elif not gap and not has_original_hits and hits and summaries:
            reason = "仅命中摘要或定位线索，缺少原文"
        elif not gap and not hits and summaries:
            reason = "仅命中摘要或卡片，缺少原文"
        elif gap and not hits and not summaries:
            reason = "检索通道不可用，来源暂不可达"
        elif gap and not has_original_hits and hits and not summaries:
            reason = "部分通道失败且仅命中定位线索，缺少原文"
        elif gap and not has_original_hits and summaries:
            reason = "部分通道失败且仅摘要列命中，结果不完整"
        else:
            reason = "部分通道失败，结果不完整"

        return SearchResult(
            query=q.q, rewritten_query=None, intent="text", hits=hits, summaries=summaries,
            total=len(hits), has_more=False, latency_ms=int((time.perf_counter() - start) * 1000),
            degraded=bool(gap), status=status, gap=gap, gaps=list(gap), clarify=None, reason=reason,
            layers=list(q.layers),
            trace=[{"channels": sorted(channels_ok), "tried": sorted(channels_tried),
                    "alternates": len(queries) - 1, "k": 60}],
            sensitive_filtered=sensitivity_observation,
        )

    # -------------------------------------------------------------- internals
    @staticmethod
    def _column_rerank_scores(
        query: str, items: list[FusedItem], meta: dict[str, _Candidate]
    ) -> dict[str, float]:
        """复用现有双层 rerank（bge-reranker + LLM 精排）为**列内**分数。

        两套 rerank 都自带门控（无 key / mock / 开关关 → 原序返回），这里再包
        一层异常隔离：rerank 不可用不能让召回失败。`scores` 只进列内排序函数，
        不进 RRF 投票（拍板 §32.3）。两列分别调用，互不污染名次。
        """
        if len(items) < 2:
            return {}
        scores: dict[str, float] = {}
        try:
            from app.core.config import settings
            from app.infra.rerank import rerank, rerank_auto_enabled

            candidates = [
                {"id": item.id, "text": (meta[item.id].text if item.id in meta else "") or "",
                 "score": item.rrf_score, "hit": item}
                for item in items[: settings.rerank_max_candidates]
            ]
            if rerank_auto_enabled() and candidates:
                for position, row in enumerate(
                    rerank(query, candidates, min_score=settings.rerank_min_score), 1
                ):
                    scores[str(row["id"])] = scores.get(str(row["id"]), 0.0) + 1.0 / position
            if candidates:
                from app.services.llm_ops.rerank import llm_rerank

                for position, row in enumerate(
                    llm_rerank(query, candidates, top_k=max(settings.rerank_llm_top_k, len(candidates))), 1
                ):
                    if "rerank_reason" in row:  # 只在 LLM 真判过时才计分
                        scores[str(row["id"])] = scores.get(str(row["id"]), 0.0) + 1.0 / position
        except Exception:  # noqa: BLE001 —— rerank 是增强项，失败不得阻断召回
            logger.warning("列内 rerank 不可用，保持 RRF 原序", exc_info=True)
            return {}
        return scores

    @staticmethod
    def _put_meta(meta: dict[str, _Candidate], cid: str, candidate: _Candidate) -> None:
        """同 id 多通道命中时合并最丰富的正文与溯源锚点（不覆盖已有 evidence）。"""
        old = meta.get(cid)
        if old is None:
            meta[cid] = candidate
            return
        primary, secondary = (candidate, old) if (
            candidate.exact_score > old.exact_score or (not old.text and bool(candidate.text))
        ) else (old, candidate)
        meta[cid] = _Candidate(
            cid=cid, text=primary.text or secondary.text, summary=primary.summary or secondary.summary,
            taken_at=old.taken_at or candidate.taken_at,
            evidence_id=old.evidence_id or candidate.evidence_id,
            entry_id=old.entry_id or candidate.entry_id,
            content_id=old.content_id or candidate.content_id,
            channel=old.channel or candidate.channel,
            exact_score=max(old.exact_score, candidate.exact_score),
            dense_score=max(old.dense_score, candidate.dense_score),
            sparse_score=max(old.sparse_score, candidate.sparse_score),
            content_type=primary.content_type or secondary.content_type,
            place=old.place or candidate.place,
            event_id=old.event_id or candidate.event_id,
            event_title=old.event_title or candidate.event_title,
            matched_fields=tuple(dict.fromkeys((*old.matched_fields, *candidate.matched_fields))),
        )

    def _vector_filters(self, q: SearchQuery) -> dict:
        """只传**非时间**硬过滤；时间只 weighting，绝不进 Qdrant payload filter。"""
        filters: dict[str, Any] = {"user_id": str(self._user_id)} if self._user_id else {}
        for key in ("content_types", "place", "tag", "person_id"):
            if val := getattr(q, key):
                filters[key] = val
        return filters

    def _vector_votes(
        self,
        store: Any,
        dense: list[float],
        sparse: dict[str, float],
        filters: dict,
        *,
        text: str,
        meta: dict[str, _Candidate],
    ) -> tuple[list[str], list[str], list[str]]:
        """直接打 Qdrant 的 dense / sparse 两个命名向量，各自独立成票。

        不使用 ``store.search``（它内部已把两路 RRF 成一条），否则无法区分
        dense 失败与 sparse 失败，也无法做到"每通道一票"。两路各自 try，
        返回 ``(dense_ids, sparse_ids, gap_codes)``：一路挂掉不影响另一路。
        """
        from qdrant_client import models as qc_models

        from app.infra.vector_store import DENSE_VEC_NAME, default_collection

        col = self._collection or default_collection()
        dense_ids: list[str] = []
        sparse_ids: list[str] = []
        failures: list[str] = []
        query_filter = None

        try:
            query_filter = store._to_filter(filters)
            dense_points = store.client.query_points(
                collection_name=col, query=dense, using=DENSE_VEC_NAME,
                query_filter=query_filter, limit=CANDIDATE_WINDOW,
            ).points
            for point in dense_points:
                cid = str((point.payload or {}).get("content_id") or "")
                if not cid:
                    continue
                dense_ids.append(cid)
                self._put_meta(meta, cid, _Candidate(
                    cid=cid, text=str((point.payload or {}).get("text") or ""),
                    channel="dense", dense_score=float(point.score or 0.0),
                ))
        except Exception as exc:  # noqa: BLE001
            failures.append(_gap_code(GAP_DENSE, exc))
            logger.warning("dense 通道失败（显式 gap）", exc_info=True)

        if sparse:
            try:
                sparse_points = store.client.query_points(
                    collection_name=col,
                    query=qc_models.SparseVector(
                        indices=list(sparse.keys()), values=list(sparse.values())
                    ),
                    using="text_sparse", query_filter=query_filter, limit=CANDIDATE_WINDOW,
                ).points
                for point in sparse_points:
                    cid = str((point.payload or {}).get("content_id") or "")
                    if not cid:
                        continue
                    sparse_ids.append(cid)
                    self._put_meta(meta, cid, _Candidate(
                        cid=cid, text=str((point.payload or {}).get("text") or ""),
                        channel="sparse", sparse_score=float(point.score or 0.0),
                    ))
            except Exception as exc:  # noqa: BLE001
                failures.append(_gap_code(GAP_SPARSE, exc))
                logger.warning("sparse 通道失败（显式 gap）", exc_info=True)
        return dense_ids, sparse_ids, failures

    def _ledger_votes(
        self,
        q: SearchQuery,
        queries: list[str],
        meta: dict[str, _Candidate],
        *,
        sensitivity_observation: bool,
    ) -> tuple[list[str], list[str]]:
        """canonical 账本读模型：narrative → S 列；fact_claim/summary → W 列。"""
        from sqlalchemy import select

        from app.db.models.memory import MemoryEntry, MemoryFactClaim

        if self._db is None or not self._user_id:
            return [], []

        stmt = select(MemoryEntry).where(
            MemoryEntry.user_id == str(self._user_id),
            MemoryEntry.valid_to.is_(None),
            MemoryEntry.sensitivity != "forbidden",
        )
        if sensitivity_observation:
            # T32：观察期未届满，敏感条目不进召回路径；不删列、不改 schema。
            stmt = stmt.where(MemoryEntry.sensitivity == "normal")
        entries = list(self._db.execute(stmt.limit(CANDIDATE_WINDOW)).scalars())

        stmt_c = select(MemoryFactClaim).where(
            MemoryFactClaim.user_id == str(self._user_id),
            MemoryFactClaim.valid_to.is_(None),
            MemoryFactClaim.status != "rejected",
        )
        claims = list(self._db.execute(stmt_c.limit(CANDIDATE_WINDOW)).scalars())

        def _tokens(text: str) -> set[str]:
            return {
                t for t in re.split(r"[\s,，。.！!？?、；;:：（）()「」]", text or "")
                if len(t) >= 2
            }

        def _rank(rows: list[Any], field: str, anchor_text: str) -> list[str]:
            tokens = _tokens(anchor_text)
            scored = []
            for row in rows:
                value = str(getattr(row, field, "") or "")
                overlap = len(_tokens(value) & tokens)
                if overlap:
                    scored.append((overlap, row))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            return [str(getattr(row, "entry_id", None) or row.claim_id) for _, row in scored]

        s_ids: list[str] = []
        w_ids: list[str] = []
        for row in entries:
            eid = str(row.entry_id)
            self._put_meta(meta, eid, _Candidate(
                cid=eid, text=str(row.text or ""), summary=str(row.summary or ""),
                taken_at=_row_taken_at(row.valid_from, row.recorded_at),
                evidence_id=_first_evidence_id(row.evidence), entry_id=eid, channel="ledger",
            ))
        for row in claims:
            cid = str(row.claim_id)
            self._put_meta(meta, cid, _Candidate(
                cid=cid, summary=str(row.value or ""),
                taken_at=_row_taken_at(row.valid_from, row.recorded_at),
                evidence_id=_first_evidence_id(row.evidence), channel="ledger",
            ))

        for text in queries:
            s_ids.extend(_rank(entries, "text", text))
            w_ids.extend(_rank(entries, "summary", text))
            w_ids.extend(_rank(claims, "value", text))
        # 同票内去重，保持名次顺序（RRF 内部也会再防一次）
        return list(dict.fromkeys(s_ids)), list(dict.fromkeys(w_ids))

    @staticmethod
    def _build_votes(
        queries: list[str],
        vector_votes: list[tuple[str, list[str]]],
        keyword_votes: list[tuple[str, list[str]]],
        ledger_ids: list[str],
        *,
        column: str,
    ) -> list[tuple[str, list[str]]]:
        """组装每票 (标签, ids)：主查询与每个 alternate 各占独立票。"""
        votes: list[tuple[str, list[str]]] = []
        by_query: dict[str, list[list[str]]] = {}
        for label, ids in vector_votes + keyword_votes:
            by_query.setdefault(label, []).append(ids)
        for text in queries:
            for idx, ids in enumerate(by_query.get(text, [])):
                votes.append((f"{column}:{text[:12]}:v{idx}", ids))
            if ledger_ids:
                votes.append((f"{column}:{text[:12]}:ledger", ledger_ids))
        return votes

    @staticmethod
    def _to_hits(items: list[FusedItem], meta: dict[str, _Candidate], *, column: str) -> list[SearchHit]:
        """带上 evidence_id / channel / 原文片段，按列编号 S1.. / W1..。"""
        hits: list[SearchHit] = []
        for idx, item in enumerate(items, 1):
            candidate = meta.get(item.id)
            text = (candidate.text if candidate else "") or ""
            summary = (candidate.summary if candidate else "") or ""
            body = text if column == "S" else (summary or text)
            has_verbatim = bool(body.strip())
            source_kind = ("original" if has_verbatim else "locator") if column == "S" else "summary"
            trace: dict[str, Any] = {
                "matched": [candidate.channel] if candidate else [],
                "rrf": item.rrf_score,
                "votes": item.votes,
                "ranks": list(item.ranks),
            }
            if candidate and candidate.matched_fields:
                trace["matched_fields"] = list(candidate.matched_fields)
            hits.append(SearchHit(
                content_id=(candidate.content_id or item.id) if candidate else item.id,
                content_type=candidate.content_type if candidate else "text",
                text=body if has_verbatim else None,
                taken_at=candidate.taken_at if candidate else None,
                place=candidate.place if candidate else None,
                event_id=candidate.event_id if candidate else None,
                event_title=candidate.event_title if candidate else None,
                score=round(item.rrf_score, 8),
                trace=trace,
                evidence_id=(candidate.evidence_id if candidate else "") or item.id,
                channel=(candidate.channel if candidate else "") or "ledger",
                snippet=body[:200] if has_verbatim else "",
                cite_as=f"{column}{idx}",
                source_kind=source_kind,
                entry_id=(candidate.entry_id if candidate else "") or item.id,
                column=column,
                rrf_score=item.rrf_score,
                rrf_rank=item.rrf_rank,
                time_weight=(candidate.time_weight if candidate else 1.0),
            ))
        return hits


__all__ = ["RecallKernel", "detect_ambiguity"]
