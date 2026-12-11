"""C-13 保真度梯度后端与跨层回归测试（隔离 PostgreSQL 真链路）。

验证四条红线：
  1. 近场原文：业务表冷启动播种超 6,000 字时保留最新轮与用户最后一次纠正，
     同时给出精确 history_omitted，且 chat_messages 存储原文完好可核对；
  2. 同步与流式来源一致：POST /messages 与 POST /messages/stream 及底层
     call_agent_chat / stream_agent_chat 透传同一份 C-09~C-12、memory_snapshot、
     history 与 history_omitted；
  3. 中期事件卡与快照：GET /api/v1/events/agent 仅投影五元组定位字段（不含正文/照片），
     memory_snapshot 排除已 supersede 与 forbidden 条目且不泄漏 entry_id；
  4. 长期检索三态与锚点：RecallKernel 真实覆盖 来源可定位 / 只命中摘要或卡片 /
     来源不可用（通道缺口）三种情况，并用合成多轮对话贯穿三层与关闭/纠正行为。
"""
from __future__ import annotations

import json
import sys
import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.api.chat_helpers import (
    _SEED_HISTORY_MAX_CHARS,
    _recent_history_seed,
    _recent_history_with_omitted,
)
from app.core.config import settings
from app.db.models import ChatMessage, Content, Event, EventItem
from app.db.models.memory import MemoryEntry, MemoryFactClaim
from app.db.session import SessionLocal
from app.domain.search.recall_kernel import RecallKernel
from app.ports.search import SearchQuery
from app.services.external import agent as agent_ext
from app.services.external.agent import AgentChatResult


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    ev = ""
    buf: list[str] = []
    for line in raw.splitlines():
        if line == "":
            if buf:
                events.append((ev or "message", json.loads("".join(buf))))
                ev, buf = "", []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            ev = line[len("event:") :].strip()
        elif line.startswith("data:"):
            buf.append(line[len("data:") :].lstrip())
    if buf:
        events.append((ev or "message", json.loads("".join(buf))))
    return events


def _stub_vector_channels(monkeypatch, *, fail_dense: bool = False, fail_sparse: bool = False) -> None:
    monkeypatch.setattr("app.infra.embedding.encode_query", lambda text: ([0.1], {1: 0.5}))
    monkeypatch.setattr(
        "app.infra.vector_store.get_store",
        lambda: SimpleNamespace(_to_filter=lambda filters: None, client=None),
    )

    def _vec(self, store, dense, sparse, filters, *, text, meta):
        gaps: list[str] = []
        if fail_dense:
            gaps.append("channel:dense:RuntimeError")
        if fail_sparse:
            gaps.append("channel:sparse:ConnectionError")
        return [], [], gaps

    monkeypatch.setattr(RecallKernel, "_vector_votes", _vec)
    monkeypatch.setattr(RecallKernel, "_column_rerank_scores", lambda self, query, items, meta: {})


def test_seed_history_keeps_newest_turns_and_latest_correction_with_omitted_count(auth_headers):
    """超 6,000 字冷启动播种必须保留最新轮与最后一次纠正，不得反过来截掉最新消息。"""
    user_id, _ = auth_headers("c13seed1")
    conv_id = str(uuid.uuid4())
    base_ts = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    db = SessionLocal()
    try:
        rows: list[ChatMessage] = []
        # 早先 6 轮共 > 6,600 字，含将被取代的旧说法
        for idx in range(6):
            rows.append(
                ChatMessage(
                    user_id=user_id,
                    conversation_id=conv_id,
                    role="user",
                    content=f"早期第{idx + 1}轮：那天加班到十点。" + ("背景细节" * 180),
                    kind="plain",
                    created_at=base_ts + timedelta(minutes=idx * 2),
                )
            )
            rows.append(
                ChatMessage(
                    user_id=user_id,
                    conversation_id=conv_id,
                    role="assistant",
                    content=f"早期回复{idx + 1}：收到，那天加班到十点。" + ("记录过程" * 100),
                    kind="plain",
                    created_at=base_ts + timedelta(minutes=idx * 2 + 1),
                )
            )
        # 最近 2 轮含用户最后一次明确纠正
        latest_correction = "最后一次更正：那天其实加班到十一点半，不是十点。"
        latest_reply = "明白，记住那天是加班到十一点半。"
        rows.append(
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="user",
                content=latest_correction,
                kind="bubble",
                created_at=base_ts + timedelta(minutes=30),
            )
        )
        rows.append(
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="assistant",
                content=latest_reply,
                kind="bubble",
                created_at=base_ts + timedelta(minutes=31),
            )
        )
        current_turn = ChatMessage(
            user_id=user_id,
            conversation_id=conv_id,
            role="user",
            content="我那天到底是几点下班的？",
            kind="bubble",
            created_at=base_ts + timedelta(minutes=32),
        )
        rows.append(current_turn)
        db.add_all(rows)
        db.commit()
        db.refresh(current_turn)

        history, omitted = _recent_history_with_omitted(
            db, user_id, conv_id, exclude_id=str(current_turn.id)
        )
        total_chars = sum(len(item["content"]) for item in history)
        assert total_chars <= _SEED_HISTORY_MAX_CHARS
        assert omitted > 0
        assert len(history) + omitted == len(rows) - 1
        # 最新轮和用户最后一次纠正完整留在尾部，按时间正序
        assert history[-2] == {"role": "user", "content": latest_correction}
        assert history[-1] == {"role": "assistant", "content": latest_reply}
        # 早期超预算消息被裁出播种视图，但存储层 chat_messages 原文仍完整可核对
        assert not any("早期第1轮" in item["content"] for item in history)
        stored_first = (
            db.query(ChatMessage)
            .filter(ChatMessage.user_id == user_id, ChatMessage.conversation_id == conv_id)
            .order_by(ChatMessage.created_at.asc())
            .first()
        )
        assert stored_first is not None and "早期第1轮：那天加班到十点。" in stored_first.content
    finally:
        db.close()


