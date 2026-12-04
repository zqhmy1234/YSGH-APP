"""C-10 未完成钩子账后端验收与回归测试。

覆盖全部核心验收红线：
  1. 三类事项（用户待办 / 助手答应跟进 / 悬着未决）凭证据入账、归属正确；重复输入不新增；
     有明确完成或取消证据时关闭，后续轮次撤出注入（否定未完成不得误关）；
  2. 固定测试时间与时区，用「下周三提醒你陪阿姨复查」入账；隔天重开后保留原定日期、阿姨与复查事项；
  3. 注入预算每轮完整块 <= 300 字，按完整条目投影，多条超预算时绝不截断单条；
  4. 同步（POST /messages）与流式（POST /messages/stream）一致；两用户交错隔离与越权 404；
  5. 旧账号无记录诚实返回空并正常聊天；账号注销 purge 清理 chat_unfinished_hooks；
     护栏拦截 / Agent 失败 / hidden / care_observation 不污染用户可见钩子账。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.domain.chat.unfinished_hooks import (
    MAX_UNFINISHED_HOOKS_CHARS,
    UNFINISHED_HOOKS_HEADER,
    HookTurnInput,
    UnfinishedHookItem,
    extract_turn_hook_plan,
    format_hook_prompt_line,
    project_unfinished_hooks,
    render_unfinished_hooks_block,
    resolve_chinese_due_date,
)
from app.services.external.agent import AgentChatResult, AgentServiceError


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


# ── 1. L1 Domain 纯规则单测（零 DB 依赖）──────────────────────────────────────


def test_domain_three_hook_kinds_evidence_ownership_and_non_hook_rejection():
    ref = date(2026, 12, 4)  # Friday

    # 1) 用户说要做的事 -> user_todo / owner=user
    p_todo = extract_turn_hook_plan(
        [],
        HookTurnInput(
            user_text="明天我要给老爸寄降压药。",
            reply_text="好的，注意核对地址。",
            reference_date=ref,
        ),
    )
    assert len(p_todo.candidates) == 1
    c_todo = p_todo.candidates[0]
    assert c_todo.kind == "user_todo"
    assert c_todo.owner == "user"
    assert c_todo.target == "老爸"
    assert c_todo.due_date == date(2026, 12, 5)
    assert "降压药" in c_todo.summary

    # 2) 助手已答应跟进的事 -> assistant_followup / owner=assistant
    p_follow = extract_turn_hook_plan(
        [],
        HookTurnInput(
            user_text="怕下周太忙忘了复查。",
            reply_text="好，下周三提醒你陪阿姨复查。",
            reference_date=ref,
        ),
    )
    assert len(p_follow.candidates) == 1
    c_follow = p_follow.candidates[0]
    assert c_follow.kind == "assistant_followup"
    assert c_follow.owner == "assistant"
    assert c_follow.target == "阿姨"
    assert c_follow.due_date == date(2026, 12, 9)
    assert "阿姨" in c_follow.summary and "复查" in c_follow.summary

    # 3) 尚未有结果、悬着的事 -> pending_outcome / owner=shared
    p_pending = extract_turn_hook_plan(
        [],
        HookTurnInput(
            user_text="上周的面试还在等结果，心里一直悬着。",
            reply_text="等消息确实挺熬人的。",
            reference_date=ref,
        ),
    )
    assert len(p_pending.candidates) == 1
    c_pending = p_pending.candidates[0]
    assert c_pending.kind == "pending_outcome"
    assert c_pending.owner == "shared"
    assert "面试" in c_pending.summary

    # 非钩子内容（寒暄 / C-12 纯收悉 / 已完成陈述 / 助手明确拒绝）不得误入账
    for u_txt, r_txt in (
        ("你好呀", "你好，今天过得怎么样？"),
        ("请帮我查一下火车票还有没有？", "火车票这件事我记下了。"),
        ("昨天已经去医院复查完了。", "复查完就踏实多了。"),
        ("下周三提醒我陪阿姨复查。", "抱歉，目前暂不支持提醒功能。"),
    ):
        plan = extract_turn_hook_plan(
            [],
            HookTurnInput(user_text=u_txt, reply_text=r_txt, reference_date=ref),
        )
        assert plan.candidates == (), f"不应入账: ({u_txt}, {r_txt}) -> {plan.candidates}"


def test_domain_fixed_time_timezone_next_wednesday_aunt_checkup():
    sh_tz = ZoneInfo("Asia/Shanghai")
    # 2026-12-04 10:00 Asia/Shanghai (Friday) -> 下周三 = 2026-12-09
    assert resolve_chinese_due_date("下周三提醒你陪阿姨复查", date(2026, 12, 4)) == date(2026, 12, 9)
    # UTC 2026-12-04 18:00 == Asia/Shanghai 2026-12-05 (Saturday) -> 下周三仍为 2026-12-09
    utc_late = datetime(2026, 12, 4, 18, 0, tzinfo=UTC)
    assert utc_late.astimezone(sh_tz).date() == date(2026, 12, 5)
    assert resolve_chinese_due_date("下周三提醒你陪阿姨复查", utc_late.astimezone(sh_tz).date()) == date(2026, 12, 9)
    # 跨周到周一 2026-12-07 时，「下周三」对应 2026-12-16（证明必须落定绝对日期，不能存相对词）
    assert resolve_chinese_due_date("下周三提醒你陪阿姨复查", date(2026, 12, 7)) == date(2026, 12, 16)

    # 同一轮用户与助手同时提到「下周三陪阿姨复查」必须去重合并为 1 条
    plan_both = extract_turn_hook_plan(
        [],
        HookTurnInput(
            user_text="下周三我要陪阿姨复查，别让我忘了。",
            reply_text="好的，下周三提醒你陪阿姨复查。",
            reference_date=date(2026, 12, 4),
        ),
    )
    assert len(plan_both.candidates) == 1
    c = plan_both.candidates[0]
    assert c.kind == "assistant_followup"
    assert c.evidence_source == "both"
    assert c.due_date == date(2026, 12, 9)
    assert c.target == "阿姨"
    assert "复查" in c.summary


def test_domain_closure_negation_guard_reschedule_and_isolation():
    ref = date(2026, 12, 5)
    h_aunt = UnfinishedHookItem(
        id="h1",
        user_id="u1",
        kind="assistant_followup",
        owner="assistant",
        status="open",
        summary="陪阿姨复查",
        target="阿姨",
        due_date=date(2026, 12, 9),
        dedupe_key="阿姨|复查阿姨陪|2026-12-09",
        evidence_source="both",
        evidence_text="下周三提醒你陪阿姨复查",
    )
    h_interview = UnfinishedHookItem(
        id="h2",
        user_id="u1",
        kind="pending_outcome",
        owner="shared",
        status="open",
        summary="面试还在等结果",
        target=None,
        due_date=None,
        dedupe_key="|在果结等试面|none",
        evidence_source="user",
        evidence_text="面试还在等结果",
    )

    # 1) 否定未完成/切换话题不得关闭任何钩子
    for text in ("陪阿姨复查还没做完呢。", "面试结果还没出来。", "换个话题，今天中午吃了面条。"):
        p = extract_turn_hook_plan(
            [h_aunt, h_interview],
            HookTurnInput(user_text=text, reply_text="好的，我知道了。", reference_date=ref),
        )
        assert p.closures == (), f"不应关闭钩子: {text} -> {p.closures}"

    # 2) 完成陪阿姨复查：只关闭 h1，保留 h2
    p_done = extract_turn_hook_plan(
        [h_aunt, h_interview],
        HookTurnInput(
            user_text="陪阿姨复查已经做完了，医生说恢复得不错。",
            reply_text="太好了，辛苦你了。",
            reference_date=ref,
        ),
    )
    assert len(p_done.closures) == 1
    assert p_done.closures[0].hook_id == "h1"
    assert p_done.closures[0].status == "completed"
    assert p_done.candidates == ()

    # 3) 取消陪阿姨复查：只关闭 h1 为 cancelled，保留 h2
    p_cancel = extract_turn_hook_plan(
        [h_aunt, h_interview],
        HookTurnInput(
            user_text="陪阿姨复查取消了，不用提醒了。",
            reply_text="好的，那这件事我就不提醒你了。",
            reference_date=ref,
        ),
    )
    assert len(p_cancel.closures) == 1
    assert p_cancel.closures[0].hook_id == "h1"
    assert p_cancel.closures[0].status == "cancelled"

    # 4) 改期：生成 reschedule 而非重复新增或误关
    p_resched = extract_turn_hook_plan(
        [h_aunt, h_interview],
        HookTurnInput(
            user_text="陪阿姨复查改到下周五了。",
            reply_text="好的，我把时间更新到下周五。",
            reference_date=date(2026, 12, 4),
        ),
    )
    assert p_resched.closures == ()
    assert len(p_resched.reschedules) == 1
    assert p_resched.reschedules[0].hook_id == "h1"
    assert p_resched.reschedules[0].due_date == date(2026, 12, 11)


def test_domain_300_char_whole_item_budget_projection():
    base_ts = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    many_hooks = [
        UnfinishedHookItem(
            id=f"h-{i}",
            user_id="u1",
            kind="assistant_followup" if i % 3 == 0 else ("user_todo" if i % 3 == 1 else "pending_outcome"),
            owner="assistant" if i % 3 == 0 else ("user" if i % 3 == 1 else "shared"),
            status="open",
            summary=f"第{i}项跨天待跟进事项：确认医院复查预约与检查资料准备齐全",
            target="阿姨",
            due_date=date(2026, 12, 5) + timedelta(days=i),
            dedupe_key=f"k-{i}",
            evidence_source="user",
            evidence_text=f"证据 {i}",
            updated_at=base_ts + timedelta(minutes=i),
        )
        for i in range(1, 11)
    ]

    projected = project_unfinished_hooks(many_hooks)
    assert 1 <= len(projected) < len(many_hooks), "超预算时应按完整条目裁掉尾部"
    block = render_unfinished_hooks_block(many_hooks)
    assert block.startswith(UNFINISHED_HOOKS_HEADER)
    assert len(block) <= MAX_UNFINISHED_HOOKS_CHARS, f"注入块超 300 字上限: {len(block)}"
    rendered_lines = block.split("\n\n", 1)[1].splitlines()
    assert len(rendered_lines) == len(projected)
    for item, line in zip(projected, rendered_lines, strict=True):
        assert line == format_hook_prompt_line(item), "必须按完整条目投影，不得在条目中间截断"
        assert not line.endswith("…")

    # 全部关闭后渲染为空字符串（撤出上下文）
    assert render_unfinished_hooks_block([]) == ""
    closed_only = [many_hooks[0].model_copy(update={"status": "completed"})]
    assert render_unfinished_hooks_block(closed_only) == ""


# ── 2. 鉴权 / 旧账号兼容 ──────────────────────────────────────────────────────


def test_hooks_endpoints_require_auth_and_legacy_account_honest_empty(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.models import ChatMessage
    from app.db.session import SessionLocal

    assert client.get("/api/v1/chat/hooks").status_code == 401
    assert client.post(f"/api/v1/chat/hooks/{uuid.uuid4()}/close", json={"status": "completed"}).status_code == 401

    uid, headers = auth_headers("c10_legacy")

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        return AgentChatResult(text="你好，我在听。", latency_ms=20, raw={"reply": "你好，我在听。"})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

    db = SessionLocal()
    try:
        # 新账号无记录 -> 诚实返回 empty
        r0 = client.get("/api/v1/chat/hooks", headers=headers)
        assert r0.status_code == 200, r0.text
        assert r0.json()["data"] == {"source": "empty", "total_open": 0, "injected_count": 0, "items": []}

        # 旧账号：已有历史 chat_messages 但无 chat_unfinished_hooks 行 -> 仍正常读取并聊天
        legacy_conv = str(uuid.uuid4())
        db.add(
            ChatMessage(
                user_id=uid,
                conversation_id=legacy_conv,
                role="user",
                content="旧版本留下的一句历史消息",
                kind="user",
            )
        )
        db.commit()

        r1 = client.get("/api/v1/chat/hooks", headers=headers)
        assert r1.status_code == 200, r1.text
        assert r1.json()["data"]["source"] == "empty"

        r_chat = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": legacy_conv, "content": "你好呀"},
            headers=headers,
        )
        assert r_chat.status_code == 200, r_chat.text
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


# ── 3. 跨天固定时间/时区「下周三提醒你陪阿姨复查」+ 去重 + 关闭撤出 + 失败隔离 ───


def test_cross_day_aunt_checkup_fixed_tz_reopen_dedup_and_close_withdrawal(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.core.config import settings
    from app.db.session import SessionLocal
    from app.main import app
    from fastapi.testclient import TestClient

    uid, headers = auth_headers("c10_aunt")
    sh_tz = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(settings, "app_local_tz", "Asia/Shanghai")

    # 固定入账时刻：2026-12-04 10:00 Asia/Shanghai（周五）-> 下周三必为 2026-12-09
    clock = {"now": datetime(2026, 12, 4, 10, 0, tzinfo=sh_tz)}
    monkeypatch.setattr("app.core.timeutil.local_now", lambda: clock["now"])

    injected_hooks_log: list[dict | None] = []
    replies = iter(
        [
            "好，下周三提醒你陪阿姨复查。",
            "放心，下周三提醒你陪阿姨复查，我记着呢。",
            "午饭吃面条挺暖胃的。",
            "这条回复将被护栏拦截。",
            "系统转述观察，不应污染钩子账。",
            "早安，记得下周三陪阿姨复查哦。",
            "太好了，陪阿姨复查顺利做完就放心了。",
            "好的，今天天气不错。",
        ]
    )

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        injected_hooks_log.append(kw.get("unfinished_hooks"))
        txt = next(replies)
        return AgentChatResult(text=txt, latency_ms=30, raw={"reply": txt})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

    db = SessionLocal()
    try:
        # Turn 1: 入账「下周三提醒你陪阿姨复查」
        r1 = client.post(
            "/api/v1/chat/messages",
            json={"content": "下周三提醒你陪阿姨复查"},
            headers=headers,
        )
        assert r1.status_code == 200, r1.text
        conv_id = r1.json()["data"]["conversation_id"]

        h1 = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]
        assert h1["source"] == "ledger"
        assert h1["total_open"] == 1
        assert h1["injected_count"] == 1
        item = h1["items"][0]
        assert item["kind"] == "assistant_followup"
        assert item["owner"] == "assistant"
        assert item["due_date"] == "2026-12-09"
        assert item["target"] == "阿姨"
        assert "阿姨" in item["summary"] and "复查" in item["summary"]

        # Turn 2: 重复输入不新增重复事项（mention_count 递增）
        r2 = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "下周三提醒你陪阿姨复查"},
            headers=headers,
        )
        assert r2.status_code == 200, r2.text
        assert injected_hooks_log[-1] == {
            "items": [
                {
                    "kind": "assistant_followup",
                    "owner": "assistant",
                    "summary": item["summary"],
                    "target": "阿姨",
                    "due_date": "2026-12-09",
                }
            ]
        }
        h2 = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]
        assert h2["total_open"] == 1
        assert h2["items"][0]["mention_count"] == 2

        # Turn 3: 切换话题不丢失跨天钩子（与 C-12 状态指针切话题互不干扰）
        r3 = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "换个话题，今天中午吃了牛肉面。"},
            headers=headers,
        )
        assert r3.status_code == 200, r3.text
        assert client.get("/api/v1/chat/hooks", headers=headers).json()["data"]["total_open"] == 1

        # Turn 3.5: Agent 失败与护栏拦截不得污染钩子账
        def _fake_fail(*_a, **_kw):
            raise AgentServiceError("agent down", "unavailable", 502)

        monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_fail)
        assert (
            client.post(
                "/api/v1/chat/messages",
                json={"conversation_id": conv_id, "content": "明天我要买一箱苹果。"},
                headers=headers,
            ).status_code
            == 502
        )
        monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

        monkeypatch.setattr(
            "app.api.chat.screen_generated",
            lambda _text, deep=True: {"pass": False, "detector": "rule"},
        )
        assert (
            client.post(
                "/api/v1/chat/messages",
                json={"conversation_id": conv_id, "content": "明天我要买一箱橘子。"},
                headers=headers,
            ).status_code
            == 422
        )
        monkeypatch.setattr(
            "app.api.chat.screen_generated",
            lambda _text, deep=True: {"pass": True, "detector": "rule"},
        )
        # 内部 hidden 观察不写入钩子账（模拟 care 调度不走普通接口权限时直接调 helper）
        from app.api.chat_dynamic import record_turn_hooks_safe
        from app.infra.unfinished_hooks import DbUnfinishedHookAdapter

        record_turn_hooks_safe(
            DbUnfinishedHookAdapter(db),
            user_id=uid,
            conversation_id=conv_id,
            user_message_id=str(uuid.uuid4()),
            reply_message_id=str(uuid.uuid4()),
            user_text="明天我要去银行办卡。",
            reply_text=next(replies),
            hidden=True,
        )
        assert client.get("/api/v1/chat/hooks", headers=headers).json()["data"]["total_open"] == 1

        # 隔天跨周重开：时间推进到下周一 2026-12-07 09:00 Asia/Shanghai + 全新 TestClient
        clock["now"] = datetime(2026, 12, 7, 9, 0, tzinfo=sh_tz)
        fresh_client = TestClient(app)

        r_reopen = fresh_client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "早安"},
            headers=headers,
        )
        assert r_reopen.status_code == 200, r_reopen.text
        reopen_injected = injected_hooks_log[-1]
        assert reopen_injected is not None and len(reopen_injected["items"]) == 1
        assert reopen_injected["items"][0]["due_date"] == "2026-12-09", "隔天跨周后原定日期不得漂移"
        assert reopen_injected["items"][0]["target"] == "阿姨"
        assert "复查" in reopen_injected["items"][0]["summary"]

        # Turn 5: 明确完成证据关闭钩子
        r_done = fresh_client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "陪阿姨复查已经做完了，医生说一切正常。"},
            headers=headers,
        )
        assert r_done.status_code == 200, r_done.text
        h_after = fresh_client.get("/api/v1/chat/hooks", headers=headers).json()["data"]
        assert h_after["total_open"] == 0
        assert h_after["items"] == []
        h_all = fresh_client.get("/api/v1/chat/hooks?status=all", headers=headers).json()["data"]
        assert len(h_all["items"]) == 1 and h_all["items"][0]["status"] == "completed"

        # Turn 6: 后续轮次注入中彻底撤出已关闭钩子
        r_next = fresh_client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "今天天气真好"},
            headers=headers,
        )
        assert r_next.status_code == 200, r_next.text
        assert injected_hooks_log[-1] == {"items": []}
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


# ── 4. 同步与流式完全一致 + 多条超预算 300 字整条投影 ─────────────────────────


def test_sync_and_stream_paths_share_identical_hook_ledger_and_budget_cap(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.core.config import settings
    from app.db.models import ChatUnfinishedHook
    from app.db.session import SessionLocal

    uid_sync, h_sync = auth_headers("c10_sync")
    uid_stream, h_stream = auth_headers("c10_stream")
    sh_tz = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(settings, "app_local_tz", "Asia/Shanghai")
    monkeypatch.setattr("app.core.timeutil.local_now", lambda: datetime(2026, 12, 4, 10, 0, tzinfo=sh_tz))

    sync_injected: list[dict | None] = []
    stream_injected: list[dict | None] = []

    turns = [
        ("明天我要给老爸寄降压药。", "好的，明天给老爸寄降压药记得核对快递单号。"),
        ("下周三提醒你陪阿姨复查", "放心，下周三提醒你陪阿姨复查。"),
        ("上周五的面试还在等结果，心里悬着。", "等面试结果确实让人惦记，我陪你一起等消息。"),
        ("下周三提醒你陪阿姨复查", "好，下周三提醒你陪阿姨复查。"),
        ("给老爸寄降压药已经寄出了。", "给老爸寄出降压药就踏实多了。"),
        ("陪阿姨复查取消了，不用提醒了。", "好的，陪阿姨复查这件事已经不再提醒。"),
        ("嗯好的", "我在。"),
    ]
    sync_replies = iter(r for _, r in turns)
    stream_replies = iter(r for _, r in turns)

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        sync_injected.append(kw.get("unfinished_hooks"))
        txt = next(sync_replies)
        return AgentChatResult(text=txt, latency_ms=20, raw={"reply": txt})

    def _fake_stream(user_id: str, message: str, conversation_id: str, **kw):
        stream_injected.append(kw.get("unfinished_hooks"))
        txt = next(stream_replies)
        yield ("status", {"stage": "accepted"})
        yield ("delta", txt)
        yield ("done", {"reply": txt, "latency_ms": 20})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)
    monkeypatch.setattr("app.api.chat.stream_agent_chat", _fake_stream)

    db = SessionLocal()
    try:
        conv_sync = None
        conv_stream = None
        for user_msg, _ in turns:
            bs = {"content": user_msg}
            if conv_sync:
                bs["conversation_id"] = conv_sync
            rs = client.post("/api/v1/chat/messages", json=bs, headers=h_sync)
            assert rs.status_code == 200, rs.text
            conv_sync = rs.json()["data"]["conversation_id"]

            bt = {"content": user_msg}
            if conv_stream:
                bt["conversation_id"] = conv_stream
            rt = client.post("/api/v1/chat/messages/stream", json=bt, headers=h_stream)
            assert rt.status_code == 200, rt.text
            done = [p for ev, p in _parse_sse(rt.text) if ev == "done"][0]
            conv_stream = done["conversation_id"]

        assert sync_injected == stream_injected
        # 末轮只剩 pending_outcome（面试等结果），已完成与已取消的两条已撤出
        assert len(sync_injected[-1]["items"]) == 1
        assert sync_injected[-1]["items"][0]["kind"] == "pending_outcome"
        assert "面试" in sync_injected[-1]["items"][0]["summary"]

        # 验证写入 10 条长钩子后，实际注入与公开投影均严格 <= 300 字、整条不截断
        for i in range(1, 11):
            db.add(
                ChatUnfinishedHook(
                    user_id=uid_sync,
                    kind="user_todo",
                    owner="user",
                    status="open",
                    summary=f"第{i}项跨天核对：陪阿姨去医院复查并带好医保卡与检查单",
                    target="阿姨",
                    due_date=date(2026, 12, 5) + timedelta(days=i),
                    dedupe_key=f"budget-test-{i}",
                    evidence_source="user",
                    evidence_text=f"预算压测条目 {i}",
                )
            )
        db.commit()

        from app.api.chat_dynamic import unfinished_hooks_payload
        from app.infra.unfinished_hooks import DbUnfinishedHookAdapter

        open_rows = DbUnfinishedHookAdapter(db).list_hooks(uid_sync, include_closed=False)
        payload = unfinished_hooks_payload(open_rows)
        rendered = render_unfinished_hooks_block(open_rows)
        assert len(rendered) <= MAX_UNFINISHED_HOOKS_CHARS
        assert len(payload["items"]) < len(open_rows)
        pub_injected = client.get("/api/v1/chat/hooks", headers=h_sync).json()["data"]["injected_count"]
        assert len(payload["items"]) == pub_injected
    finally:
        db.rollback()
        cleanup_user(db, uid_sync)
        cleanup_user(db, uid_stream)
        db.commit()
        db.close()


# ── 5. 两用户交错隔离 + 越权关闭 404 + 手动关闭撤出 + 注销 purge ──────────────


def test_two_users_interleaved_hook_isolation_idor_and_purge(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.core.config import settings
    from app.db.session import SessionLocal
    from app.domain.memory.purge import purge_memory_layers

    uid_a, h_a = auth_headers("c10_ua")
    uid_b, h_b = auth_headers("c10_ub")
    sh_tz = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(settings, "app_local_tz", "Asia/Shanghai")
    monkeypatch.setattr("app.core.timeutil.local_now", lambda: datetime(2026, 12, 4, 10, 0, tzinfo=sh_tz))

    seen_by_user: dict[str, list[dict | None]] = {uid_a: [], uid_b: []}

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        seen_by_user[user_id].append(kw.get("unfinished_hooks"))
        if "阿姨" in message:
            txt = "好，下周三提醒你陪阿姨复查。"
        elif "合同" in message:
            txt = "好的，记得周末核对租房合同。"
        else:
            txt = "收到，我在。"
        return AgentChatResult(text=txt, latency_ms=20, raw={"reply": txt})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

    db = SessionLocal()
    try:
        ra1 = client.post("/api/v1/chat/messages", json={"content": "下周三提醒你陪阿姨复查"}, headers=h_a)
        rb1 = client.post("/api/v1/chat/messages", json={"content": "这周六我要去整理租房合同。"}, headers=h_b)
        assert ra1.status_code == 200 and rb1.status_code == 200
        conv_a = ra1.json()["data"]["conversation_id"]
        conv_b = rb1.json()["data"]["conversation_id"]

        hooks_a = client.get("/api/v1/chat/hooks", headers=h_a).json()["data"]["items"]
        hooks_b = client.get("/api/v1/chat/hooks", headers=h_b).json()["data"]["items"]
        assert len(hooks_a) == 1 and "复查" in hooks_a[0]["summary"]
        assert len(hooks_b) == 1 and "合同" in hooks_b[0]["summary"]

        # IDOR：用户 A 不能关闭用户 B 的钩子（返回 404 且 B 的钩子不受影响）
        assert (
            client.post(
                f"/api/v1/chat/hooks/{hooks_b[0]['id']}/close",
                json={"status": "cancelled"},
                headers=h_a,
            ).status_code
            == 404
        )
        assert client.get("/api/v1/chat/hooks", headers=h_b).json()["data"]["total_open"] == 1

        # 交错二轮对话：两用户各自只收到本人的钩子注入，且不含任何内部 ID
        ra2 = client.post("/api/v1/chat/messages", json={"conversation_id": conv_a, "content": "嗯"}, headers=h_a)
        rb2 = client.post("/api/v1/chat/messages", json={"conversation_id": conv_b, "content": "嗯"}, headers=h_b)
        assert ra2.status_code == 200 and rb2.status_code == 200

        inj_a = seen_by_user[uid_a][-1]["items"]
        inj_b = seen_by_user[uid_b][-1]["items"]
        assert len(inj_a) == 1 and "复查" in inj_a[0]["summary"] and "合同" not in inj_a[0]["summary"]
        assert len(inj_b) == 1 and "合同" in inj_b[0]["summary"] and "复查" not in inj_b[0]["summary"]
        for forbidden in ("id", "user_id", "conversation_id", "dedupe_key"):
            assert forbidden not in inj_a[0]
            assert forbidden not in inj_b[0]

        # 手动 API 关闭用户 B 的钩子后立即撤出下一轮注入
        r_close_b = client.post(
            f"/api/v1/chat/hooks/{hooks_b[0]['id']}/close",
            json={"status": "completed", "reason": "已整理完毕"},
            headers=h_b,
        )
        assert r_close_b.status_code == 200, r_close_b.text
        assert r_close_b.json()["data"]["status"] == "completed"
        rb3 = client.post("/api/v1/chat/messages", json={"conversation_id": conv_b, "content": "继续聊"}, headers=h_b)
        assert rb3.status_code == 200
        assert seen_by_user[uid_b][-1] == {"items": []}

        # 账号注销 purge 清理用户 A 的 chat_unfinished_hooks，不碰用户 B
        counts = purge_memory_layers(db, uid_a)
        db.commit()
        assert counts["chat_unfinished_hooks"] == 1
        assert client.get("/api/v1/chat/hooks?status=all", headers=h_a).json()["data"]["items"] == []
        assert len(client.get("/api/v1/chat/hooks?status=all", headers=h_b).json()["data"]["items"]) == 1
    finally:
        db.rollback()
        cleanup_user(db, uid_a)
        cleanup_user(db, uid_b)
        db.commit()
        db.close()
