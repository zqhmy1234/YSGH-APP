"""Chat pure helpers: reply projection, SSE framing, conversation id guard.

Extracted from ``chat.py`` to keep the route module under the filesize ratchet;
these functions do not depend on the router or FastAPI request state.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import case, func, select, tuple_
from sqlalchemy.orm import Session, aliased

from app.api.rules.crisis import t2_reply, t3_reply
from app.api.rules.persona import relationship_note
from app.core.errors import ERR_CHAT_003, ApiError
from app.db.models import ChatMessage
from app.domain.persona import service as persona_service
from app.domain.persona.cards import resolve_persona_card
from app.domain.profile.emotion_trend import EmotionSample, compute_emotion_trend
from app.ports.crisis import CrisisPort, CrisisSignal
from app.ports.persona import PersonaPort
from app.schemas.chat import ChatReplyOut

logger = logging.getLogger("yishu.api.chat")


def _recent_emotion_text(db: Session, user_id: str) -> str:
    """近 7 天情绪趋势（功能清单第 5 项 A）：L3 查 contents，纯函数在 domain 聚合。

    查询失败/无数据一律返回空串——趋势是增益信息，不能因它中断聊天。
    只在 unverified/图片/非语音之外的 voice 内容上取声学情绪标签。

    2026-11-29 从 ``chat.py`` 搬入（该模块已到 filesize 棘轮阈值附近，
    本次动态提示层又加了 21 行接线，正是一步之差越线）。纯读函数，无路由状态。
    """
    try:
        from app.db.models import Content

        rows = (
            db.query(Content)
            .filter(Content.user_id == user_id, Content.emotion.isnot(None))
            .order_by(Content.taken_at.desc())
            .limit(200)
            .all()
        )
        samples = []
        for c in rows:
            emo = c.emotion or {}
            label = emo.get("emotion") or ""
            conf = emo.get("confidence") or 0
            if not label or not c.taken_at:
                continue
            samples.append(EmotionSample(c.taken_at, label, float(conf), str(c.id)))
        trend = compute_emotion_trend(samples, today=datetime.now(UTC).date())
        return trend.text if trend.state == "ok" else ""
    except Exception:  # noqa: BLE001 —— 增益信息不得中断聊天
        logger.warning("emotion trend projection failed user=%s", user_id, exc_info=True)
        return ""


def _persona_with_digest(db: Session, user_id: str, persona: dict) -> dict:
    """Append the ≤600-char profile projection (domain-owned, T27 layering fix).

    Consent gate, projection and persona assembly all live in
    ``persona_service.attach_profile_digest_for_user``; L3 supplies the session
    and the optional emotion trend text (2026-11-25, 功能清单第 5 项 A).
    Ungranted users get an explicit ``unavailable`` state, never the profile text.
    """
    return persona_service.attach_profile_digest_for_user(
        db, persona, user_id, _recent_emotion_text(db, user_id)
    )


def _resolve_role(role_id: str | None) -> tuple[str, str]:
    """解析 (role_id, 人设段)：**两者永远来自同一张卡**。

    未知/空 id 整卡回落默认卡（标识 + 人设一起换），避免冲突身份。
    七张卡（六张现有 + 忆光）的单一真源在 ``domain.persona.cards``。
    """
    card = resolve_persona_card(role_id)
    return card.role_id, card.persona_prompt.strip()


def _role_card_text(role_id: str | None) -> str:
    """兼容旧调用方：只取人设段；真源是 `_resolve_role`。"""
    return _resolve_role(role_id)[1]


def _persona_payload(port: PersonaPort, user_id: str) -> dict[str, object]:
    """Read one snapshot via L2 port and split prompt view from audit meta.

    设计 v2 §5.4（类型级防泄漏）：
      * ``prompt_view`` 只有 display_name / persona_prompt 两个键 —— 模型可见的唯一形状；
      * ``audit_meta`` 含 role_id / version —— 只走 agent 侧 ctx.extra 与审计日志；
      * 切卡 = 整块替换人格片，旧人设不累积；relationship_note 仍由 choices 独立渲染。

    ``role_id`` 仍对 UI 可见（快照本身），但**不再作为 prompt 字段下发**。
    """
    snapshot = port.snapshot(user_id)
    card = resolve_persona_card(snapshot.role_id)
    view = card.to_prompt_view()
    audit = card.to_audit_meta()
    return {
        "prompt_view": view.as_dict(),
        "audit_meta": {"role_id": audit.role_id, "version": audit.version},
        "relationship_note": relationship_note(snapshot.choices),
    }


def _to_reply(row: ChatMessage) -> ChatReplyOut:
    """ORM → 契约回复对象（chips/cards 从 `payload` 取；2026-10-09 起 agent 会产结构化附加）。"""
    return ChatReplyOut(
        id=str(row.id),
        kind=row.kind,  # type: ignore[arg-type]
        text=row.content,
        chips=list((row.payload or {}).get("chips") or []),
        cards=list((row.payload or {}).get("cards") or []),
        created_at=row.created_at.isoformat(),
    )


def _kind_for(text: str, cards: list | None = None, chips: list | None = None) -> str:
    """回复形态判定（客户端 TabAi 的渲染分支依据）。

    判定顺序（**每一步都有理由，别改顺序**）：
      1. 有 cards ⇒ `cards`：记忆卡横滑组；正文仍落库（卡片是正文的结构化投影，
         正文里可能有"想起你 X 月也记过类似的事"这类卡片装不下的信息）。
      2. 有 chips ⇒ `plain`：客户端**只有 plain / cards 两个分支**渲染 chips
         （见 TabAi 模板），单行文本判成 bubble 会让 chips 直接消失。
      3. 多行 ⇒ `plain`（直铺长答，V3 SOP 的确认块即多行）；单行 ⇒ `bubble`。

    `confirm`/`typing` 仍不由本端点产生（需确认交互/流式占位，客户端各自处理）。
    """
    if cards:
        return "cards"
    if chips:
        return "plain"
    return "plain" if "\n" in text.strip() else "bubble"


def _crisis_reply(
    db: Session,
    *,
    user_id: str,
    conversation_id: str,
    signal: CrisisSignal,
    crisis_port: CrisisPort | None = None,
) -> ChatMessage:
    """T2/T3 short circuit: fixed script, zero LLM, one audited row.

    Persistence failure is reported in ``crisis_events.record_status`` but must
    never block the safety reply or pretend the AI contacted anyone.
    """
    reply = t3_reply() if signal.level == "t3" else t2_reply()
    # 优先用 L3 注入的 port；helper 单测未注入时回退到默认适配器（保持向后兼容）
    if crisis_port is None:
        from app.infra.crisis import DbCrisisAdapter

        crisis_port = DbCrisisAdapter(db)
    crisis_port.record(user_id, signal)
    row = ChatMessage(
        user_id=user_id,
        conversation_id=conversation_id,
        role="assistant",
        content=reply,
        kind="bubble",
        payload={"crisis": {"level": signal.level}},
        agent_latency_ms=0,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _reply_payload(meta: dict | None) -> dict | None:
    """把 agent 的 `_meta`（cards/chips）规整成落库的 `chat_messages.payload`。

    只认字段名、不认结构细节——agent 侧的卡片形状由它自己的测试守（agent/tests）。
    空 ⇒ None（`payload` 为空的对象会污染既有"payload 非空即有结构化附加"的读法）。
    """
    if not isinstance(meta, dict):
        return None
    cards = meta.get("cards")
    chips = meta.get("chips")
    payload: dict = {}
    if isinstance(cards, list) and cards:
        payload["cards"] = [c for c in cards if isinstance(c, dict)]
    if isinstance(chips, list) and chips:
        payload["chips"] = [str(c) for c in chips if str(c).strip()]
    return payload or None


def _sse(event: str, data: dict) -> str:
    """SSE 帧编码（`event:` + **单行** JSON `data:`）。

    与 agent 侧同名函数同构（agent/src/main.py::_sse）：两端都靠 `json.dumps` 保证
    data 不换行——多行 data 得拆成多条 `data:` 行，手写拼接极易把换行漏出去，
    客户端按行解析就会拿到半截 JSON（"偶尔解析失败"这种最难复现的故障）。
    """
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# SSE 错误帧里的通用文案（与 errors.py 未处理异常处理器**逐字一致**；
# 那里是 500 JSON，这里是 200 SSE 帧，客户端不该因为传输形态不同就拿到两套措辞）
_SSE_INTERNAL_CODE = "INTERNAL_ERROR"
_SSE_INTERNAL_MESSAGE = "服务器内部错误，请稍后重试"

# SSE 保活间隔（秒）：队列静默超过该时长就补一条注释帧（见 `_frames` 内注释）。
# 取值依据：客户端 idle 看门狗为 90s —— 5s 一次心跳留足 18 倍余量，
# 同时足够低频（长回复 3 分钟也只多 36 帧，每帧 15 字节）。
_KEEPALIVE_INTERVAL_S = 5.0


# 播种用的历史上限：条数与总字数双限，避免把一整年的对话塞进一次请求
_SEED_HISTORY_MAX_ITEMS = 40
_SEED_HISTORY_MAX_CHARS = 6000


def _recent_history_seed(
    db: Session, user_id: str, conversation_id: str, *, exclude_id: str
) -> tuple[list[dict[str, str]], int, int]:
    """取冷启动播种历史与两类省略计数：`(history, earlier_omitted, in_turn_omitted)`。

    为什么要传：模型看到的历史在 agent 的 checkpoint 里，而业务表是另一份。
    checkpoint 一丢（首轮 agent 挂了、DB 抖动降级成内存、运维清理），
    界面上的历史还在、模型却失忆。业务表这份是最后一道兜底。

    C-13 近场保真修正：
      · 每条可见用户消息开启新轮，首条助手答复归入该轮。隐藏的用户触发也划开轮次，
        随后的主动关怀独立成组；触发本身不占可见窗口，也不计入省略数；
      · 先从最新往回按完整用户轮次装入 6,000 字预算；遇到超预算的用户轮（如用户纠正后跟超长助手回复，
        无论它是最末轮还是其后又多聊了若干短轮），只要该轮用户原文能放进剩余预算（或是最新单轮），
        优先逐字保住用户原话/纠正，仅丢弃该轮超长助手回复；
      · 独立助手消息从最新往回使用剩余预算，无用户轮时独立使用全部预算；
      · 仅在判空时用 `strip()`，保留原文首行缩进与末尾换行；
      · 严格区分两类省略计数：`earlier_omitted`（早于首条保留消息，若未保留历史则计全部）与
        `in_turn_omitted`（在首条保留消息之后因预算未载入的助手回复），
        两者之和恒等于 `total_visible - len(history)`。

    `exclude_id` 是本轮刚落库的那条用户消息——它会被当前请求单独送进去，
    不排除就会在历史里再出现一次。
    """
    base_filters = (
        ChatMessage.user_id == user_id,
        ChatMessage.conversation_id == conversation_id,
        ChatMessage.hidden.is_(False),
        ChatMessage.id != exclude_id,
        ChatMessage.content.isnot(None),
        func.length(func.trim(ChatMessage.content)) > 0,
    )
    total_visible = int(
        db.execute(select(func.count()).select_from(ChatMessage).where(*base_filters)).scalar_one() or 0
    )
    if total_visible <= 0:
        return [], 0, 0

    # 在可见窗口之外判定轮次边界。只读取触发消息的 hidden 标志，避免传出隐藏正文。
    prior_user = aliased(ChatMessage)
    prior_user_hidden = (
        select(prior_user.hidden)
        .where(
            prior_user.user_id == user_id,
            prior_user.conversation_id == conversation_id,
            prior_user.role == "user",
            prior_user.id != exclude_id,
            tuple_(prior_user.created_at, prior_user.id) < tuple_(ChatMessage.created_at, ChatMessage.id),
        )
        .order_by(prior_user.created_at.desc(), prior_user.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    follows_hidden = case((ChatMessage.role == "assistant", prior_user_hidden), else_=False)
    rows = db.execute(
        select(ChatMessage.role, ChatMessage.content, follows_hidden)
        .where(*base_filters)
        .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
        .limit(_SEED_HISTORY_MAX_ITEMS)
    ).all()

    turns: list[list[dict[str, str]]] = []
    for role, content, after_hidden in reversed(rows):
        if not content or not content.strip():
            continue
        item = {"role": role, "content": content}
        if role == "assistant" and not after_hidden and turns and turns[-1][-1]["role"] == "user":
            turns[-1].append(item)
        else:
            turns.append([item])
    # 若 40 条窗口把最老一轮的 user 截断在窗外、窗头只剩孤立 assistant（且窗内存在用户轮），整段计入 earlier_omitted。
    has_user_turn = any(turn[0]["role"] == "user" for turn in turns)
    if total_visible > sum(len(turn) for turn in turns) and has_user_turn:
        while len(turns) > 1 and turns[0][0]["role"] != "user":
            turns.pop(0)

    selected_turns: dict[int, list[dict[str, str]]] = {}
    used = 0
    first_eligible = 0

    for idx in range(len(turns) - 1, -1, -1):
        turn = turns[idx]
        user_item = turn[0]
        if user_item["role"] != "user":
            continue
        turn_chars = sum(len(item["content"]) for item in turn)
        if used + turn_chars <= _SEED_HISTORY_MAX_CHARS:
            selected_turns[idx] = turn
            used += turn_chars
            continue

        user_chars = len(user_item["content"])
        if used + user_chars > _SEED_HISTORY_MAX_CHARS and selected_turns:
            first_eligible = idx + 1
            break
        # 最新用户原文完整保留，即使其自身超过预算。
        selected_turns[idx] = [user_item]
        used += user_chars

    # 只在可保留的用户窗口内补独立助手消息，避免越过已省略的用户轮。
    for idx in range(len(turns) - 1, first_eligible - 1, -1):
        turn = turns[idx]
        if turn[0]["role"] == "user":
            continue
        turn_chars = len(turn[0]["content"])
        if turn_chars > _SEED_HISTORY_MAX_CHARS:
            continue
        if used + turn_chars > _SEED_HISTORY_MAX_CHARS:
            break
        selected_turns[idx] = turn
        used += turn_chars

    selected = [item for idx in sorted(selected_turns) for item in selected_turns[idx]]
    window_dropped_before = max(0, total_visible - sum(len(t) for t in turns))
    earliest_selected_idx = min(selected_turns, default=len(turns))
    earlier_omitted = window_dropped_before + sum(len(turn) for turn in turns[:earliest_selected_idx])
    in_turn_omitted = max(0, total_visible - len(selected) - earlier_omitted)
    return selected, earlier_omitted, in_turn_omitted


def _recent_history_with_omitted(
    db: Session, user_id: str, conversation_id: str, *, exclude_id: str
) -> tuple[list[dict], int]:
    """向后兼容包装：返回播种历史及总省略条数（earlier_omitted + in_turn_omitted）。"""
    history, earlier_omitted, in_turn_omitted = _recent_history_seed(
        db, user_id, conversation_id, exclude_id=exclude_id
    )
    return history, earlier_omitted + in_turn_omitted


def _recent_history(
    db: Session, user_id: str, conversation_id: str, *, exclude_id: str
) -> list[dict]:
    """向后兼容包装：返回最新优先裁剪后按时间正序排列的历史消息列表。"""
    history, _ = _recent_history_with_omitted(
        db, user_id, conversation_id, exclude_id=exclude_id
    )
    return history


def _assert_owns_conversation(db: Session, user_id: str, conversation_id: str) -> str:
    """**读**路径：这个会话必须是本人的，否则 404（不区分"不存在"与"无权"）。

    与写路径分开是有原因的：单会话模型下写路径会把任何 id 归到主会话，
    如果读路径也这么做，客户端查旧会话的历史会拿到主会话的内容——串档。
    """
    try:
        normalized = str(uuid.UUID(conversation_id))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ApiError(ERR_CHAT_003, "会话不存在", http=404) from exc
    exists = db.execute(
        select(ChatMessage.id)
        .where(ChatMessage.user_id == user_id, ChatMessage.conversation_id == normalized)
        .limit(1)
    ).scalar_one_or_none()
    if exists is None:
        raise ApiError(ERR_CHAT_003, "会话不存在", http=404)
    return normalized


def _primary_conversation_id(db: Session, user_id: str) -> str | None:
    """该用户的**主会话**：最早那条消息所属的会话。

    单会话模型里"主会话"就是唯一会话。历史数据里如果因为旧逻辑留下多段，
    取最早的一段作主会话——它承载了这段关系最开始的那句话，后面的一切都往它上面接。
    """
    row = db.execute(
        select(ChatMessage.conversation_id)
        .where(ChatMessage.user_id == user_id)
        .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
        .limit(1)
    ).scalar_one_or_none()
    return str(row) if row else None


def _resolve_conversation_id(db: Session, user_id: str, requested: str | None) -> str:
    """**写**路径：返回该用户唯一的那段会话，没有就新建。

    2026-12-01 第二次修正（第一次改成了"续接最近一次"，方向仍然不对）
    ------------------------------------------------------------------
    产品模型是：**一个用户，一段会话，从第一天到第 N 天，永远同一条**。
    不是"多段会话里挑最近一段"——那等于允许会话被切碎，切碎就会失忆。

    所以这里不再看"最近"、也不再接受 `new_conversation`：
      · 有主会话 → 永远返回它；
      · 没有 → 用客户端给的 id（校验归属）新建，否则生成一个。

    显式传 id 时的语义：**校验归属，但落点仍是主会话**。
    客户端从旧版本带来的 id 不会报错，也不会把消息写进一段被冻结的旧会话。
    """
    if requested:
        _assert_owns_conversation(db, user_id, requested)  # 他人/畸形 id 仍然 404
    primary = _primary_conversation_id(db, user_id)
    if primary:
        return primary
    return str(uuid.UUID(requested)) if requested else str(uuid.uuid4())