def test_seed_history_selects_complete_turns_and_preserves_user_correction_when_single_turn_exceeds_budget(
    auth_headers,
):
    """P1 回归：最新单轮含用户纠正 + 5,995 字助手回复时，必须优先保住用户纠正，绝不留下孤立助手回复。"""
    user_id, _ = auth_headers("c13seedp1")
    conv_id = str(uuid.uuid4())
    base_ts = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)

    db = SessionLocal()
    try:
        earlier_u = "上轮：原本打算周三下午开会。"
        earlier_a = "好的，先按周三下午记着。"
        latest_correction = "更正一下：改到周四下午三点。"
        giant_assistant = "详" * 5995
        rows = [
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="user",
                content=earlier_u,
                kind="bubble",
                created_at=base_ts,
            ),
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="assistant",
                content=earlier_a,
                kind="bubble",
                created_at=base_ts + timedelta(minutes=1),
            ),
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="user",
                content=latest_correction,
                kind="bubble",
                created_at=base_ts + timedelta(minutes=2),
            ),
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="assistant",
                content=giant_assistant,
                kind="bubble",
                created_at=base_ts + timedelta(minutes=3),
            ),
        ]
        current_turn = ChatMessage(
            user_id=user_id,
            conversation_id=conv_id,
            role="user",
            content="现在到底是周几几点开会？",
            kind="bubble",
            created_at=base_ts + timedelta(minutes=4),
        )
        rows.append(current_turn)
        db.add_all(rows)
        db.commit()
        db.refresh(current_turn)

        history, earlier_omitted, in_turn_omitted = _recent_history_seed(
            db, user_id, conv_id, exclude_id=str(current_turn.id)
        )
        assert sum(len(item["content"]) for item in history) <= _SEED_HISTORY_MAX_CHARS
        assert {"role": "user", "content": latest_correction} in history
        assert history[-1] == {"role": "user", "content": latest_correction}
        assert not any(item["content"] == giant_assistant for item in history)
        assert history[:2] == [
            {"role": "user", "content": earlier_u},
            {"role": "assistant", "content": earlier_a},
        ]
        assert earlier_omitted == 0
        assert in_turn_omitted == 1
        assert len(history) + earlier_omitted + in_turn_omitted == len(rows) - 1

        # P1 复审回归：纠正+超长助手回复后又多聊了一轮无关短轮，剩余预算仍足够时必须保留近场用户纠正原文
        short_u = "另外记得带笔记本。"
        short_a = "好，记着带笔记本。"
        next_turn = ChatMessage(
            user_id=user_id,
            conversation_id=conv_id,
            role="user",
            content="再确认一下？",
            kind="bubble",
            created_at=base_ts + timedelta(minutes=7),
        )
        db.add_all(
            [
                ChatMessage(
                    user_id=user_id,
                    conversation_id=conv_id,
                    role="user",
                    content=short_u,
                    kind="bubble",
                    created_at=base_ts + timedelta(minutes=5),
                ),
                ChatMessage(
                    user_id=user_id,
                    conversation_id=conv_id,
                    role="assistant",
                    content=short_a,
                    kind="bubble",
                    created_at=base_ts + timedelta(minutes=6),
                ),
                next_turn,
            ]
        )
        db.commit()
        db.refresh(next_turn)

        history2, earlier_omitted2, in_turn_omitted2 = _recent_history_seed(
            db, user_id, conv_id, exclude_id=str(next_turn.id)
        )
        assert sum(len(item["content"]) for item in history2) <= _SEED_HISTORY_MAX_CHARS
        assert {"role": "user", "content": latest_correction} in history2
        assert history2 == [
            {"role": "user", "content": earlier_u},
            {"role": "assistant", "content": earlier_a},
            {"role": "user", "content": latest_correction},
            {"role": "user", "content": "现在到底是周几几点开会？"},
            {"role": "user", "content": short_u},
            {"role": "assistant", "content": short_a},
        ]
        assert not any(item["content"] == giant_assistant for item in history2)
        assert earlier_omitted2 == 0
        assert in_turn_omitted2 == 1
        assert len(history2) + earlier_omitted2 + in_turn_omitted2 == 7
    finally:
        db.close()


