"""Chat pure helpers: reply projection, SSE framing, conversation id guard.

Extracted from ``chat.py`` to keep the route module under the filesize ratchet;
these functions do not depend on the router or FastAPI request state.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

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


def _resolve_conversation_id(
    db: Session, user_id: str, requested: str | None, *, new_conversation: bool = False
) -> str:
    """会话 id 解析。

    2026-12-01 行为变更（原实现"缺省一律新建"是跨天失忆的根因之一）
    ----------------------------------------------------------------
    客户端不传 `conversation_id` 时，**复用该用户最近一次会话**，而不是新建。
    原行为等于：只要客户端没把 id 存住（刷新、重装、换设备），第二天打开就是新会话，
    模型看不到昨天任何对话——而界面上历史还在，用户就会说"它怎么不记得了"。

    要真的开新会话，显式传 `new_conversation=true`。
    显式传 id 时仍是老规矩：必须是本人已有会话，否则 404（IDOR 防护）。
    """
    if not requested:
        if new_conversation:
            return str(uuid.uuid4())
        latest = db.execute(
            select(ChatMessage.conversation_id)
            .where(ChatMessage.user_id == user_id)
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        return str(latest) if latest else str(uuid.uuid4())
    try:
        normalized = str(uuid.UUID(requested))
    except (ValueError, AttributeError, TypeError) as exc:
        # 与 deps.uuid4_str 同语义：畸形 ID 视同不存在（不暴露内部错误路径）
        raise ApiError(ERR_CHAT_003, "会话不存在", http=404) from exc
    exists = db.execute(
        select(ChatMessage.id).where(
            ChatMessage.user_id == user_id,
            ChatMessage.conversation_id == normalized,
        ).limit(1)
    ).scalar_one_or_none()
    if exists is None:
        raise ApiError(ERR_CHAT_003, "会话不存在", http=404)
    return normalized
