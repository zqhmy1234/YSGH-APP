"""C-12 会话状态指针后端验收与回归测试。

覆盖全部四条核心验收：
  1. 话题从 A 切到 B 后指针反映 B；已回应事项从当前状态消失；缺少明确证据时不推定用户情绪；
  2. 隔天/重启后从实际聊天入口恢复同一会话，用户看到的状态、模型收到的状态与最后一次有效对话一致；
     护栏拦截/agent 失败/hidden 系统消息不得污染用户可见状态；
  3. 同步（POST /messages）与流式（POST /messages/stream）路径结果一致；
     并发/重试时较早发起的请求不能把指针退回旧状态；覆盖旧账号、缺状态和两用户交错隔离；
  4. 账号注销 purge 清理 chat_state_pointers。
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from app.domain.chat.state_pointer import (
    MAX_STATE_POINTER_DATA_CHARS,
    MAX_STATE_POINTER_RENDER_CHARS,
    STATE_POINTER_HEADER,
    StatePointerTurnInput,
    compute_next_state_pointer,
    empty_state_pointer,
    extract_explicit_emotional_tone,
    project_state_pointer_fields,
)
from app.services.external.agent import AgentChatResult, AgentServiceError
from sqlalchemy import text


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    for frame in raw.split("\n\n"):
        lines = [ln for ln in frame.splitlines() if ln.strip()]
        if not lines or lines[0].startswith(":"):
            continue
        ev, data = "", ""
        for ln in lines:
            if ln.startswith("event: "):
                ev = ln[len("event: ") :]
            elif ln.startswith("data: "):
                data = ln[len("data: ") :]
        out.append((ev, json.loads(data) if data else {}))
    return out


# ── 1. L1 Domain 规则单测（纯逻辑，零 DB 依赖）─────────────────────────────


def test_domain_topic_switch_resolved_items_and_no_inferred_emotion():
    uid, cid = "u1", "c1"
    now = datetime.now(UTC)

    # Neutral factual turn: no emotion evidence -> emotional_tone MUST be None
    s1 = compute_next_state_pointer(
        None,
        StatePointerTurnInput(
            user_text="最近一直在纠结要不要换工作，顺便帮我查一下下周三体检要带什么？",
            reply_text="换工作确实值得好好权衡。你现在最在意的是薪资还是工作节奏？",
            turn_seq=1,
            turn_at=now,
        ),
        user_id=uid,
        conversation_id=cid,
    )
    assert s1.source == "conversation"
    assert s1.current_topic and "换工作" in s1.current_topic
    assert s1.emotional_tone is None, "中性表述不得推定用户情绪"
    assert any("体检" in item for item in s1.unanswered_items)
    assert any("薪资" in item or "工作节奏" in item for item in s1.unanswered_items)

    # Explicit emotion + resolving both unanswered items
    s2 = compute_next_state_pointer(
        s1,
        StatePointerTurnInput(
            user_text="我最在意工作节奏，天天加班好焦虑。那下周三体检要带什么呢？",
            reply_text="明白，节奏稳一点更重要。下周三体检记得空腹，带身份证和医保卡。",
            turn_seq=2,
            turn_at=now + timedelta(minutes=1),
        ),
        user_id=uid,
        conversation_id=cid,
    )
    assert s2.emotional_tone == "焦虑"
    assert s2.unanswered_items == (), f"已回应事项应全部消失，实际：{s2.unanswered_items}"

    # Switch topic A -> B with neutral factual message: topic reflects B, emotion resets to None
    s3 = compute_next_state_pointer(
        s2,
        StatePointerTurnInput(
            user_text="换个话题，周末想带妈妈去杭州西湖散步，高铁买哪一班合适？",
            reply_text="周末去杭州可以坐上午九点的高铁到杭州东站，出站换地铁很顺。",
            turn_seq=3,
            turn_at=now + timedelta(minutes=2),
        ),
        user_id=uid,
        conversation_id=cid,
    )
    assert s3.current_topic and "杭州" in s3.current_topic
    assert "换工作" not in s3.current_topic
    assert s3.emotional_tone is None, "切到中性新话题后不得延续旧情绪或推定情绪"
    assert s3.unanswered_items == ()


def test_domain_emotion_negation_and_pure_greeting_stay_unknown():
    tone, cleared = extract_explicit_emotional_tone("现在不焦虑了，也没生气")
    assert tone is None and cleared is True

    tone2, _ = extract_explicit_emotional_tone("明天下午三点去医院拿报告")
    assert tone2 is None

    s = compute_next_state_pointer(
        empty_state_pointer("u1", "c1"),
        StatePointerTurnInput(
            user_text="你好",
            reply_text="你好呀，今天过得怎么样？",
            turn_seq=1,
            turn_at=datetime.now(UTC),
        ),
        user_id="u1",
        conversation_id="c1",
    )
    assert s.current_topic is None
    assert s.emotional_tone is None
    assert s.unanswered_items == ()


def test_domain_third_person_past_and_wide_negation_never_label_user_emotion():
    for text_case in (
        "妈妈最近很担心复查结果，我想听她怎么说。",
        "妈妈最近很担心复查结果，我在帮她整理资料。",
        "小王今天很焦虑，我在帮她整理资料。",
        "最近小王很焦虑。",
        "张阿姨最近特别担心。",
        "林志远今天很焦虑。",
        "最近林志远一直很焦虑。",
        "最近林志远很难过。",
        "我刚下班，最近林志远一直很焦虑。",
        "林志远觉得自己很焦虑。",
        "我觉得林志远今天很焦虑。",
        "Bob今天很焦虑。",
        "我朋友今天很焦虑。",
        "我的朋友今天很焦虑。",
        "想了解焦虑这个词是什么意思。",
        "我想了解焦虑这个词是什么意思。",
        "焦虑是什么意思？",
        "焦虑一般怎么缓解？",
        "你会焦虑吗？",
        "她说「我今天很焦虑」。",
        "小王发消息说，我很焦虑。",
        "小王发消息说：我不焦虑，但我很难过。",
        "小王发消息说，我对这件事已经没事了。",
        "她说：‘事情过去了。我很焦虑。’",
        "焦虑",
        "我不是说妈妈焦虑，我只是在问复查流程。",
        "爷爷去年去世了，我在整理旧照片。",
        "我不觉得自己焦虑。",
        "我以前很焦虑，现在已经没事了。",
    ):
        snap = compute_next_state_pointer(
            None,
            StatePointerTurnInput(user_text=text_case, reply_text="好的，我在听。", turn_seq=1),
            user_id="u1",
            conversation_id="c1",
        )
        assert snap.emotional_tone is None, f"误标用户情绪: {text_case} -> {snap.emotional_tone}"

    # 真实第一人称当前自述与转折后的情绪仍应准确识别
    for text_case, expected in (
        ("我今天很焦虑。", "焦虑"),
        ("我觉得今天挺焦虑的。", "焦虑"),
        ("我妈妈最近很担心复查结果，其实我自己现在也挺焦虑的。", "焦虑"),
        ("之前我不焦虑，但今天真的挺焦虑的。", "焦虑"),
        ("我不焦虑了，但我现在很开心。", "开心"),
        ("小王说：「搬家结束了。我很焦虑。」，但我自己现在很开心。", "开心"),
        ("小王发消息说，我很焦虑。我自己现在很开心。", "开心"),
        ("最近换工作好焦虑，不知道怎么选。", "焦虑"),
        ("气死我了。", "生气"),
    ):
        tone, _ = extract_explicit_emotional_tone(text_case)
        assert tone == expected, f"漏标用户自述情绪: {text_case} -> {tone}"


@pytest.mark.parametrize("user_text", ["最近林志远不焦虑了。", "小王发消息说，我不焦虑了。"])
def test_domain_third_person_negation_does_not_clear_user_emotion(user_text):
    assert extract_explicit_emotional_tone(user_text) == (None, False)


def test_domain_answer_closure_distinguishes_substantive_ack_echo_and_followup():
    q = "请帮我查一下火车票还有没有？"

    # 1) 带主题的收悉 / 延后 / 仅共情：不得清除未答问题
    for non_answer in (
        "我听见了。",
        "火车票这件事我记下了。",
        "火车票这件事，我记下了。",
        "火车票这个事情我放在心上了。",
        "火车票这件事我回头帮你查。",
        "关于火车票这件事，我理解你很着急。",
    ):
        snap = compute_next_state_pointer(
            None,
            StatePointerTurnInput(user_text=q, reply_text=non_answer, turn_seq=1),
            user_id="u1",
            conversation_id="c1",
        )
        assert snap.unanswered_items == ("查一下火车票还有没有",), (
            f"非回答不应清除未答问题: {non_answer} -> {snap.unanswered_items}"
        )

    # 2) 复述疑问：不得清除原事项，也不得把原事项替换成助手的复述提问
    s_echo = compute_next_state_pointer(
        None,
        StatePointerTurnInput(user_text=q, reply_text="你是问火车票还有没有吗？", turn_seq=1),
        user_id="u1",
        conversation_id="c1",
    )
    assert s_echo.unanswered_items == ("查一下火车票还有没有",)

    # 3) 实质追问（需补充新信息）：保留原未答事项，同时记录追问
    s_followup = compute_next_state_pointer(
        None,
        StatePointerTurnInput(user_text=q, reply_text="你想查哪一天出发的火车票？", turn_seq=1),
        user_id="u1",
        conversation_id="c1",
    )
    assert s_followup.unanswered_items == ("查一下火车票还有没有", "你想查哪一天出发的火车票？")

    # 4) 实质回答（含简短极性回答与完整余票信息）：正确关闭未答问题
    for answer in (
        "还有。",
        "没有了。",
        "明天 G102 火车票还有二等座余票，可以在 12306 直接预订。",
    ):
        s_done = compute_next_state_pointer(
            None,
            StatePointerTurnInput(user_text=q, reply_text=answer, turn_seq=1),
            user_id="u1",
            conversation_id="c1",
        )
        assert s_done.unanswered_items == (), f"实质回答应关闭未答问题: {answer} -> {s_done.unanswered_items}"

    # 5) 跨轮回归：上一轮已有未答问题，下一轮仅带主题收悉或复述疑问时仍须保留，直到给出实质回答
    s_prev = compute_next_state_pointer(
        None,
        StatePointerTurnInput(user_text=q, reply_text="我听见了。", turn_seq=1),
        user_id="u1",
        conversation_id="c1",
    )
    s_next_ack = compute_next_state_pointer(
        s_prev,
        StatePointerTurnInput(user_text="火车票呢？", reply_text="火车票这件事我记下了。", turn_seq=2),
        user_id="u1",
        conversation_id="c1",
    )
    assert s_next_ack.unanswered_items == ("查一下火车票还有没有",)

    s_next_echo = compute_next_state_pointer(
        s_prev,
        StatePointerTurnInput(user_text="火车票呢？", reply_text="你是问火车票还有没有吗？", turn_seq=2),
        user_id="u1",
        conversation_id="c1",
    )
    assert s_next_echo.unanswered_items == ("查一下火车票还有没有",)

    s_next_polar = compute_next_state_pointer(
        s_next_echo,
        StatePointerTurnInput(user_text="嗯", reply_text="还有。", turn_seq=3),
        user_id="u1",
        conversation_id="c1",
    )
    assert s_next_polar.unanswered_items == ()


def test_domain_ingress_order_eligibility_matrix():
    from app.infra.chat_state import _is_turn_eligible

    t0 = datetime(2026, 12, 4, 8, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(seconds=1)
    t2 = t0 + timedelta(seconds=2)

    # Empty row accepts both sequenced and unsequenced turns
    assert _is_turn_eligible(stored_has_state=False, stored_seq=0, stored_at=None, ingress_seq=1, incoming_at=t0)
    assert _is_turn_eligible(stored_has_state=False, stored_seq=0, stored_at=None, ingress_seq=0, incoming_at=t0)

    # Outage turn (seq=0, t1) MUST NOT overwrite recovered turn (seq=2, t2)
    assert not _is_turn_eligible(stored_has_state=True, stored_seq=2, stored_at=t2, ingress_seq=0, incoming_at=t1)
    assert not _is_turn_eligible(stored_has_state=True, stored_seq=2, stored_at=t2, ingress_seq=0, incoming_at=t2)
    assert not _is_turn_eligible(stored_has_state=True, stored_seq=2, stored_at=t2, ingress_seq=0, incoming_at=None)

    # Outage turn (seq=0, t1) newer than seed (seq=1, t0) may commit without bumping seq,
    # and later recovered turn (seq=2, t2) still wins over it
    assert _is_turn_eligible(stored_has_state=True, stored_seq=1, stored_at=t0, ingress_seq=0, incoming_at=t1)
    assert _is_turn_eligible(stored_has_state=True, stored_seq=1, stored_at=t1, ingress_seq=2, incoming_at=t2)

    # Older sequenced turn (seq=2, t1) MUST NOT overwrite newer outage turn (seq=1 preserved, t2)
    assert not _is_turn_eligible(stored_has_state=True, stored_seq=1, stored_at=t2, ingress_seq=2, incoming_at=t1)
    # Stale sequenced retry (seq <= stored_seq) rejected even with newer wall-clock time
    assert not _is_turn_eligible(stored_has_state=True, stored_seq=5, stored_at=t1, ingress_seq=4, incoming_at=t2)


def test_domain_adapter_record_turn_never_backfills_seq_on_outage_recovery():
    from app.api.chat_dynamic import allocate_turn_ingress
    from app.db.models import ChatStatePointer
    from app.infra.chat_state import DbChatStateAdapter

    t0 = datetime(2026, 12, 4, 8, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(seconds=1)
    t2 = t0 + timedelta(seconds=2)

    row = ChatStatePointer(
        user_id="u1",
        conversation_id="c1",
        current_topic="初始装修预算",
        emotional_tone=None,
        unanswered_items=[],
        last_turn_seq=1,
        last_turn_at=t0,
        version=1,
        updated_at=t0,
    )

    class _FakeScalarResult:
        def __init__(self, value):
            self._value = value

        def scalar_one_or_none(self):
            return self._value

        def scalar_one(self):
            return self._value

    class _FakeNested:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    class _FakeDb:
        def begin_nested(self):
            return _FakeNested()

        def execute(self, stmt, *_a, **_kw):
            sql = str(stmt)
            if "clock_timestamp" in sql:
                return _FakeScalarResult(t1)
            return _FakeScalarResult(row)

        def commit(self):
            return None

        def refresh(self, _obj):
            return None

        def rollback(self):
            return None

    class _FailingSeqPort:
        def next_turn_seq(self) -> int:
            raise RuntimeError("sequence unavailable")

    # 1) Outage ingress returns seq=0 + server clock timestamp without raising
    seq_in, ts_in = allocate_turn_ingress(_FakeDb(), _FailingSeqPort(), "u1", "c1")  # type: ignore[arg-type]
    assert seq_in == 0 and ts_in == t1

    # 2) Adapter MUST NOT call next_turn_seq() at completion time even after recovery
    adapter = DbChatStateAdapter(_FakeDb())  # type: ignore[arg-type]

    def _forbid_next_seq():
        raise AssertionError("record_turn must never backfill next_turn_seq() at completion time")

    adapter.next_turn_seq = _forbid_next_seq  # type: ignore[method-assign]

    # Newer recovered turn (seq=2, t2) commits "海边拍照计划" first
    snap_new = adapter.record_turn(
        "u1",
        "c1",
        StatePointerTurnInput(
            user_text="换个话题，聊海边拍照计划",
            reply_text="海边拍照计划挺好的。",
            turn_seq=2,
            turn_at=t2,
        ),
    )
    assert "海边拍照" in (snap_new.current_topic or "")
    assert snap_new.last_turn_seq == 2

    # Older outage turn (seq=0, t1 < t2) finishes later: rejected, no seq backfill, no regression
    snap_old = adapter.record_turn(
        "u1",
        "c1",
        StatePointerTurnInput(
            user_text="换个话题，聊老房子租约",
            reply_text="老房子租约我听见了。",
            turn_seq=0,
            turn_at=t1,
        ),
    )
    assert "海边拍照" in (snap_old.current_topic or "")
    assert "老房子" not in (snap_old.current_topic or "")
    assert snap_old.last_turn_seq == 2
    assert row.last_turn_seq == 2

    # Reverse completion order: outage turn (seq=0, t1) finishes before recovered turn (seq=2, t2)
    row.current_topic = "初始装修预算"
    row.last_turn_seq = 1
    row.last_turn_at = t0
    row.version = 1
    snap_mid = adapter.record_turn(
        "u1",
        "c1",
        StatePointerTurnInput(
            user_text="换个话题，聊老房子租约",
            reply_text="老房子租约我听见了。",
            turn_seq=0,
            turn_at=t1,
        ),
    )
    assert "老房子" in (snap_mid.current_topic or "")
    assert snap_mid.last_turn_seq == 1  # preserved, never bumped past seq=2

    snap_final = adapter.record_turn(
        "u1",
        "c1",
        StatePointerTurnInput(
            user_text="换个话题，聊海边拍照计划",
            reply_text="海边拍照计划挺好的。",
            turn_seq=2,
            turn_at=t2,
        ),
    )
    assert "海边拍照" in (snap_final.current_topic or "")
    assert snap_final.last_turn_seq == 2


def test_domain_ack_only_reply_retains_unanswered_questions():
    s_ack = compute_next_state_pointer(
        None,
        StatePointerTurnInput(
            user_text="请帮我查一下火车票还有没有？",
            reply_text="我听见了。",
            turn_seq=1,
        ),
        user_id="u1",
        conversation_id="c1",
    )
    assert any("火车票" in item for item in s_ack.unanswered_items)

    s_multi_ack = compute_next_state_pointer(
        None,
        StatePointerTurnInput(
            user_text="请告诉我出发时间，再告诉我需要带哪些证件？",
            reply_text="我听见了",
            turn_seq=2,
        ),
        user_id="u1",
        conversation_id="c1",
    )
    assert len(s_multi_ack.unanswered_items) == 2
    assert any("出发时间" in item for item in s_multi_ack.unanswered_items)
    assert any("证件" in item for item in s_multi_ack.unanswered_items)

    s_partial = compute_next_state_pointer(
        None,
        StatePointerTurnInput(
            user_text="请告诉我出发时间，再告诉我需要带哪些证件？",
            reply_text="出发时间是明天早上八点。",
            turn_seq=3,
        ),
        user_id="u1",
        conversation_id="c1",
    )
    assert len(s_partial.unanswered_items) == 1
    assert "证件" in s_partial.unanswered_items[0]

    s_answered = compute_next_state_pointer(
        s_ack,
        StatePointerTurnInput(
            user_text="火车票呢？",
            reply_text="明天 G102 火车票还有二等座余票，可以在 12306 直接预订。",
            turn_seq=4,
        ),
        user_id="u1",
        conversation_id="c1",
    )
    assert s_answered.unanswered_items == ()


@pytest.mark.parametrize(
    ("questions", "reply", "expected"),
    [
        ("火车票还有没有？停车位还有没有？", "火车票还有。", ("停车位还有没有",)),
        ("火车票还有没有？停车位还有没有？", "还有。", ("火车票还有没有", "停车位还有没有")),
        ("火车票还有没有？停车位还有没有？", "火车票还有，停车位没有了。", ()),
        ("火车票还有没有？停车位还有没有？", "火车票还没查到，停车位还有。", ("火车票还有没有",)),
        ("火车票还有没有？停车位还有没有？", "火车票这件事我记下了，停车位还有。", ("火车票还有没有",)),
        ("火车票还有没有？", "你是问火车票还有没有。", ("火车票还有没有",)),
        ("火车票还有没有？", "火车票还有没有。", ("火车票还有没有",)),
        ("请告诉我出发时间。", "出发时间还有待确认。", ("出发时间",)),
        ("请告诉我出发时间。再告诉我返程时间。", "出发时间待确认，返程时间是周日八点。", ("出发时间",)),
        ("请告诉我出发时间。", "出发时间是明天早上八点。", ()),
    ],
)
def test_domain_resolves_only_substantively_answered_items(questions, reply, expected):
    def next_state(previous, user_text, reply_text):
        return compute_next_state_pointer(
            previous,
            StatePointerTurnInput(user_text=user_text, reply_text=reply_text),
            user_id="u1",
            conversation_id="c1",
        )

    assert next_state(None, questions, reply).unanswered_items == expected
    pending = next_state(None, questions, "我听见了。")
    assert next_state(pending, "嗯", reply).unanswered_items == expected


def test_domain_shared_place_word_does_not_mask_topic_switch():
    s1 = compute_next_state_pointer(
        None,
        StatePointerTurnInput(
            user_text="今天在整理医院复查报告。",
            reply_text="好的，整理完告诉我。",
            turn_seq=1,
        ),
        user_id="u1",
        conversation_id="c1",
    )
    assert s1.current_topic and "复查报告" in s1.current_topic

    # 仅共享通用地点词「医院」，实际已切到停车费话题
    s2 = compute_next_state_pointer(
        s1,
        StatePointerTurnInput(
            user_text="医院停车每小时多少钱？",
            reply_text="地面停车场每小时 8 元。",
            turn_seq=2,
        ),
        user_id="u1",
        conversation_id="c1",
    )
    assert s2.current_topic and "停车" in s2.current_topic
    assert "复查报告" not in s2.current_topic

    # 共享实质核心词「复查报告」仍判定为延续同一话题
    s_same = compute_next_state_pointer(
        s1,
        StatePointerTurnInput(
            user_text="这份复查报告里血常规偏高是什么意思？",
            reply_text="血常规偏高常见于轻度炎症，复诊时可以给医生看。",
            turn_seq=2,
        ),
        user_id="u1",
        conversation_id="c1",
    )
    assert s_same.current_topic == s1.current_topic


def test_whole_item_budget_projection_matches_between_public_state_and_model_payload(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.api.chat_dynamic import state_pointer_payload
    from app.db.models import ChatMessage, ChatStatePointer
    from app.db.session import SessionLocal
    from app.infra.chat_state import DbChatStateAdapter

    # 5 条完整问题在共享 600 字预算内全部整条保留
    five_items = [
        f"请帮我确认第{i}项旅行清单：出发时间、身份证件、常用药物和充电器是否都带齐了"
        for i in range(1, 6)
    ]
    topic, tone, projected = project_state_pointer_fields("准备周末带妈妈去杭州旅行", None, five_items)
    assert len(projected) == 5
    assert list(projected) == five_items
    rendered = f"{STATE_POINTER_HEADER}\n\n当前话题：{topic}\n情绪基调：未知\n尚未回应：{'；'.join(projected)}"
    assert len(rendered) <= MAX_STATE_POINTER_RENDER_CHARS

    # 极端超预算输入只保留完整条目，绝不在条目中间截断
    extreme_topic = "这是一段非常非常长的当前话题描述用来挤压预算" * 6
    extreme_tone = "焦虑紧张不安担忧" * 8
    extreme_items = [f"极长待回应事项编号{i}：" + ("确认详细步骤" * 12) for i in range(1, 6)]
    p_topic, p_tone, p_items = project_state_pointer_fields(extreme_topic, extreme_tone, extreme_items)
    assert len(p_items) < 5
    for idx, item in enumerate(p_items):
        assert item == extreme_items[idx][:80], "不得在条目中间截断"
    data_str = f"当前话题：{p_topic}\n情绪基调：{p_tone}\n尚未回应：{'；'.join(p_items)}"
    assert len(data_str) <= MAX_STATE_POINTER_DATA_CHARS

    # 落库后公开接口与模型出站载荷 100% 同构
    uid, headers = auth_headers("c12_proj")
    conv_id = str(uuid.uuid4())
    db = SessionLocal()
    try:
        db.add(
            ChatMessage(
                user_id=uid,
                conversation_id=conv_id,
                role="user",
                content="测试预算投影一致性",
                kind="user",
            )
        )
        db.add(
            ChatStatePointer(
                user_id=uid,
                conversation_id=conv_id,
                current_topic=extreme_topic[:120],
                emotional_tone=extreme_tone[:64],
                unanswered_items=extreme_items,
                last_turn_seq=1,
                version=1,
            )
        )
        db.commit()

        r_pub = client.get(f"/api/v1/chat/conversations/{conv_id}/state", headers=headers)
        assert r_pub.status_code == 200, r_pub.text
        pub = r_pub.json()["data"]
        model_in = state_pointer_payload(DbChatStateAdapter(db).get(uid, conv_id))
        assert pub["current_topic"] == model_in["current_topic"]
        assert pub["emotional_tone"] == model_in["emotional_tone"]
        assert pub["unanswered_items"] == model_in["unanswered_items"] == list(p_items)
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


def test_sequence_unavailable_does_not_break_sync_or_stream_chat(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.session import SessionLocal

    uid, headers = auth_headers("c12_seq_down")

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        msg = "正常回复，不受序列异常影响。"
        return AgentChatResult(text=msg, latency_ms=20, raw={"reply": msg})

    def _fake_stream(user_id: str, message: str, conversation_id: str, **kw):
        yield ("status", {"stage": "accepted"})
        yield ("delta", "流式正常回复。")
        yield ("done", {"reply": "流式正常回复。", "latency_ms": 20})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)
    monkeypatch.setattr("app.api.chat.stream_agent_chat", _fake_stream)

    db = SessionLocal()
    renamed = False
    try:
        db.execute(text("ALTER SEQUENCE chat_state_turn_seq RENAME TO chat_state_turn_seq_disabled_test"))
        db.commit()
        renamed = True

        # 序列不可用时，普通同步与流式聊天都必须返回 200 并正常入库
        r_sync = client.post(
            "/api/v1/chat/messages",
            json={"content": "这条普通聊天应该还能回复。"},
            headers=headers,
        )
        assert r_sync.status_code == 200, r_sync.text
        conv_id = r_sync.json()["data"]["conversation_id"]
        assert r_sync.json()["data"]["reply"]["text"] == "正常回复，不受序列异常影响。"

        r_stream = client.post(
            "/api/v1/chat/messages/stream",
            json={"conversation_id": conv_id, "content": "流式聊天也应该正常回复。"},
            headers=headers,
        )
        assert r_stream.status_code == 200, r_stream.text
        done_events = [p for ev, p in _parse_sse(r_stream.text) if ev == "done"]
        assert len(done_events) == 1
        assert done_events[0]["reply"]["text"] == "流式正常回复。"

        # 恢复序列后状态指针恢复正常写入
        db.execute(text("ALTER SEQUENCE chat_state_turn_seq_disabled_test RENAME TO chat_state_turn_seq"))
        db.commit()
        renamed = False

        r_after = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "周末去公园散步"},
            headers=headers,
        )
        assert r_after.status_code == 200, r_after.text
        assert r_after.json()["data"]["state_pointer"]["source"] == "conversation"
        assert "公园" in (r_after.json()["data"]["state_pointer"]["current_topic"] or "")
    finally:
        db.rollback()
        if renamed:
            db.execute(text("ALTER SEQUENCE chat_state_turn_seq_disabled_test RENAME TO chat_state_turn_seq"))
            db.commit()
        cleanup_user(db, uid)
        db.commit()
        db.close()


# ── 2. 鉴权 / 旧账号 / 缺状态 / 隔离 ────────────────────────────────────────


def test_state_endpoints_require_auth(client):
    assert client.get("/api/v1/chat/state").status_code == 401
    assert client.get(f"/api/v1/chat/conversations/{uuid.uuid4()}/state").status_code == 401


def test_new_and_legacy_account_missing_state_returns_honest_empty(client, auth_headers, cleanup_user):
    from app.db.models import ChatMessage
    from app.db.session import SessionLocal

    uid, headers = auth_headers("c12_legacy")
    db = SessionLocal()
    try:
        # 1) 全新账号：无消息无状态 -> 返回 200 + source=empty（不编造默认值）
        r0 = client.get("/api/v1/chat/state", headers=headers)
        assert r0.status_code == 200, r0.text
        d0 = r0.json()["data"]
        assert d0["source"] == "empty"
        assert d0["conversation_id"] is None
        assert d0["current_topic"] is None
        assert d0["emotional_tone"] is None
        assert d0["unanswered_items"] == []
        assert d0["version"] == 0

        # 2) 旧账号：迁移前已有 chat_messages，但无 chat_state_pointers 行
        legacy_conv = str(uuid.uuid4())
        db.add(
            ChatMessage(
                user_id=uid,
                conversation_id=legacy_conv,
                role="user",
                content="旧版本留下的一句对话",
                kind="user",
            )
        )
        db.commit()

        r1 = client.get("/api/v1/chat/state", headers=headers)
        assert r1.status_code == 200, r1.text
        d1 = r1.json()["data"]
        assert d1["conversation_id"] == legacy_conv
        assert d1["source"] == "empty"
        assert d1["current_topic"] is None
        assert d1["emotional_tone"] is None
        assert d1["unanswered_items"] == []

        r2 = client.get(f"/api/v1/chat/conversations/{legacy_conv}/state", headers=headers)
        assert r2.status_code == 200, r2.text
        assert r2.json()["data"] == d1

        r3 = client.get(f"/api/v1/chat/conversations/{legacy_conv}/messages", headers=headers)
        assert r3.status_code == 200, r3.text
        assert r3.json()["data"]["state_pointer"] == d1
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


# ── 3. 隔天/重启恢复 + 用户看到的状态、模型收到的状态、最后有效对话一致 ───────


def test_cross_day_and_restart_recovery_consistency_and_failed_turn_guard(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.session import SessionLocal
    from app.main import app
    from fastapi.testclient import TestClient

    uid, headers = auth_headers("c12_recover")
    injected_states: list[dict | None] = []
    replies = iter(
        [
            "换工作确实纠结，你现在更看重薪资还是工作节奏？",
            "明白，工作节奏更重要。已经记住了。",
            "周末带妈妈去医院复查记得带好既往检查单和医保卡。",
            "这条回复将被护栏拦截。",
            "好的，复查前的安排我都记着。",
        ]
    )

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        injected_states.append(kw.get("state_pointer"))
        text_reply = next(replies)
        return AgentChatResult(text=text_reply, latency_ms=100, raw={"reply": text_reply})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)
    db = SessionLocal()
    try:
        # Turn 1: Topic A + anxiety + AI open question
        r1 = client.post(
            "/api/v1/chat/messages",
            json={"content": "最近换工作好焦虑，不知道怎么选"},
            headers=headers,
        )
        assert r1.status_code == 200, r1.text
        conv_id = r1.json()["data"]["conversation_id"]
        sp1 = r1.json()["data"]["state_pointer"]
        assert "换工作" in sp1["current_topic"]
        assert sp1["emotional_tone"] == "焦虑"
        assert len(sp1["unanswered_items"]) == 1

        # Turn 2: Resolve unanswered item
        r2 = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "我更看重工作节奏，不想加班"},
            headers=headers,
        )
        assert r2.status_code == 200, r2.text
        assert injected_states[-1] == {
            "current_topic": sp1["current_topic"],
            "emotional_tone": "焦虑",
            "unanswered_items": sp1["unanswered_items"],
        }
        assert r2.json()["data"]["state_pointer"]["unanswered_items"] == []

        # Turn 3: Switch to Topic B (neutral factual -> emotional_tone MUST be None)
        r3 = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "换个话题，周末带妈妈去医院复查要准备什么？"},
            headers=headers,
        )
        assert r3.status_code == 200, r3.text
        sp3 = r3.json()["data"]["state_pointer"]
        assert "医院复查" in sp3["current_topic"]
        assert "换工作" not in sp3["current_topic"]
        assert sp3["emotional_tone"] is None
        assert sp3["unanswered_items"] == []

        # Turn 3.5: Agent failure MUST NOT corrupt state pointer
        def _fake_fail(*_a, **_kw):
            raise AgentServiceError("agent down", "unavailable", 502)

        monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_fail)
        r_fail = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "换个话题，随便聊聊天气"},
            headers=headers,
        )
        assert r_fail.status_code == 502
        monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

        # Turn 3.6: Guardrail rejection (422) MUST NOT corrupt state pointer
        monkeypatch.setattr(
            "app.api.chat.screen_generated",
            lambda _text, deep=True: {"pass": False, "detector": "rule"},
        )
        r_guard = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "换个话题，聊聊违规测试内容"},
            headers=headers,
        )
        assert r_guard.status_code == 422
        monkeypatch.setattr(
            "app.api.chat.screen_generated",
            lambda _text, deep=True: {"pass": True, "detector": "rule"},
        )

        # Simulate next-day (+2 days elapsed) + fresh TestClient (restart)
        two_days_ago = datetime.now(UTC) - timedelta(days=2)
        db.execute(
            text("UPDATE chat_messages SET created_at = :ts WHERE user_id = :u"),
            {"ts": two_days_ago, "u": uid},
        )
        db.execute(
            text("UPDATE chat_state_pointers SET last_turn_at = :ts, updated_at = :ts WHERE user_id = :u"),
            {"ts": two_days_ago, "u": uid},
        )
        db.commit()

        fresh_client = TestClient(app)
        # Normal product recovery entries: /chat/state, /conversations/{id}/state, /messages, /conversations
        st_primary = fresh_client.get("/api/v1/chat/state", headers=headers).json()["data"]
        st_conv = fresh_client.get(f"/api/v1/chat/conversations/{conv_id}/state", headers=headers).json()["data"]
        hist = fresh_client.get(f"/api/v1/chat/conversations/{conv_id}/messages", headers=headers).json()["data"]
        convs = fresh_client.get("/api/v1/chat/conversations", headers=headers).json()["data"]["conversations"]

        assert st_primary["conversation_id"] == conv_id
        assert st_primary == st_conv == hist["state_pointer"] == convs[0]["state_pointer"]
        assert st_primary["current_topic"] == sp3["current_topic"]
        assert st_primary["emotional_tone"] is None
        assert st_primary["unanswered_items"] == []

        # Next day turn: model receives EXACT state pointer user saw
        r4 = fresh_client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "好的谢谢"},
            headers=headers,
        )
        assert r4.status_code == 200, r4.text
        assert injected_states[-1] == {
            "current_topic": st_primary["current_topic"],
            "emotional_tone": st_primary["emotional_tone"],
            "unanswered_items": st_primary["unanswered_items"],
        }
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


# ── 4. 同步与流式路径完全一致 ───────────────────────────────────────────────


def test_sync_and_stream_paths_produce_identical_state_pointers(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.session import SessionLocal

    uid_sync, h_sync = auth_headers("c12_sync")
    uid_stream, h_stream = auth_headers("c12_stream")
    sync_injected: list[dict | None] = []
    stream_injected: list[dict | None] = []

    turns = [
        ("最近换工作好纠结，帮我查一下下周三体检带什么？", "换工作确实纠结，你现在更在意薪资还是工作节奏？"),
        ("我更在意工作节奏，体检带什么呢？", "工作节奏很重要。体检记得空腹，带身份证和医保卡。"),
        ("换个话题，明天去杭州东站坐高铁", "好的，明天杭州东站的高铁行程我记下了。"),
    ]
    sync_replies = iter(r for _, r in turns)
    stream_replies = iter(r for _, r in turns)

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        sync_injected.append(kw.get("state_pointer"))
        reply = next(sync_replies)
        return AgentChatResult(text=reply, latency_ms=50, raw={"reply": reply})

    def _fake_stream(user_id: str, message: str, conversation_id: str, **kw):
        stream_injected.append(kw.get("state_pointer"))
        reply = next(stream_replies)
        yield ("status", {"stage": "accepted"})
        yield ("delta", reply)
        yield ("done", {"reply": reply, "latency_ms": 50})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)
    monkeypatch.setattr("app.api.chat.stream_agent_chat", _fake_stream)

    db = SessionLocal()
    try:
        conv_sync = None
        conv_stream = None
        for user_msg, _ in turns:
            body_sync = {"content": user_msg}
            if conv_sync:
                body_sync["conversation_id"] = conv_sync
            rs = client.post("/api/v1/chat/messages", json=body_sync, headers=h_sync)
            assert rs.status_code == 200, rs.text
            conv_sync = rs.json()["data"]["conversation_id"]
            sp_sync = rs.json()["data"]["state_pointer"]

            body_stream = {"content": user_msg}
            if conv_stream:
                body_stream["conversation_id"] = conv_stream
            rt = client.post("/api/v1/chat/messages/stream", json=body_stream, headers=h_stream)
            assert rt.status_code == 200, rt.text
            done = [p for ev, p in _parse_sse(rt.text) if ev == "done"][0]
            conv_stream = done["conversation_id"]
            sp_stream = done["state_pointer"]

            for key in ("current_topic", "emotional_tone", "unanswered_items", "source", "version"):
                assert sp_sync[key] == sp_stream[key], f"sync vs stream mismatch on {key}"

        assert sync_injected == stream_injected

        final_sync = client.get("/api/v1/chat/state", headers=h_sync).json()["data"]
        final_stream = client.get("/api/v1/chat/state", headers=h_stream).json()["data"]
        for key in ("current_topic", "emotional_tone", "unanswered_items", "source", "version"):
            assert final_sync[key] == final_stream[key]
    finally:
        cleanup_user(db, uid_sync)
        cleanup_user(db, uid_stream)
        db.commit()
        db.close()


# ── 5. 并发与重试单调性（较早发起/晚完成请求不能把指针退回旧状态）─────────────


@pytest.mark.parametrize("older_finishes_first", [True, False])
def test_postgres_ingress_sequence_and_clock_keep_same_order(
    client, auth_headers, cleanup_user, monkeypatch, older_finishes_first
):
    from app.db.session import SessionLocal
    from app.infra.chat_state import DbChatStateAdapter

    uid, headers = auth_headers("c12_ingress")
    old_has_seq, release_clock = threading.Event(), threading.Event()
    new_at_agent = threading.Event()
    finish_old, finish_new = threading.Event(), threading.Event()
    take_sequence = DbChatStateAdapter.next_turn_seq
    sequences = []

    def pause_first_sequence(adapter):
        seq = take_sequence(adapter)
        sequences.append(seq)
        if len(sequences) == 1:
            old_has_seq.set()
            assert release_clock.wait(10), "first request could not resume clock sampling"
        return seq

    def respond(*, message, **_kwargs):
        if "老房子" in message:
            assert finish_old.wait(15)
        elif "海边" in message:
            new_at_agent.set()
            assert finish_new.wait(15)
        return AgentChatResult(text="收到。", latency_ms=1, raw={"reply": "收到。"})

    def send(message, conversation_id=None):
        data = {"content": message}
        if conversation_id is not None:
            data["conversation_id"] = conversation_id
        response = client.post("/api/v1/chat/messages", json=data, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    monkeypatch.setattr("app.api.chat.call_agent_chat", respond)
    with SessionLocal() as db, ThreadPoolExecutor(max_workers=2) as workers:
        try:
            conv_id = send("今天先整理搬家清单。")["conversation_id"]
            monkeypatch.setattr(DbChatStateAdapter, "next_turn_seq", pause_first_sequence)
            old = workers.submit(send, "换个话题，聊老房子租约", conv_id)
            assert old_has_seq.wait(5)
            new = workers.submit(send, "换个话题，聊海边拍照计划", conv_id)

            # Catch the second request at the ingress lock (or at the agent if it passed the lock).
            deadline = time.monotonic() + 5
            while not new_at_agent.is_set():
                waiting = db.execute(text("""
                    SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND NOT granted
                    AND classid = hashtext('chat_state_ingress')::oid AND objid = hashtext(:scope)::oid)
                """), {"scope": f"{uid}:{conv_id}"}).scalar_one()
                if waiting:
                    break
                assert time.monotonic() < deadline, "second request did not reach ingress"
                time.sleep(0.01)
            release_clock.set()
            assert new_at_agent.wait(5)

            first, second = ((old, finish_old), (new, finish_new)) if older_finishes_first else (
                (new, finish_new), (old, finish_old)
            )
            for request, release in (first, second):
                release.set()
                request.result(timeout=8)

            state = client.get(f"/api/v1/chat/conversations/{conv_id}/state", headers=headers).json()["data"]
            assert "海边" in state["current_topic"]
            assert state["last_turn_seq"] == sequences[1] > sequences[0]
            assert DbChatStateAdapter(db).get(uid, conv_id).last_reply_message_id == new.result()["reply"]["id"]
        finally:
            for event in (release_clock, finish_old, finish_new):
                event.set()
            workers.shutdown(wait=True)
            db.rollback()
            cleanup_user(db, uid)
            db.commit()


def test_concurrent_out_of_order_and_retry_never_regress_pointer(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.session import SessionLocal
    from app.infra.chat_state import DbChatStateAdapter
    from app.main import app
    from fastapi.testclient import TestClient

    uid, headers = auth_headers("c12_conc")
    req1_entered = threading.Event()
    release_req1 = threading.Event()

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        if "话题甲" in message:
            req1_entered.set()
            assert release_req1.wait(timeout=10.0), "timed out waiting for release_req1"
            return AgentChatResult(text="话题甲的延迟回复", latency_ms=200, raw={"reply": "话题甲的延迟回复"})
        return AgentChatResult(text="话题乙的快速回复", latency_ms=20, raw={"reply": "话题乙的快速回复"})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

    db = SessionLocal()
    try:
        # Establish conversation first so both concurrent turns target the same conversation
        seed = client.post("/api/v1/chat/messages", json={"content": "先聊聊初始话题装修预算"}, headers=headers)
        assert seed.status_code == 200, seed.text
        conv_id = seed.json()["data"]["conversation_id"]

        results: dict[str, dict] = {}

        def _run_slow_req1():
            c1 = TestClient(app)
            r = c1.post(
                "/api/v1/chat/messages",
                json={"conversation_id": conv_id, "content": "换个话题，聊聊话题甲老房子维修，好焦虑"},
                headers=headers,
            )
            results["req1"] = {"status": r.status_code, "body": r.json()}

        t1 = threading.Thread(target=_run_slow_req1)
        t1.start()
        assert req1_entered.wait(timeout=5.0), "req1 did not reach agent call"

        # Req 2 starts AFTER Req 1's user_row & turn_seq are allocated, and finishes FIRST!
        r2 = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "换个话题，聊聊话题乙周末去海边"},
            headers=headers,
        )
        assert r2.status_code == 200, r2.text
        sp2 = r2.json()["data"]["state_pointer"]
        assert "海边" in sp2["current_topic"]
        assert sp2["emotional_tone"] is None
        seq2 = sp2["last_turn_seq"]

        # Now let slow Req 1 complete AFTER Req 2 already committed Topic B!
        release_req1.set()
        t1.join(timeout=10.0)
        assert results["req1"]["status"] == 200

        # Pointer MUST remain on Topic B (NOT regressed to Topic A / 焦虑)!
        stored = client.get(f"/api/v1/chat/conversations/{conv_id}/state", headers=headers).json()["data"]
        assert "海边" in stored["current_topic"]
        assert "老房子" not in stored["current_topic"]
        assert stored["emotional_tone"] is None
        assert stored["last_turn_seq"] == seq2

        # Direct stale retry with an older turn_seq also cannot regress pointer
        adapter = DbChatStateAdapter(db)
        retried = adapter.record_turn(
            uid,
            conv_id,
            StatePointerTurnInput(
                user_text="换个话题，旧重试内容好生气",
                reply_text="旧重试回复",
                turn_seq=seq2 - 1,
                turn_at=datetime.now(UTC),
            ),
        )
        assert retried.current_topic == stored["current_topic"]
        assert retried.emotional_tone is None
        assert retried.last_turn_seq == seq2
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


def test_sequence_recovery_older_outage_request_never_overwrites_newer_state(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.session import SessionLocal
    from app.main import app
    from fastapi.testclient import TestClient

    uid, headers = auth_headers("c12_seq_race")
    old_entered = threading.Event()
    release_old = threading.Event()

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        if "老房子租约" in message:
            old_entered.set()
            assert release_old.wait(timeout=10.0), "timed out waiting for release_old"
            return AgentChatResult(text="老房子租约我听见了。", latency_ms=120, raw={"reply": "老房子租约我听见了。"})
        return AgentChatResult(text="海边拍照计划挺好的。", latency_ms=20, raw={"reply": "海边拍照计划挺好的。"})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

    db = SessionLocal()
    renamed = False
    try:
        seed = client.post("/api/v1/chat/messages", json={"content": "先聊聊初始话题装修预算"}, headers=headers)
        assert seed.status_code == 200, seed.text
        conv_id = seed.json()["data"]["conversation_id"]

        # 1) 序列不可用期间，较早请求入站（拿不到入站序号，仅记录服务器入站时钟）
        db.execute(text("ALTER SEQUENCE chat_state_turn_seq RENAME TO chat_state_turn_seq_race_disabled"))
        db.commit()
        renamed = True

        old_result: dict[str, object] = {}

        def _run_older_outage_req():
            c1 = TestClient(app)
            r = c1.post(
                "/api/v1/chat/messages",
                json={"conversation_id": conv_id, "content": "换个话题，聊老房子租约"},
                headers=headers,
            )
            old_result["status"] = r.status_code
            old_result["body"] = r.json()

        t_old = threading.Thread(target=_run_older_outage_req)
        t_old.start()
        assert old_entered.wait(timeout=5.0), "older outage request did not reach agent call"

        # 2) 序列恢复后，较新请求入站并先提交「海边拍照」
        db.execute(text("ALTER SEQUENCE chat_state_turn_seq_race_disabled RENAME TO chat_state_turn_seq"))
        db.commit()
        renamed = False

        r_new = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "换个话题，聊海边拍照计划"},
            headers=headers,
        )
        assert r_new.status_code == 200, r_new.text
        sp_new = r_new.json()["data"]["state_pointer"]
        assert "海边拍照" in (sp_new["current_topic"] or "")
        seq_new = sp_new["last_turn_seq"]
        assert seq_new > 0

        # 3) 较早请求随后完成：不得补领更大序号，更不得把「海边拍照」回滚成「老房子租约」
        release_old.set()
        t_old.join(timeout=10.0)
        assert old_result["status"] == 200

        stored = client.get(f"/api/v1/chat/conversations/{conv_id}/state", headers=headers).json()["data"]
        assert "海边拍照" in (stored["current_topic"] or "")
        assert "老房子" not in (stored["current_topic"] or "")
        assert stored["last_turn_seq"] == seq_new
    finally:
        db.rollback()
        if renamed:
            db.execute(text("ALTER SEQUENCE chat_state_turn_seq_race_disabled RENAME TO chat_state_turn_seq"))
            db.commit()
        cleanup_user(db, uid)
        db.commit()
        db.close()


# ── 6. 两用户交错隔离 + 跨用户 404 + 注销清理 ─────────────────────────────────


def test_two_users_interleaved_isolation_and_account_purge(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.session import SessionLocal
    from app.domain.memory.purge import purge_memory_layers

    uid_a, h_a = auth_headers("c12_ua")
    uid_b, h_b = auth_headers("c12_ub")
    seen_by_user: dict[str, list[dict | None]] = {uid_a: [], uid_b: []}

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        seen_by_user[user_id].append(kw.get("state_pointer"))
        return AgentChatResult(text="收到，我听着。", latency_ms=20, raw={"reply": "收到，我听着。"})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

    db = SessionLocal()
    try:
        ra1 = client.post("/api/v1/chat/messages", json={"content": "最近在忙搬家打包，好疲惫"}, headers=h_a)
        rb1 = client.post("/api/v1/chat/messages", json={"content": "周末想给爸爸买茶叶"}, headers=h_b)
        assert ra1.status_code == 200 and rb1.status_code == 200
        conv_a = ra1.json()["data"]["conversation_id"]
        conv_b = rb1.json()["data"]["conversation_id"]

        # IDOR protection: User A cannot read User B's conversation state (404)
        assert client.get(f"/api/v1/chat/conversations/{conv_b}/state", headers=h_a).status_code == 404
        assert client.get(f"/api/v1/chat/conversations/{conv_a}/state", headers=h_b).status_code == 404

        # Interleaved second turns: each user's model receives ONLY their own pointer
        ra2 = client.post("/api/v1/chat/messages", json={"conversation_id": conv_a, "content": "嗯好的"}, headers=h_a)
        rb2 = client.post("/api/v1/chat/messages", json={"conversation_id": conv_b, "content": "嗯好的"}, headers=h_b)
        assert ra2.status_code == 200 and rb2.status_code == 200

        assert "搬家" in (seen_by_user[uid_a][-1]["current_topic"] or "")
        assert seen_by_user[uid_a][-1]["emotional_tone"] == "疲惫"
        assert "茶叶" in (seen_by_user[uid_b][-1]["current_topic"] or "")
        assert seen_by_user[uid_b][-1]["emotional_tone"] is None

        # Account purge cleans up chat_state_pointers for uid_a without touching uid_b
        counts = purge_memory_layers(db, uid_a)
        db.commit()
        assert counts["chat_state_pointers"] == 1
        assert client.get("/api/v1/chat/state", headers=h_a).json()["data"]["source"] == "empty"
        assert "茶叶" in (client.get("/api/v1/chat/state", headers=h_b).json()["data"]["current_topic"] or "")
    finally:
        cleanup_user(db, uid_a)
        cleanup_user(db, uid_b)
        db.commit()
        db.close()