@pytest.mark.parametrize("reply_size", [2500, 6200])
def test_seed_history_caps_assistant_only_proactive_care_replies_at_budget(auth_headers, reply_size):
    """P2 回归：只有主动关怀回复（触发用户记录均隐藏）时，仍须受 6,000 字预算上限约束并计入省略。"""
    user_id, _ = auth_headers("c13carecap")
    conv_id = str(uuid.uuid4())
    base_ts = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)

    db = SessionLocal()
    try:
        care1 = "暖" * reply_size
        care2 = "安" * reply_size
        care3 = "稳" * reply_size
        rows = [
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="user",
                content="隐藏触发1",
                kind="user",
                hidden=True,
                created_at=base_ts,
            ),
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="assistant",
                content=care1,
                kind="plain",
                created_at=base_ts + timedelta(minutes=1),
            ),
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="user",
                content="隐藏触发2",
                kind="user",
                hidden=True,
                created_at=base_ts + timedelta(minutes=2),
            ),
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="assistant",
                content=care2,
                kind="plain",
                created_at=base_ts + timedelta(minutes=3),
            ),
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="user",
                content="隐藏触发3",
                kind="user",
                hidden=True,
                created_at=base_ts + timedelta(minutes=4),
            ),
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="assistant",
                content=care3,
                kind="plain",
                created_at=base_ts + timedelta(minutes=5),
            ),
        ]
        current_turn = ChatMessage(
            user_id=user_id,
            conversation_id=conv_id,
            role="user",
            content="我刚看到你的消息了。",
            kind="user",
            created_at=base_ts + timedelta(minutes=6),
        )
        rows.append(current_turn)
        db.add_all(rows)
        db.commit()
        db.refresh(current_turn)

        history, earlier_omitted, in_turn_omitted = _recent_history_seed(
            db, user_id, conv_id, exclude_id=str(current_turn.id)
        )
        expected = []
        if reply_size == 2500:
            expected = [
                {"role": "assistant", "content": care2},
                {"role": "assistant", "content": care3},
            ]
        assert sum(len(item["content"]) for item in history) <= _SEED_HISTORY_MAX_CHARS
        assert history == expected
        assert earlier_omitted == 3 - len(expected)
        assert in_turn_omitted == 0
    finally:
        db.close()


@pytest.mark.parametrize("care_sizes", [(6200,), (6000,), (3000, 3000), (120,)])
def test_seed_history_prioritizes_user_correction_over_proactive_care(auth_headers, care_sizes):
    """独立关怀回复只使用用户轮选完后的剩余预算。"""
    user_id, _ = auth_headers("c13carep1")
    conv_id = str(uuid.uuid4())
    base_ts = datetime(2026, 12, 2, 11, 0, tzinfo=UTC)

    db = SessionLocal()
    try:
        user_correction = "最后一次更正：下周体检改到周五上午九点。"
        normal_reply = "收到，已按周五上午九点记着。"
        rows = [
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="user",
                content=user_correction,
                kind="bubble",
                created_at=base_ts,
            ),
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="assistant",
                content=normal_reply,
                kind="bubble",
                created_at=base_ts + timedelta(minutes=1),
            ),
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="user",
                content="隐藏主动关怀触发",
                kind="user",
                hidden=True,
                created_at=base_ts + timedelta(minutes=2),
            ),
        ]
        care_replies = [chr(ord("暖") + i) * size for i, size in enumerate(care_sizes)]
        rows.extend(
            ChatMessage(
                user_id=user_id,
                conversation_id=conv_id,
                role="assistant",
                content=reply,
                kind="plain",
                created_at=base_ts + timedelta(minutes=3 + i),
            )
            for i, reply in enumerate(care_replies)
        )
        current_turn = ChatMessage(
            user_id=user_id,
            conversation_id=conv_id,
            role="user",
            content="我体检到底是周几？",
            kind="bubble",
            created_at=base_ts + timedelta(minutes=3 + len(care_replies)),
        )
        rows.append(current_turn)
        db.add_all(rows)
        db.commit()
        db.refresh(current_turn)

        history, earlier_omitted, in_turn_omitted = _recent_history_seed(
            db, user_id, conv_id, exclude_id=str(current_turn.id)
        )
        assert sum(len(item["content"]) for item in history) <= _SEED_HISTORY_MAX_CHARS
        expected = [
            {"role": "user", "content": user_correction},
            {"role": "assistant", "content": normal_reply},
        ]
        if care_sizes in ((3000, 3000), (120,)):
            expected.append({"role": "assistant", "content": care_replies[-1]})
        assert history == expected
        assert earlier_omitted == 0
        assert in_turn_omitted == 2 + len(care_replies) - len(history)
    finally:
        db.close()


@pytest.mark.parametrize(
    ("hidden_trigger", "reply_size", "keep_correction", "keep_reply", "omitted"),
    [
        (True, 1530, True, False, (0, 1)),
        (True, 1506, True, True, (0, 0)),  # 40 + 4 + 4450 + 1506 = 6000
        (False, 1530, False, True, (2, 0)),  # 同样长度的正常答复仍归入最近用户轮
    ],
)
def test_seed_history_after_unanswered_user(
    auth_headers, hidden_trigger, reply_size, keep_correction, keep_reply, omitted
):
    user_id, _ = auth_headers("c13pending")
    conversation = str(uuid.uuid4())
    correction = "更正一下，原来那个体检时间取消了。我要改到下周五，上午九点，地点还是原来的医院。"
    pending = "近况" + "文" * 4448
    reply = "答" * reply_size
    rows = [("user", correction, False), ("assistant", "记下了。", False), ("user", pending, False)]
    if hidden_trigger:
        rows.append(("user", "定时关怀触发", True))
    rows.extend([("assistant", reply, False), ("user", "几点体检？", False)])
    start = datetime(2026, 12, 2, tzinfo=UTC)
    with SessionLocal() as db:
        messages = [
            ChatMessage(user_id=user_id, conversation_id=conversation, role=role, content=content,
                        hidden=hidden, created_at=start + timedelta(seconds=i))
            for i, (role, content, hidden) in enumerate(rows)
        ]
        db.add_all(messages)
        db.flush()
        history, earlier, in_window = _recent_history_seed(
            db, user_id, conversation, exclude_id=messages[-1].id
        )
    expected = [("user", correction), ("assistant", "记下了。")] if keep_correction else []
    expected.append(("user", pending))
    if keep_reply:
        expected.append(("assistant", reply))
    assert [(item["role"], item["content"]) for item in history] == expected
    assert (earlier, in_window) == omitted


def test_seed_history_and_chat_api_preserve_indentation_and_trailing_newlines(
    client, auth_headers, profile_crypto_keys, monkeypatch
):
    """P2 回归：实际聊天 API 落库与冷启动播种 history 必须保留首行缩进与末尾换行。"""
    user_id, headers = auth_headers("c13ws1")
    captured: list[dict] = []
    indented_user = "    第一行带缩进\n第二行清单\n"
    indented_reply = "  收到缩进回复\n末尾保留换行\n"

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        captured.append({"message": message, **kw})
        return AgentChatResult(text=indented_reply, latency_ms=5, raw={"reply": indented_reply})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

    r1 = client.post("/api/v1/chat/messages", json={"content": indented_user}, headers=headers)
    assert r1.status_code == 200, r1.text

    r2 = client.post("/api/v1/chat/messages", json={"content": "下一轮继续"}, headers=headers)
    assert r2.status_code == 200, r2.text

    assert len(captured) == 2
    assert captured[1]["history"] == [
        {"role": "user", "content": indented_user},
        {"role": "assistant", "content": indented_reply},
    ]

    # 校验数据库原文完好
    db = SessionLocal()
    try:
        stored = (
            db.query(ChatMessage)
            .filter(ChatMessage.user_id == user_id)
            .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
            .all()
        )
        assert stored[0].content == indented_user
        assert stored[1].content == indented_reply
    finally:
        db.close()


def test_sync_and_stream_external_adapter_forward_identical_history_and_omitted(monkeypatch):
    """call_agent_chat 与 stream_agent_chat 在 httpx 出站层发送完全一致的 history 与 history_omitted。"""
    sent_payloads: list[tuple[str, dict]] = []

    class _FakeResp:
        status_code = 200
        text = ""

        def json(self):
            return {"reply": "好的，收到了。", "meta": {}}

        def iter_lines(self):
            yield "event: status"
            yield 'data: {"stage": "accepted"}'
            yield ""
            yield "event: done"
            yield 'data: {"reply": "好的，收到了。", "latency_ms": 5, "meta": {}}'
            yield ""

    class _FakeClient:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def post(self, url, json=None, headers=None):  # noqa: A002
            sent_payloads.append(("sync", dict(json or {})))
            return _FakeResp()

        @contextmanager
        def stream(self, method, url, json=None, headers=None):  # noqa: A002
            sent_payloads.append(("stream", dict(json or {})))
            yield _FakeResp()

    monkeypatch.setattr(agent_ext.httpx, "Client", _FakeClient)

    shared = {
        "invariants": {
            "address_user": "林姐",
            "address_people": [],
            "promises": [],
            "taboos": [],
            "relationship_years": "两年",
        },
        "state_pointer": {"current_topic": "复查", "emotional_tone": "平静", "unanswered_items": []},
        "commitment_state": {
            "agreements": ["每周日复盘"],
            "status_note": None,
            "user_todo_count": 0,
            "assistant_followup_count": 0,
            "pending_outcome_count": 0,
        },
        "unfinished_hooks": {"items": []},
        "memory_snapshot": {"status": "ok", "note": "", "recent": [{"text": "去年去大理", "valid_from": "2025-10-01"}]},
        "history": [
            {"role": "user", "content": "更正：那天加班到十一点半。"},
            {"role": "assistant", "content": "记住是十一点半。"},
        ],
        "history_omitted": 9,
        "history_in_turn_omitted": 1,
    }
    agent_ext.call_agent_chat("u-parity", "再确认一下", "conv-1", **shared)
    list(agent_ext.stream_agent_chat("u-parity", "再确认一下", "conv-1", **shared))

    assert len(sent_payloads) == 2
    sync_payload = sent_payloads[0][1]
    stream_payload = sent_payloads[1][1]
    assert sync_payload == stream_payload
    assert stream_payload["history"] == shared["history"]
    assert stream_payload["history_omitted"] == 9
    assert stream_payload["history_in_turn_omitted"] == 1


def test_long_term_recall_kernel_covers_locatable_summary_only_and_unavailable(auth_headers, monkeypatch):
    """长期检索三态核对：来源可定位（带 event/message 锚点）、只命中摘要/卡片、通道不可用。"""
    user_id, _ = auth_headers("c13recall1")
    token = f"c13rk{uuid.uuid4().hex[:6]}"
    msg_anchor = str(uuid.uuid4())
    claim_anchor = str(uuid.uuid4())
    now = datetime(2026, 10, 18, 14, 0, tzinfo=UTC)

    db = SessionLocal()
    try:
        # 1) 可定位原文：Content 挂在 Event 下 + MemoryEntry 带 message_id 锚点 + 已关闭/forbidden 条目作负对照
        content = Content(
            user_id=user_id,
            content_type="text",
            text=f"{token}在大理洱海边喝了桂花拿铁，风很轻。",
            source="app",
            status="done",
            taken_at=now,
            place="大理",
        )
        ev = Event(
            user_id=user_id,
            level=2,
            title=f"{token}大理三日游",
            start_time=now,
            place="大理",
            status="confirmed",
        )
        db.add_all([content, ev])
        db.flush()
        db.add(EventItem(content_id=str(content.id), event_id=str(ev.id)))

        active_entry = MemoryEntry(
            entry_id="m_" + uuid.uuid4().hex[:12],
            user_id=user_id,
            layer="narrative",
            kind="episode",
            text=f"{token} 原话记录：洱海骑行那天买了一把油纸伞。",
            summary="洱海买伞",
            valid_from=date(2026, 10, 18),
            evidence=[{"type": "message_id", "id": msg_anchor}],
            sensitivity="normal",
        )
        superseded_entry = MemoryEntry(
            entry_id="m_" + uuid.uuid4().hex[:12],
            user_id=user_id,
            layer="narrative",
            kind="episode",
            text=f"{token} 旧说法：洱海骑行那天没买伞。",
            summary="旧说法",
            valid_from=date(2026, 10, 18),
            valid_to=date(2026, 10, 19),
            superseded_by=active_entry.entry_id,
            evidence=[{"type": "message_id", "id": str(uuid.uuid4())}],
            sensitivity="normal",
        )
        forbidden_entry = MemoryEntry(
            entry_id="m_" + uuid.uuid4().hex[:12],
            user_id=user_id,
            layer="narrative",
            kind="episode",
            text=f"{token} 禁写隐私内容绝不该召回。",
            summary="禁写",
            valid_from=date(2026, 10, 18),
            evidence=[{"type": "message_id", "id": str(uuid.uuid4())}],
            sensitivity="forbidden",
        )
        # 2) 只命中摘要/卡片列（W 列）：MemoryEntry.summary 命中而 text 不含查询词 + confirmed/rejected FactClaim
        summary_only_token = f"c13sum{uuid.uuid4().hex[:6]}"
        summary_entry = MemoryEntry(
            entry_id="m_" + uuid.uuid4().hex[:12],
            user_id=user_id,
            layer="narrative",
            kind="episode",
            text="周末和家里长辈吃午饭聊了很久。",
            summary=f"{summary_only_token} 摘要卡片：讨论春季体检安排",
            valid_from=date(2026, 11, 2),
            evidence=[{"type": "content_id", "content_id": str(content.id)}],
            sensitivity="normal",
        )
        confirmed_claim = MemoryFactClaim(
            claim_id="cl_" + uuid.uuid4().hex[:12],
            user_id=user_id,
            dimension="health",
            value=f"{summary_only_token} 确认事实：对虾蟹轻度过敏",
            status="confirmed",
            valid_from=date(2026, 11, 2),
            evidence=[{"type": "message_id", "id": claim_anchor}],
        )
        rejected_claim = MemoryFactClaim(
            claim_id="cl_" + uuid.uuid4().hex[:12],
            user_id=user_id,
            dimension="health",
            value=f"{summary_only_token} 已否决事实：绝不该出站",
            status="rejected",
            valid_from=date(2026, 11, 2),
            evidence=[{"type": "message_id", "id": str(uuid.uuid4())}],
        )
        db.add_all(
            [active_entry, superseded_entry, forbidden_entry, summary_entry, confirmed_claim, rejected_claim]
        )
        db.commit()

        # Case 1：来源可定位
        _stub_vector_channels(monkeypatch)
        locatable = RecallKernel(db, user_id=user_id).search(SearchQuery(q=f"去年 {token} 洱海"))
        assert locatable.status == "grounded"
        assert locatable.reason == "原文列命中"
        assert locatable.gap == []
        hit_by_id = {h.entry_id: h for h in locatable.hits}
        assert active_entry.entry_id in hit_by_id
        assert superseded_entry.entry_id not in hit_by_id
        assert forbidden_entry.entry_id not in hit_by_id
        ledger_hit = hit_by_id[active_entry.entry_id]
        assert ledger_hit.column == "S" and ledger_hit.source_kind == "original"
        assert ledger_hit.evidence_id == msg_anchor
        assert ledger_hit.taken_at is not None
        kw_hit = next(h for h in locatable.hits if h.content_id == str(content.id))
        assert kw_hit.event_id == str(ev.id)
        assert kw_hit.event_title == ev.title
        assert kw_hit.place == "大理"
        assert kw_hit.taken_at is not None

        # Case 2：只命中摘要或卡片（hits 为空，summaries 非空，无通道缺口）
        summary_only = RecallKernel(db, user_id=user_id).search(SearchQuery(q=f"今年 {summary_only_token}"))
        assert summary_only.status == "partial"
        assert summary_only.reason == "仅命中摘要或卡片，缺少原文"
        assert summary_only.gap == []
        assert summary_only.hits == []
        assert len(summary_only.summaries) == 2
        assert all(s.column == "W" and s.source_kind == "summary" for s in summary_only.summaries)
        assert all(s.cite_as.startswith("W") for s in summary_only.summaries)
        summary_ids = {s.entry_id for s in summary_only.summaries}
        assert summary_entry.entry_id in summary_ids
        assert confirmed_claim.claim_id in summary_ids
        assert rejected_claim.claim_id not in summary_ids
        ev_map = {s.entry_id: s.evidence_id for s in summary_only.summaries}
        assert ev_map[summary_entry.entry_id] == str(content.id)
        assert ev_map[confirmed_claim.claim_id] == claim_anchor

        # Case 3：来源不可用（向量通道全部失败且无命中 → partial + gap，绝不伪装成 empty）
        _stub_vector_channels(monkeypatch, fail_dense=True, fail_sparse=True)
        unavailable = RecallKernel(db, user_id=user_id).search(SearchQuery(q="去年 完全不存在的冷门词xyz"))
        assert unavailable.status == "partial"
        assert unavailable.degraded is True
        assert unavailable.reason == "检索通道不可用，来源暂不可达"
        assert any(code.startswith("channel:dense:") for code in unavailable.gap)
        assert any(code.startswith("channel:sparse:") for code in unavailable.gap)

        # 加载真实 Agent 分类器，用实际后端 SearchResult.model_dump() 端到端校验分类结果
        agent_src = str(Path(__file__).resolve().parents[3] / "agent" / "src")
        if agent_src not in sys.path:
            sys.path.insert(0, agent_src)
        from agents.fidelity import classify_recall_fidelity

        def _classify(res):
            dumped = res.model_dump(mode="json")
            return classify_recall_fidelity(
                status=dumped["status"],
                hits=dumped["hits"],
                summaries=dumped["summaries"],
                gap=dumped["gap"],
                clarify=dumped.get("clarify"),
                degraded=bool(dumped.get("degraded")),
            )

        assert _classify(locatable)[0] == "source_locatable"
        assert _classify(summary_only)[0] == "summary_only"
        assert _classify(unavailable)[0] == "source_unavailable"

        # Case 4（P2 回归）：向量通道失败但关键词通道返回正文原文 → partial_with_gap（不得误标成 source_unavailable）
        partial_with_text = RecallKernel(db, user_id=user_id).search(SearchQuery(q=f"去年 {token} 桂花拿铁"))
        assert partial_with_text.status == "partial"
        assert partial_with_text.degraded is True
        assert partial_with_text.gap
        assert any(h.content_id == str(content.id) and h.source_kind == "original" for h in partial_with_text.hits)
        state_gap_text, hint_gap_text = _classify(partial_with_text)
        assert state_gap_text == "partial_with_gap"
        assert "原文片段" in hint_gap_text

        # Case 5（P2 回归）：只命中事件标题的无文案照片 → 保留事件/照片锚点，不得标成 original / source_locatable
        photo_token = f"c13photo{uuid.uuid4().hex[:6]}"
        photo_ev = Event(
            user_id=user_id,
            level=2,
            title=f"{photo_token}洱海日落相册",
            start_time=now,
            place="大理",
            status="confirmed",
        )
        photo_content = Content(
            user_id=user_id,
            content_type="photo",
            text=None,
            source="app",
            status="done",
            taken_at=now,
            place="大理",
        )
        db.add_all([photo_ev, photo_content])
        db.flush()
        db.add(EventItem(content_id=str(photo_content.id), event_id=str(photo_ev.id)))
        db.commit()

        _stub_vector_channels(monkeypatch)
        title_only = RecallKernel(db, user_id=user_id).search(SearchQuery(q=f"去年 {photo_token}洱海日落相册"))
        assert title_only.status == "partial"
        assert title_only.reason == "仅命中事件或媒体定位线索，缺少原文"
        assert len(title_only.hits) == 1
        photo_hit = title_only.hits[0]
        assert photo_hit.text is None
        assert photo_hit.snippet == ""
        assert photo_hit.source_kind == "locator"
        assert photo_hit.content_id == str(photo_content.id)
        assert photo_hit.content_type == "photo"
        assert photo_hit.event_id == str(photo_ev.id)
        assert photo_hit.event_title == photo_ev.title
        assert photo_hit.evidence_id == str(photo_content.id)
        assert photo_hit.trace.get("matched_fields") == ["event_title"]
        state_loc, hint_loc = _classify(title_only)
        assert state_loc == "locator_only"
        assert "定位线索" in hint_loc and "无法据此复述原话" in hint_loc

        # 向量通道同时失败时，仅命中无文案照片定位线索仍返回 partial_with_gap 并声明无原文
        _stub_vector_channels(monkeypatch, fail_dense=True, fail_sparse=True)
        title_only_gap = RecallKernel(db, user_id=user_id).search(SearchQuery(q=f"去年 {photo_token}洱海日落相册"))
        assert title_only_gap.status == "partial"
        assert title_only_gap.degraded is True
        assert title_only_gap.hits[0].source_kind == "locator"
        state_loc_gap, hint_loc_gap = _classify(title_only_gap)
        assert state_loc_gap == "partial_with_gap"
        assert "定位线索" in hint_loc_gap and "无法据此复述原话" in hint_loc_gap
    finally:
        db.close()


def test_cross_layer_synthetic_conversation_sync_stream_events_and_closure(
    client, auth_headers, profile_crypto_keys, monkeypatch
):
    """合成对话端到端贯穿三层：C-09/C-10/C-11/C-12、同步与流式一致、用户纠正、关闭事项与事件卡。"""
    user_id, headers = auth_headers("c13e2e1")
    captured_sync: list[dict] = []
    captured_stream: list[dict] = []

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        captured_sync.append({"message": message, **kw})
        if "提醒我" in message:
            reply = "好的，下周三我提醒你陪张阿姨复查。"
        elif "做完了" in message:
            reply = "辛苦了，张阿姨复查顺利就好。"
        else:
            reply = "收到，我们继续按最新的说法来。"
        return AgentChatResult(text=reply, latency_ms=10, raw={"reply": reply})

    def _fake_stream(user_id: str, message: str, conversation_id: str, **kw):
        captured_stream.append({"message": message, **kw})
        reply = "好的，我记着你刚确认的周日晚上八点复盘这个新时间，到时候准时陪你复盘。"
        yield ("status", {"stage": "accepted"})
        yield ("delta", reply)
        yield ("done", {"reply": reply, "latency_ms": 10, "meta": {}})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)
    monkeypatch.setattr("app.api.chat.stream_agent_chat", _fake_stream)

    # 1) 设定 C-11 不变量与 C-09 双方约定
    r_inv = client.patch(
        "/api/v1/persona/invariants",
        json={"address_user": "老陈", "promises": ["不催我做决定"], "relationship_years": "三年"},
        headers=headers,
    )
    assert r_inv.status_code == 200, r_inv.text

    r_c09 = client.put(
        "/api/v1/chat/commitments",
        json={"agreements": ["每次复盘先列重点"], "status_note": "稳步准备复查"},
        headers=headers,
    )
    assert r_c09.status_code == 200, r_c09.text

    # 2) 创建中期事件卡（含一条正文成员，验证 agent 事件卡接口不外泄正文）
    db = SessionLocal()
    try:
        ev = Event(
            user_id=user_id,
            level=2,
            title="杭州西溪周末散步",
            start_time=datetime.now(UTC) - timedelta(days=3),
            status="draft",
        )
        c_row = Content(
            user_id=user_id,
            content_type="text",
            text="不应透传到事件卡接口的详细正文内容",
            source="app",
            status="done",
            taken_at=datetime.now(UTC) - timedelta(days=3),
        )
        db.add_all([ev, c_row])
        db.flush()
        db.add(EventItem(content_id=str(c_row.id), event_id=str(ev.id)))
        db.add(
            MemoryEntry(
                entry_id="m_" + uuid.uuid4().hex[:12],
                user_id=user_id,
                layer="narrative",
                kind="episode",
                text="用户偏好靠窗座位，不喜欢太吵的地方。",
                summary="偏好靠窗",
                valid_from=datetime.now(UTC).date(),
                evidence=[{"type": "message_id", "id": str(uuid.uuid4())}],
                sensitivity="normal",
            )
        )
        db.commit()
        event_id = str(ev.id)
    finally:
        db.close()

    # 3) 多轮对话：入账未完成钩子 → 关闭钩子 → 分别经同步与流式发起同一语义核对
    r1 = client.post("/api/v1/chat/messages", json={"content": "下周三提醒我陪张阿姨复查。"}, headers=headers)
    assert r1.status_code == 200, r1.text

    # 下一轮应看到未完成钩子已入账
    r2 = client.post(
        "/api/v1/chat/messages",
        json={"content": "张阿姨复查已经做完了，取消那个提醒吧。"},
        headers=headers,
    )
    assert r2.status_code == 200, r2.text
    assert any("复查" in item["summary"] for item in captured_sync[-1]["unfinished_hooks"]["items"])

    # 关闭后：同步轮与流式轮都必须看到未完成钩子已撤出、C-09 计数归零、C-11/memory_snapshot/history 同源
    r3_sync = client.post("/api/v1/chat/messages", json={"content": "更正：以后周日晚上八点复盘。"}, headers=headers)
    assert r3_sync.status_code == 200, r3_sync.text
    sync_ctx = captured_sync[-1]
    assert sync_ctx["unfinished_hooks"]["items"] == []
    assert sync_ctx["commitment_state"]["assistant_followup_count"] == 0
    assert sync_ctx["invariants"]["address_user"] == "老陈"
    assert sync_ctx["memory_snapshot"]["status"] == "ok"
    assert any("靠窗座位" in item["text"] for item in sync_ctx["memory_snapshot"]["recent"])
    assert all("entry_id" not in item for item in sync_ctx["memory_snapshot"]["recent"])

    r4_stream = client.post("/api/v1/chat/messages/stream", json={"content": "确认一下刚才的新时间。"}, headers=headers)
    assert r4_stream.status_code == 200, r4_stream.text
    frames = _parse_sse(r4_stream.text)
    assert any(ev == "done" for ev, _ in frames)
    stream_ctx = captured_stream[-1]
    assert stream_ctx["unfinished_hooks"] == sync_ctx["unfinished_hooks"] == {"items": []}
    assert stream_ctx["commitment_state"] == sync_ctx["commitment_state"]
    assert stream_ctx["invariants"] == sync_ctx["invariants"]
    assert stream_ctx["memory_snapshot"] == sync_ctx["memory_snapshot"]
    # 流式历史包含刚发出的用户最后一次纠正原话
    assert any(
        item["role"] == "user" and item["content"] == "更正：以后周日晚上八点复盘。"
        for item in stream_ctx["history"]
    )

    # 4) 核对中期事件卡服务间端点仅返回定位五元组，不含正文
    monkeypatch.setattr(settings, "agent_service_token", "c13-test-agent-token")
    token_hdr = {"X-On-Behalf-Of": user_id, "X-Agent-Token": "c13-test-agent-token"}
    ev_resp = client.get("/api/v1/events/agent?days=30&limit=20", headers=token_hdr)
    assert ev_resp.status_code == 200, ev_resp.text
    items = ev_resp.json()["data"]["items"]
    card = next(item for item in items if item["event_id"] == event_id)
    assert set(card.keys()) == {"event_id", "title", "start_time", "item_count", "status"}
    assert card["title"] == "杭州西溪周末散步"
    assert card["item_count"] == 1
    assert card["status"] == "draft"
    assert "不应透传到事件卡接口的详细正文内容" not in ev_resp.text
