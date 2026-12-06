"""C-09 约定状态层后端验收与回归测试。

覆盖全部五条验收红线：
  1. 用户可查可改：空态诚实返回、增删改保存、重开读回、新增/更正/关闭单条约定；
  2. 每轮一致：同步（POST /messages）与流式（POST /messages/stream）同源注入；
     跨天重开、用户更正后下一轮立即生效、关闭后不再以未完成展示；
  3. 写入优先级：明确用户更正优先于旧对话、旧摘要与晚到自动写入（并发暂停旧回复复验）；
     两用户交错隔离、他人数据 404 不可读写、旧账号正常聊天、注销 purge 清理；
  4. 来源与预算：C-09 与 C-11（长期承诺去重）/ C-10（不重复展开明细、300 字上限复验）边界清晰；
     C-09 出站块严格 <= 400 字且按整条投影不截断单条。
"""

from __future__ import annotations

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from app.domain.chat.commitment_state import (
    COMMITMENT_STATE_HEADER,
    MAX_COMMITMENT_STATE_CHARS,
    dedupe_agreements_against_promises,
    project_commitment_state,
    render_commitment_state_block,
)
from app.domain.chat.unfinished_hooks import (
    MAX_UNFINISHED_HOOKS_CHARS,
    UnfinishedHookItem,
    render_unfinished_hooks_block,
)
from app.services.external.agent import AgentChatResult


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


# ── 1. L1 Domain 纯规则：来源去重与 400 字整条投影 ──────────────────────────────


def test_domain_commitment_state_budget_whole_items_and_c11_dedup():
    # 1) C-11 长期承诺去重：相同条款不重复进入 C-09 出站块
    deduped = dedupe_agreements_against_promises(
        ["每周日晚上复盘这一周", "以后不要催我做决定", "重要体检前一天提醒我"],
        ["以后不要催我做决定"],
    )
    assert deduped == ("每周日晚上复盘这一周", "重要体检前一天提醒我")

    # 2) 超预算整条投影：12 条长约定绝不截断单条，完整块严格 <= 400 字，且始终保留 C-10 计数引用
    many_agreements = [f"第{i}条双方约定：每周固定核对一次家里长辈的复查预约与备药清单并确认时间" for i in range(1, 13)]
    fitted, note, counts_line = project_commitment_state(
        many_agreements,
        "当前重点盯复查和面试两件事",
        user_todo_count=2,
        assistant_followup_count=1,
        pending_outcome_count=1,
    )
    assert 1 <= len(fitted) < len(many_agreements), "超预算时应按完整条目裁掉尾部"
    assert "用户待办 2 项" in counts_line and "助手答应跟进 1 项" in counts_line and "悬着未决 1 项" in counts_line

    block = render_commitment_state_block(
        {
            "agreements": many_agreements,
            "status_note": "当前重点盯复查和面试两件事",
            "user_todo_count": 2,
            "assistant_followup_count": 1,
            "pending_outcome_count": 1,
        }
    )
    assert block.startswith(COMMITMENT_STATE_HEADER)
    assert len(block) <= MAX_COMMITMENT_STATE_CHARS, f"C-09 出站块超 400 字上限: {len(block)}"
    for kept in fitted:
        assert f"- {kept}" in block, "保留的条目必须完整，不得截断"
    assert "…（已截断）" not in block

    # 3) 全部待办关闭后不再展示未完成项
    empty_block = render_commitment_state_block(
        {
            "agreements": [],
            "status_note": None,
            "user_todo_count": 0,
            "assistant_followup_count": 0,
            "pending_outcome_count": 0,
        }
    )
    assert len(empty_block) <= MAX_COMMITMENT_STATE_CHARS
    assert "当前无未完成事项" in empty_block


# ── 2. 鉴权 / 空态 / 修改保存 / 重开读回 / 旧账号兼容 ──────────────────────────


def test_commitments_endpoints_auth_empty_save_reopen_and_legacy_account(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.models import ChatMessage
    from app.db.session import SessionLocal
    from app.main import app
    from fastapi.testclient import TestClient

    assert client.get("/api/v1/chat/commitments").status_code == 401
    assert client.put("/api/v1/chat/commitments", json={"agreements": ["x"]}).status_code == 401
    assert client.patch("/api/v1/chat/commitments", json={"status_note": "x"}).status_code == 401
    assert client.post("/api/v1/chat/commitments/items", json={"summary": "x"}).status_code == 401
    assert client.patch(f"/api/v1/chat/commitments/items/{uuid.uuid4()}", json={"summary": "x"}).status_code == 401

    uid, headers = auth_headers("c09_user")
    monkeypatch.setattr(
        "app.api.chat.call_agent_chat",
        lambda *_a, **_kw: AgentChatResult(text="我在听，慢慢说。", latency_ms=15, raw={"reply": "我在听，慢慢说。"}),
    )

    db = SessionLocal()
    try:
        # 旧账号：已有历史消息但无 chat_commitment_states / chat_unfinished_hooks 行 -> 诚实空态且正常聊天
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

        r_empty = client.get("/api/v1/chat/commitments", headers=headers)
        assert r_empty.status_code == 200, r_empty.text
        d0 = r_empty.json()["data"]
        assert d0["source"] == "empty"
        assert d0["agreements"] == []
        assert d0["standing_promises"] == []
        assert d0["status_note"] is None
        assert d0["user_todos"] == []
        assert d0["assistant_followups"] == []
        assert d0["pending_outcomes"] == []

        r_chat = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": legacy_conv, "content": "你好呀"},
            headers=headers,
        )
        assert r_chat.status_code == 200, r_chat.text

        # 用户写入双方约定并局部更正状态说明
        r_put = client.put(
            "/api/v1/chat/commitments",
            json={
                "agreements": ["每周日晚上一起复盘这一周", "重要复查前一天提醒我"],
                "status_note": "先一起盯复查进展",
            },
            headers=headers,
        )
        assert r_put.status_code == 200, r_put.text
        d1 = r_put.json()["data"]
        assert d1["source"] == "user"
        assert d1["version"] == 1
        assert d1["agreements"] == ["每周日晚上一起复盘这一周", "重要复查前一天提醒我"]
        assert d1["status_note"] == "先一起盯复查进展"
        assert d1["budget"]["commitment_max_chars"] == MAX_COMMITMENT_STATE_CHARS
        assert d1["budget"]["hooks_max_chars"] == MAX_UNFINISHED_HOOKS_CHARS

        r_patch = client.patch(
            "/api/v1/chat/commitments",
            json={"status_note": "复查和面试两件事一起盯"},
            headers=headers,
        )
        assert r_patch.status_code == 200, r_patch.text
        assert r_patch.json()["data"]["version"] == 2
        assert r_patch.json()["data"]["agreements"] == ["每周日晚上一起复盘这一周", "重要复查前一天提醒我"]
        assert r_patch.json()["data"]["status_note"] == "复查和面试两件事一起盯"

        # 用户直接新增并更正一条待办约定（验证 POST + PUT/PATCH 兼容 uni-app x）
        r_add = client.post(
            "/api/v1/chat/commitments/items",
            json={
                "kind": "assistant_followup",
                "summary": "陪阿姨复查",
                "target": "阿姨",
                "due_date": "2026-12-09",
            },
            headers=headers,
        )
        assert r_add.status_code == 200, r_add.text
        item = r_add.json()["data"]
        assert item["user_edited"] is True
        assert item["due_date"] == "2026-12-09"

        r_edit = client.put(
            f"/api/v1/chat/commitments/items/{item['id']}",
            json={
                "summary": "陪张阿姨心脏复查",
                "target": "张阿姨",
                "due_date": "2026-12-10",
            },
            headers=headers,
        )
        assert r_edit.status_code == 200, r_edit.text
        edited = r_edit.json()["data"]
        assert edited["summary"] == "陪张阿姨心脏复查"
        assert edited["target"] == "张阿姨"
        assert edited["due_date"] == "2026-12-10"
        assert edited["user_edited"] is True

        # 重开新 TestClient 后完整读回
        fresh = TestClient(app)
        r_reopen = fresh.get("/api/v1/chat/commitments", headers=headers)
        assert r_reopen.status_code == 200, r_reopen.text
        reopened = r_reopen.json()["data"]
        assert reopened["agreements"] == ["每周日晚上一起复盘这一周", "重要复查前一天提醒我"]
        assert reopened["status_note"] == "复查和面试两件事一起盯"
        assert len(reopened["assistant_followups"]) == 1
        assert reopened["assistant_followups"][0]["summary"] == "陪张阿姨心脏复查"
        assert reopened["assistant_followups"][0]["due_date"] == "2026-12-10"
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


# ── 3. 每轮一致（同步+流式）+ 跨天重开 + 用户更正即时生效 + 关闭撤出 + 去重 ─────


def test_sync_and_stream_consistent_injection_dedup_cross_day_and_close_withdrawal(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.core.config import settings
    from app.db.session import SessionLocal
    from app.main import app
    from fastapi.testclient import TestClient

    uid_sync, h_sync = auth_headers("c09_sync")
    uid_stream, h_stream = auth_headers("c09_stream")
    sh_tz = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(settings, "app_local_tz", "Asia/Shanghai")
    clock = {"now": datetime(2026, 12, 4, 10, 0, tzinfo=sh_tz)}
    monkeypatch.setattr("app.core.timeutil.local_now", lambda: clock["now"])
    seq = {"n": 0}

    def _fixed_ingress(_db, _port, _uid, _cid):
        seq["n"] += 1
        return seq["n"], clock["now"] + timedelta(seconds=seq["n"])

    monkeypatch.setattr("app.api.chat.allocate_turn_ingress", _fixed_ingress)

    sync_seen: list[dict] = []
    stream_seen: list[dict] = []

    def _reply_for(msg: str) -> str:
        if "复查" in msg:
            return "好，下周三提醒你陪阿姨复查。"
        return "好的，我记着。"

    def _fake_sync(*_args, **kw) -> AgentChatResult:
        sync_seen.append(
            {
                "invariants": kw.get("invariants"),
                "commitment_state": kw.get("commitment_state"),
                "unfinished_hooks": kw.get("unfinished_hooks"),
            }
        )
        txt = _reply_for(kw.get("message", ""))
        return AgentChatResult(text=txt, latency_ms=20, raw={"reply": txt})

    def _fake_stream(*_args, **kw):
        stream_seen.append(
            {
                "invariants": kw.get("invariants"),
                "commitment_state": kw.get("commitment_state"),
                "unfinished_hooks": kw.get("unfinished_hooks"),
            }
        )
        txt = _reply_for(kw.get("message", ""))
        yield ("status", {"stage": "accepted"})
        yield ("delta", txt)
        yield ("done", {"reply": txt, "latency_ms": 20})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)
    monkeypatch.setattr("app.api.chat.stream_agent_chat", _fake_stream)

    db = SessionLocal()
    try:
        # 两账号写入完全相同的 C-11 长期承诺与 C-09 双方约定（含一条与 C-11 重复的条款验证去重）
        for hdr in (h_sync, h_stream):
            assert (
                client.put(
                    "/api/v1/persona/invariants",
                    json={"promises": ["不催我做决定"]},
                    headers=hdr,
                ).status_code
                == 200
            )
            assert (
                client.put(
                    "/api/v1/chat/commitments",
                    json={
                        "agreements": ["不催我做决定", "每周日晚上一起复盘这一周"],
                        "status_note": "稳稳推进复查",
                    },
                    headers=hdr,
                ).status_code
                == 200
            )

        # Turn 1: 聊天入账「下周三提醒你陪阿姨复查」
        rs1 = client.post("/api/v1/chat/messages", json={"content": "下周三提醒你陪阿姨复查"}, headers=h_sync)
        assert rs1.status_code == 200, rs1.text
        conv_sync = rs1.json()["data"]["conversation_id"]

        rt1 = client.post("/api/v1/chat/messages/stream", json={"content": "下周三提醒你陪阿姨复查"}, headers=h_stream)
        assert rt1.status_code == 200, rt1.text
        conv_stream = [p for ev, p in _parse_sse(rt1.text) if ev == "done"][0]["conversation_id"]

        # 两账号通过 C-09 入口把「陪阿姨复查」更正为「2026-12-10 陪张阿姨复查」并新增「面试等结果」
        for hdr in (h_sync, h_stream):
            c_view = client.get("/api/v1/chat/commitments", headers=hdr).json()["data"]
            assert len(c_view["assistant_followups"]) == 1
            hid = c_view["assistant_followups"][0]["id"]
            assert (
                client.patch(
                    f"/api/v1/chat/commitments/items/{hid}",
                    json={"summary": "陪张阿姨复查", "target": "张阿姨", "due_date": "2026-12-10"},
                    headers=hdr,
                ).status_code
                == 200
            )
            assert (
                client.post(
                    "/api/v1/chat/commitments/items",
                    json={"kind": "pending_outcome", "summary": "面试结果还在等通知"},
                    headers=hdr,
                ).status_code
                == 200
            )

        # 跨天重开：时间推进到下周一 2026-12-07 09:00 + 新 TestClient
        clock["now"] = datetime(2026, 12, 7, 9, 0, tzinfo=sh_tz)
        fresh = TestClient(app)

        rs2 = fresh.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_sync, "content": "早安"},
            headers=h_sync,
        )
        assert rs2.status_code == 200, rs2.text
        rt2 = fresh.post(
            "/api/v1/chat/messages/stream",
            json={"conversation_id": conv_stream, "content": "早安"},
            headers=h_stream,
        )
        assert rt2.status_code == 200, rt2.text

        # 同步与流式出站完全一致
        assert sync_seen[-1] == stream_seen[-1]
        cs_out = sync_seen[-1]["commitment_state"]
        hooks_out = sync_seen[-1]["unfinished_hooks"]
        # C-11 去重生效：「不催我做决定」只在 invariants.promises，不在 commitment_state.agreements
        assert cs_out["agreements"] == ["每周日晚上一起复盘这一周"]
        assert cs_out["status_note"] == "稳稳推进复查"
        assert cs_out["assistant_followup_count"] == 1
        assert cs_out["pending_outcome_count"] == 1
        assert cs_out["user_todo_count"] == 0
        # C-10 反映用户更正后的内容与日期，且不含内部 ID
        assert any(h["summary"] == "陪张阿姨复查" and h["due_date"] == "2026-12-10" for h in hooks_out["items"])
        for forbidden in ("id", "user_id", "version", "dedupe_key"):
            assert forbidden not in cs_out
        # 复验出站渲染块预算（C-09 <= 400、C-10 <= 300）且 C-09 不重复展开 C-10 事项正文
        c09_block = render_commitment_state_block(cs_out)
        assert len(c09_block) <= MAX_COMMITMENT_STATE_CHARS
        assert "陪张阿姨复查" not in c09_block, "C-09 不得重复展开已在 C-10 注入的事项正文"
        c10_block = render_unfinished_hooks_block(
            [
                UnfinishedHookItem(
                    id=str(idx),
                    user_id="u",
                    kind=item["kind"],
                    owner=item["owner"],
                    status="open",
                    summary=item["summary"],
                    target=item["target"],
                    due_date=date.fromisoformat(item["due_date"]) if item["due_date"] else None,
                    dedupe_key=f"k-{idx}",
                    evidence_source="user",
                    evidence_text="e",
                )
                for idx, item in enumerate(hooks_out["items"])
            ]
        )
        assert len(c10_block) <= MAX_UNFINISHED_HOOKS_CHARS
        assert "2026-12-10 陪张阿姨复查" in c10_block

        # 关闭「陪张阿姨复查」后，下一轮同步与流式均不再以未完成展示
        for hdr in (h_sync, h_stream):
            hid = fresh.get("/api/v1/chat/commitments", headers=hdr).json()["data"]["assistant_followups"][0]["id"]
            assert (
                fresh.patch(
                    f"/api/v1/chat/commitments/items/{hid}",
                    json={"status": "completed", "close_reason": "复查已完成"},
                    headers=hdr,
                ).status_code
                == 200
            )

        assert (
            fresh.post(
                "/api/v1/chat/messages",
                json={"conversation_id": conv_sync, "content": "继续聊"},
                headers=h_sync,
            ).status_code
            == 200
        )
        assert (
            fresh.post(
                "/api/v1/chat/messages/stream",
                json={"conversation_id": conv_stream, "content": "继续聊"},
                headers=h_stream,
            ).status_code
            == 200
        )
        assert sync_seen[-1] == stream_seen[-1]
        assert sync_seen[-1]["commitment_state"]["assistant_followup_count"] == 0
        assert sync_seen[-1]["commitment_state"]["pending_outcome_count"] == 1
        assert all("复查" not in item["summary"] for item in sync_seen[-1]["unfinished_hooks"]["items"])
    finally:
        db.rollback()
        cleanup_user(db, uid_sync)
        cleanup_user(db, uid_stream)
        db.commit()
        db.close()


# ── 4. 写入优先级（用户更正压过晚到自动写入）+ 两用户隔离 + IDOR + 注销 purge ──


def test_user_correction_beats_stale_auto_write_and_two_users_isolated_and_purged(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.session import SessionLocal
    from app.domain.memory.purge import purge_memory_layers
    from app.main import app
    from fastapi.testclient import TestClient

    uid_a, h_a = auth_headers("c09_ua")
    uid_b, h_b = auth_headers("c09_ub")

    entered_pause = threading.Event()
    release_pause = threading.Event()
    call_num = {"n": 0}
    lock = threading.Lock()

    def _controlled_agent(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        with lock:
            call_num["n"] += 1
            idx = call_num["n"]
        if idx == 2:
            entered_pause.set()
            assert release_pause.wait(timeout=10), "timed out waiting for release_pause"
        txt = "好，下周三提醒你陪阿姨复查。" if "阿姨" in message else "收到。"
        return AgentChatResult(text=txt, latency_ms=20, raw={"reply": txt})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _controlled_agent)

    db = SessionLocal()
    try:
        # 1) 用户 A 自动入账「陪阿姨复查」
        r1 = client.post("/api/v1/chat/messages", json={"content": "下周三提醒你陪阿姨复查"}, headers=h_a)
        assert r1.status_code == 200, r1.text
        conv_a = r1.json()["data"]["conversation_id"]
        hooks_a = client.get("/api/v1/chat/commitments", headers=h_a).json()["data"]["assistant_followups"]
        assert len(hooks_a) == 1
        hook_id_a = hooks_a[0]["id"]

        # 2) 启动较早进入的重复聊天请求并暂停在 agent 处
        def _send_stale_dup() -> int:
            with TestClient(app) as tc:
                resp = tc.post(
                    "/api/v1/chat/messages",
                    json={"conversation_id": conv_a, "content": "下周三提醒你陪阿姨复查"},
                    headers=h_a,
                )
                return resp.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut = pool.submit(_send_stale_dup)
            assert entered_pause.wait(timeout=10), "stale turn did not pause"

            # 3) 暂停期间，用户 A 显式更正该事项（改对象、改摘要、改日期、改归属为 user_todo）
            r_corr = client.patch(
                f"/api/v1/chat/commitments/items/{hook_id_a}",
                json={
                    "kind": "user_todo",
                    "summary": "陪张阿姨心脏复查",
                    "target": "张阿姨",
                    "due_date": "2026-12-10",
                },
                headers=h_a,
            )
            assert r_corr.status_code == 200, r_corr.text

            # 4) 放行旧回复 -> 返回 200，但绝不回退或复制出旧「陪阿姨复查」
            release_pause.set()
            assert fut.result(timeout=10) == 200

        after_a = client.get("/api/v1/chat/commitments", headers=h_a).json()["data"]
        assert after_a["assistant_followups"] == [], f"旧回复不得覆盖用户更正后的归属或新建重复项: {after_a}"
        assert len(after_a["user_todos"]) == 1
        assert after_a["user_todos"][0]["summary"] == "陪张阿姨心脏复查"
        assert after_a["user_todos"][0]["target"] == "张阿姨"
        assert after_a["user_todos"][0]["due_date"] == "2026-12-10"
        assert after_a["user_todos"][0]["user_edited"] is True

        # 5) 写入用户 A 与用户 B 的独立双方约定，验证严格隔离与越权 404
        assert (
            client.put(
                "/api/v1/chat/commitments",
                json={"agreements": ["A 的专属周日复盘约定"]},
                headers=h_a,
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/v1/chat/commitments",
                json={"agreements": ["B 的专属晨跑约定"]},
                headers=h_b,
            ).status_code
            == 200
        )
        rb_item = client.post(
            "/api/v1/chat/commitments/items",
            json={"kind": "user_todo", "summary": "B 的房租合同整理"},
            headers=h_b,
        )
        assert rb_item.status_code == 200
        hook_id_b = rb_item.json()["data"]["id"]

        # IDOR: 用户 A 无法修改或关闭用户 B 的约定事项（返回 404 且 B 数据不动）
        assert (
            client.patch(
                f"/api/v1/chat/commitments/items/{hook_id_b}",
                json={"summary": "恶意篡改", "status": "cancelled"},
                headers=h_a,
            ).status_code
            == 404
        )
        view_a = client.get("/api/v1/chat/commitments", headers=h_a).json()["data"]
        view_b = client.get("/api/v1/chat/commitments", headers=h_b).json()["data"]
        assert view_a["agreements"] == ["A 的专属周日复盘约定"]
        assert view_b["agreements"] == ["B 的专属晨跑约定"]
        assert len(view_b["user_todos"]) == 1 and view_b["user_todos"][0]["summary"] == "B 的房租合同整理"

        # 6) 账号注销 purge 清理用户 A 的 chat_commitment_states 与 chat_unfinished_hooks，不碰用户 B
        counts = purge_memory_layers(db, uid_a)
        db.commit()
        assert counts["chat_commitment_states"] == 1
        assert counts["chat_unfinished_hooks"] >= 1
        assert client.get("/api/v1/chat/commitments", headers=h_a).json()["data"]["source"] == "empty"
        assert client.get("/api/v1/chat/commitments", headers=h_b).json()["data"]["agreements"] == ["B 的专属晨跑约定"]
    finally:
        db.rollback()
        cleanup_user(db, uid_a)
        cleanup_user(db, uid_b)
        db.commit()
        db.close()


# ── 5. 返修回归：迟到无日期/改写措辞回合、81 字超长约定 422、>500 计数边界 ────


def test_stale_undated_and_paraphrased_turn_cannot_resurrect_corrected_closed_hook(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.session import SessionLocal
    from app.main import app
    from fastapi.testclient import TestClient

    uid, headers = auth_headers("c09_stale_p1")

    pause_a = threading.Event()
    pause_b = threading.Event()
    release_all = threading.Event()
    call_num = {"n": 0}
    lock = threading.Lock()

    def _controlled_agent(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        with lock:
            call_num["n"] += 1
            idx = call_num["n"]
        if idx == 2:
            pause_a.set()
            assert release_all.wait(timeout=10), "timed out waiting for release_all (turn A)"
            return AgentChatResult(text="好的，我记着带阿姨去医院做复查，也记着给老爸寄降压药。", latency_ms=20, raw={})
        if idx == 3:
            pause_b.set()
            assert release_all.wait(timeout=10), "timed out waiting for release_all (turn B)"
            return AgentChatResult(text="好，我记着陪阿姨复查。", latency_ms=20, raw={})
        if "下周三" in message:
            return AgentChatResult(text="好，下周三提醒你陪阿姨去医院复查。", latency_ms=20, raw={})
        if "下个月" in message:
            return AgentChatResult(text="好，下个月15号提醒你陪阿姨去医院复查。", latency_ms=20, raw={})
        return AgentChatResult(text="收到。", latency_ms=20, raw={})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _controlled_agent)

    db = SessionLocal()
    try:
        # 1) 初始入账：带日期的复查事项
        r1 = client.post(
            "/api/v1/chat/messages",
            json={"content": "下周三提醒我陪阿姨去医院复查"},
            headers=headers,
        )
        assert r1.status_code == 200, r1.text
        conv_id = r1.json()["data"]["conversation_id"]
        initial = client.get("/api/v1/chat/commitments", headers=headers).json()["data"]
        assert len(initial["assistant_followups"]) == 1
        hook_id = initial["assistant_followups"][0]["id"]
        assert initial["assistant_followups"][0]["due_date"] is not None

        # 2) 在更正前进入两个迟到回合：省略日期 + 措辞变化（并顺带一条无关事项验证不误拦）
        def _send_turn(text: str) -> int:
            with TestClient(app) as tc:
                resp = tc.post(
                    "/api/v1/chat/messages",
                    json={"conversation_id": conv_id, "content": text},
                    headers=headers,
                )
                return resp.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_a = pool.submit(_send_turn, "提醒我带阿姨去医院做复查，另外我打算给老爸寄降压药")
            assert pause_a.wait(timeout=10), "stale turn A did not pause"
            fut_b = pool.submit(_send_turn, "记得提醒我陪阿姨复查")
            assert pause_b.wait(timeout=10), "stale turn B did not pause"

            # 3) 用户把该事项彻底改写内容/对象/日期并标为已完成
            r_fix = client.patch(
                f"/api/v1/chat/commitments/items/{hook_id}",
                json={
                    "summary": "带张阿姨心内科随访",
                    "target": "张阿姨",
                    "due_date": "2026-12-10",
                    "status": "completed",
                    "close_reason": "已提前完成随访",
                },
                headers=headers,
            )
            assert r_fix.status_code == 200, r_fix.text

            # 4) 放行更正前进入的两个旧回合
            release_all.set()
            assert fut_a.result(timeout=10) == 200
            assert fut_b.result(timeout=10) == 200

        after = client.get("/api/v1/chat/commitments", headers=headers).json()["data"]
        assert after["assistant_followups"] == [], f"迟到旧回合不得重建已更正并关闭的复查事项: {after}"
        assert after["pending_outcomes"] == []
        # 同一旧回合中的无关独立事项应保留
        assert len(after["user_todos"]) == 1
        assert "降压药" in after["user_todos"][0]["summary"]

        # 5) 更正关闭之后的新回合明确提出新预约，仍可正常入账
        r_new = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "下个月15号提醒我陪阿姨去医院复查"},
            headers=headers,
        )
        assert r_new.status_code == 200, r_new.text
        after_new = client.get("/api/v1/chat/commitments", headers=headers).json()["data"]
        assert len(after_new["assistant_followups"]) == 1
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


def test_overlong_agreement_returns_422_and_openapi_declares_limit(client, auth_headers, cleanup_user):
    from app.db.session import SessionLocal
    from app.main import app

    uid, headers = auth_headers("c09_len422")
    db = SessionLocal()
    try:
        too_long = "约" * 81
        exact_limit = "约" * 80

        r_put_err = client.put("/api/v1/chat/commitments", json={"agreements": [too_long]}, headers=headers)
        assert r_put_err.status_code == 422, r_put_err.text

        r_patch_err = client.patch("/api/v1/chat/commitments", json={"agreements": [too_long]}, headers=headers)
        assert r_patch_err.status_code == 422, r_patch_err.text

        r_put_ok = client.put("/api/v1/chat/commitments", json={"agreements": [exact_limit]}, headers=headers)
        assert r_put_ok.status_code == 200, r_put_ok.text
        assert r_put_ok.json()["data"]["agreements"] == [exact_limit]

        r_patch_ok = client.patch("/api/v1/chat/commitments", json={"agreements": [exact_limit]}, headers=headers)
        assert r_patch_ok.status_code == 200, r_patch_ok.text

        schemas = app.openapi()["components"]["schemas"]
        put_items = schemas["CommitmentStateUpdateIn"]["properties"]["agreements"]["items"]
        assert put_items.get("maxLength") == 80
        patch_any_of = schemas["CommitmentStatePatchIn"]["properties"]["agreements"]["anyOf"]
        patch_array = next(s for s in patch_any_of if s.get("type") == "array")
        assert patch_array["items"].get("maxLength") == 80
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


def test_commitment_counts_above_500_stay_within_budget_and_preserve_exact_counts():
    from app.api.chat_dynamic import commitment_state_payload

    open_hooks = [
        UnfinishedHookItem(
            id=f"u-{i}",
            user_id="u",
            kind="user_todo",
            owner="user",
            status="open",
            summary=f"事项{i}",
            dedupe_key=f"k-u-{i}",
            evidence_source="user",
            evidence_text=f"事项{i}",
        )
        for i in range(501)
    ]
    payload = commitment_state_payload(None, open_hooks)
    assert payload["user_todo_count"] == 501
    assert payload["assistant_followup_count"] == 0
    assert payload["pending_outcome_count"] == 0

    block = render_commitment_state_block(payload)
    assert len(block) <= MAX_COMMITMENT_STATE_CHARS
    assert "用户待办 501 项" in block


def test_prior_feature_blocking_handles_omitted_date_paraphrase_and_distinct_items():
    from datetime import UTC

    from app.db.models import ChatUnfinishedHook
    from app.domain.chat.unfinished_hooks import HookCandidate, HookTurnInput, build_hook_dedupe_key
    from app.infra.unfinished_hooks import _blocked_candidate, _remember_snapshot

    edit_time = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    stale_turn = HookTurnInput(
        user_text="记得提醒我带阿姨去医院做复查",
        reply_text="好的，我记着。",
        reference_date=date(2026, 12, 4),
        turn_seq=2,
        turn_at=datetime(2026, 12, 4, 11, 59, tzinfo=UTC),
    )
    newer_turn = HookTurnInput(
        user_text="下个月陪阿姨去医院复查",
        reply_text="好的，我记着。",
        reference_date=date(2026, 12, 5),
        turn_seq=5,
        turn_at=datetime(2026, 12, 5, 9, 0, tzinfo=UTC),
    )

    orig_due = date(2026, 12, 9)
    orig_key = build_hook_dedupe_key("陪阿姨去医院复查", "阿姨", orig_due)
    row = ChatUnfinishedHook(
        id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        kind="assistant_followup",
        owner="assistant",
        status="completed",
        summary="带张阿姨心内科随访",
        target="张阿姨",
        due_date=date(2026, 12, 10),
        dedupe_key=build_hook_dedupe_key("带张阿姨心内科随访", "张阿姨", date(2026, 12, 10)),
        evidence_source="user",
        evidence_text="用户更正：带张阿姨心内科随访",
        previous_due_dates=[orig_due],
        previous_dedupe_keys=[],
        match_only=False,
        user_edited=True,
        last_turn_at=edit_time,
        closed_at=edit_time,
        updated_at=edit_time,
    )
    _remember_snapshot(row, summary="陪阿姨去医院复查", target="阿姨", due_date=orig_due, dedupe_key=orig_key)

    # 1) 省略日期 + 措辞变化：必须拦截
    undated_paraphrase = HookCandidate(
        kind="assistant_followup",
        owner="assistant",
        summary="带阿姨去医院做复查",
        target="阿姨",
        due_date=None,
        dedupe_key=build_hook_dedupe_key("带阿姨去医院做复查", "阿姨", None),
        evidence_source="user",
        evidence_text="记得提醒我带阿姨去医院做复查",
    )
    assert _blocked_candidate(row, undated_paraphrase, stale_turn) is True

    # 2) 省略日期 + 简短同义表达：必须拦截
    undated_short = HookCandidate(
        kind="assistant_followup",
        owner="assistant",
        summary="陪阿姨复查",
        target="阿姨",
        due_date=None,
        dedupe_key=build_hook_dedupe_key("陪阿姨复查", "阿姨", None),
        evidence_source="user",
        evidence_text="记得提醒我陪阿姨复查",
    )
    assert _blocked_candidate(row, undated_short, stale_turn) is True

    # 3) 同一旧回合里的无关事项：不得误拦
    unrelated = HookCandidate(
        kind="user_todo",
        owner="user",
        summary="给老爸寄降压药",
        target="老爸",
        due_date=None,
        dedupe_key=build_hook_dedupe_key("给老爸寄降压药", "老爸", None),
        evidence_source="user",
        evidence_text="我打算给老爸寄降压药",
    )
    assert _blocked_candidate(row, unrelated, stale_turn) is False

    # 4) 明确不同未来日期的新预约：不得误拦
    distinct_future = HookCandidate(
        kind="assistant_followup",
        owner="assistant",
        summary="陪阿姨去医院复查",
        target="阿姨",
        due_date=date(2026, 12, 23),
        dedupe_key=build_hook_dedupe_key("陪阿姨去医院复查", "阿姨", date(2026, 12, 23)),
        evidence_source="user",
        evidence_text="12月23日陪阿姨去医院复查",
    )
    assert _blocked_candidate(row, distinct_future, stale_turn) is False

    # 5) 更正之后进入的新回合：允许重新入账
    assert _blocked_candidate(row, undated_paraphrase, newer_turn) is False

    # 6) 兼容旧行（仅有未哈希 previous_dedupe_keys 无 v1 条目）：省略日期仍拦截
    legacy_row = ChatUnfinishedHook(
        id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        kind="assistant_followup",
        owner="assistant",
        status="completed",
        summary="带张阿姨心内科随访",
        target="张阿姨",
        due_date=date(2026, 12, 10),
        dedupe_key=build_hook_dedupe_key("带张阿姨心内科随访", "张阿姨", date(2026, 12, 10)),
        evidence_source="user",
        evidence_text="用户更正：带张阿姨心内科随访",
        previous_due_dates=[orig_due],
        previous_dedupe_keys=[orig_key],
        match_only=False,
        user_edited=True,
        last_turn_at=edit_time,
        closed_at=edit_time,
        updated_at=edit_time,
    )
    assert _blocked_candidate(legacy_row, undated_paraphrase, stale_turn) is True

    # 7) 回归：原事项 12-09 陪阿姨复查 -> 更正为 12-10 陪妈妈做心电图；
    #    不得把更正后的日期(12-10)套到旧摘要/对象上，也不得把旧日期(12-09)套到新摘要/对象上
    rewritten_row = ChatUnfinishedHook(
        id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        kind="assistant_followup",
        owner="assistant",
        status="open",
        summary="陪妈妈做心电图",
        target="妈妈",
        due_date=date(2026, 12, 10),
        dedupe_key=build_hook_dedupe_key("陪妈妈做心电图", "妈妈", date(2026, 12, 10)),
        evidence_source="user",
        evidence_text="用户更正：陪妈妈做心电图",
        previous_due_dates=[date(2026, 12, 8), orig_due],
        previous_dedupe_keys=[],
        match_only=False,
        user_edited=True,
        last_turn_at=edit_time,
        updated_at=edit_time,
    )
    _remember_snapshot(
        rewritten_row,
        summary="陪阿姨去医院复查",
        target="阿姨",
        due_date=orig_due,
        dedupe_key=orig_key,
    )

    # 候选日期恰好等于更正后日期(12-10)的独立「陪阿姨复查」不得被误拦
    aunt_on_new_date = HookCandidate(
        kind="assistant_followup",
        owner="assistant",
        summary="陪阿姨去医院复查",
        target="阿姨",
        due_date=date(2026, 12, 10),
        dedupe_key=build_hook_dedupe_key("陪阿姨去医院复查", "阿姨", date(2026, 12, 10)),
        evidence_source="user",
        evidence_text="12月10日陪阿姨去医院复查",
    )
    assert _blocked_candidate(rewritten_row, aunt_on_new_date, stale_turn) is False

    # 候选日期恰好等于更正前日期(12-09)的独立「陪妈妈做心电图」也不得被误拦
    mom_on_old_date = HookCandidate(
        kind="assistant_followup",
        owner="assistant",
        summary="陪妈妈做心电图",
        target="妈妈",
        due_date=orig_due,
        dedupe_key=build_hook_dedupe_key("陪妈妈做心电图", "妈妈", orig_due),
        evidence_source="user",
        evidence_text="12月9日陪妈妈做心电图",
    )
    assert _blocked_candidate(rewritten_row, mom_on_old_date, stale_turn) is False

    # 历史原日期(12-09 / 12-08)或省略日期的「陪阿姨复查」仍被准确拦截
    aunt_on_old_date = HookCandidate(
        kind="assistant_followup",
        owner="assistant",
        summary="带阿姨去医院做复查",
        target="阿姨",
        due_date=orig_due,
        dedupe_key=build_hook_dedupe_key("带阿姨去医院做复查", "阿姨", orig_due),
        evidence_source="user",
        evidence_text="12月9日带阿姨去医院做复查",
    )
    assert _blocked_candidate(rewritten_row, aunt_on_old_date, stale_turn) is True
    assert _blocked_candidate(rewritten_row, undated_paraphrase, stale_turn) is True


def test_corrected_hook_does_not_block_independent_dated_reminder_matching_new_date(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.session import SessionLocal
    from app.main import app
    from fastapi.testclient import TestClient

    uid, headers = auth_headers("c09_indep_date")

    pause_aunt_10 = threading.Event()
    pause_mom_09 = threading.Event()
    release_all = threading.Event()
    call_num = {"n": 0}
    lock = threading.Lock()

    def _controlled_agent(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        with lock:
            call_num["n"] += 1
            idx = call_num["n"]
        if idx == 2:
            pause_aunt_10.set()
            assert release_all.wait(timeout=10), "timed out waiting for release_all (aunt 12-10)"
            return AgentChatResult(text="好，12月10日提醒你陪阿姨复查。", latency_ms=20, raw={})
        if idx == 3:
            pause_mom_09.set()
            assert release_all.wait(timeout=10), "timed out waiting for release_all (mom 12-09)"
            return AgentChatResult(text="好，12月9日提醒你陪妈妈做心电图。", latency_ms=20, raw={})
        return AgentChatResult(text="好，12月9日提醒你陪阿姨复查。", latency_ms=20, raw={})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _controlled_agent)

    db = SessionLocal()
    try:
        # 1) 原始事项：2026-12-09 陪阿姨复查
        r1 = client.post(
            "/api/v1/chat/messages",
            json={"content": "2026-12-09 提醒我陪阿姨复查"},
            headers=headers,
        )
        assert r1.status_code == 200, r1.text
        conv_id = r1.json()["data"]["conversation_id"]
        initial = client.get("/api/v1/chat/commitments", headers=headers).json()["data"]["assistant_followups"]
        assert len(initial) == 1
        hook_id = initial[0]["id"]
        assert initial[0]["due_date"] == "2026-12-09"

        # 2) 更正前进入的两个明确日期独立提醒：12-10 陪阿姨复查、12-09 陪妈妈做心电图
        def _send_turn(text: str) -> int:
            with TestClient(app) as tc:
                resp = tc.post(
                    "/api/v1/chat/messages",
                    json={"conversation_id": conv_id, "content": text},
                    headers=headers,
                )
                return resp.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_aunt_10 = pool.submit(_send_turn, "2026-12-10 提醒我陪阿姨复查")
            assert pause_aunt_10.wait(timeout=10)
            fut_mom_09 = pool.submit(_send_turn, "2026-12-09 提醒我陪妈妈做心电图")
            assert pause_mom_09.wait(timeout=10)

            # 3) 用户将原事项更正为 2026-12-10 陪妈妈做心电图
            r_fix = client.patch(
                f"/api/v1/chat/commitments/items/{hook_id}",
                json={
                    "summary": "陪妈妈做心电图",
                    "target": "妈妈",
                    "due_date": "2026-12-10",
                },
                headers=headers,
            )
            assert r_fix.status_code == 200, r_fix.text

            # 4) 放行更正前进入的两个独立日期回合
            release_all.set()
            assert fut_aunt_10.result(timeout=10) == 200
            assert fut_mom_09.result(timeout=10) == 200

        after = client.get("/api/v1/chat/commitments", headers=headers).json()["data"]["assistant_followups"]
        pairs = {(item["due_date"], item["target"], item["summary"]) for item in after}
        assert any(d == "2026-12-10" and t == "妈妈" and "心电图" in s for d, t, s in pairs), after
        assert any(d == "2026-12-10" and t == "阿姨" and "复查" in s for d, t, s in pairs), (
            f"明确约在 12-10 的独立陪阿姨复查不应被更正后日期误拦: {after}"
        )
        assert any(d == "2026-12-09" and t == "妈妈" and "心电图" in s for d, t, s in pairs), (
            f"明确约在 12-09 的独立陪妈妈做心电图不应被更正前日期误拦: {after}"
        )
        assert len(after) == 3, after
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


@pytest.mark.parametrize("later_mutation", ["mention", "status-only"])
def test_mixed_legacy_c09_history_blocks_rescheduled_date_but_preserves_independent_appointments(
    auth_headers, cleanup_user, later_mutation
):
    """回归：初版 C-09 混合历史（12-08 改期到 12-09 后更正，旧键仅含 12-09）不丢 12-08 拦截且不误拦独立预约。"""
    from datetime import UTC

    from app.db.models import ChatUnfinishedHook
    from app.db.session import SessionLocal
    from app.domain.chat.unfinished_hooks import HookTurnInput, build_hook_dedupe_key
    from app.infra.unfinished_hooks import DbUnfinishedHookAdapter

    uid, _headers = auth_headers("c09_mixed_legacy")
    db = SessionLocal()
    try:
        edit_time = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        stale_time = datetime(2026, 12, 4, 11, 55, tzinfo=UTC)
        conv_id = str(uuid.uuid4())
        legacy_key_09 = build_hook_dedupe_key("陪阿姨复查", "阿姨", date(2026, 12, 9))

        # 直接写入初版 C-09 混合格式行：previous_due_dates=[12-08, 12-09]，旧键仅含 12-09
        row = ChatUnfinishedHook(
            user_id=uid,
            conversation_id=conv_id,
            kind="assistant_followup",
            owner="assistant",
            status="open",
            summary="陪妈妈做心电图",
            target="妈妈",
            due_date=date(2026, 12, 10),
            dedupe_key=build_hook_dedupe_key("陪妈妈做心电图", "妈妈", date(2026, 12, 10)),
            evidence_source="user",
            evidence_text="用户更正：陪妈妈做心电图",
            previous_due_dates=[date(2026, 12, 8), date(2026, 12, 9)],
            previous_dedupe_keys=[legacy_key_09],
            match_only=False,
            user_edited=True,
            user_edited_at=edit_time,
            last_turn_at=edit_time,
            version=2,
            created_at=stale_time,
            updated_at=edit_time,
        )
        db.add(row)
        db.commit()
        db.refresh(row)

        adapter = DbUnfinishedHookAdapter(db)

        # 1) 更正前的 12-08 / 12-09 / 无日期「陪阿姨复查」迟到回合都必须被拦截
        for text_in, reply_in in [
            ("2026-12-08 提醒我陪阿姨复查", "好，12月8日提醒你陪阿姨复查。"),
            ("2026-12-09 提醒我陪阿姨复查", "好，12月9日提醒你陪阿姨复查。"),
            ("记得提醒我带阿姨去医院做复查", "好，我记着带阿姨去医院做复查。"),
        ]:
            hooks = adapter.apply_turn(
                uid,
                conv_id,
                HookTurnInput(
                    user_text=text_in,
                    reply_text=reply_in,
                    reference_date=date(2026, 12, 4),
                    turn_at=stale_time,
                ),
            )
            assert len(hooks) == 1, f"混合旧格式历史应拦截迟到回合 {text_in!r}，实际: {hooks}"

        # A mutation with no new appointment snapshot must archive provable dates before advancing the clocks.
        if later_mutation == "mention":
            mention_count = row.mention_count
            (item,) = adapter.apply_turn(
                uid,
                conv_id,
                HookTurnInput(
                    user_text="2026-12-10 提醒我陪妈妈做心电图",
                    reply_text="好，12月10日提醒你陪妈妈做心电图。",
                    reference_date=date(2026, 12, 4),
                    turn_at=edit_time + timedelta(minutes=1),
                ),
            )
            assert item.mention_count == mention_count + 1
        else:
            item = adapter.update_user_hook(uid, str(row.id), fields_set=frozenset({"status"}), status="open")
            assert item is not None and item.version == 3
        hooks = adapter.apply_turn(
            uid,
            conv_id,
            HookTurnInput(
                user_text="2026-12-08 提醒我陪阿姨复查",
                reply_text="好，12月8日提醒你陪阿姨复查。",
                reference_date=date(2026, 12, 4),
                turn_at=stale_time,
            ),
        )
        assert len(hooks) == 1, hooks

        # 2) 明确约在 12-10 的独立「陪阿姨复查」与 12-08 的独立「陪妈妈做心电图」不得误拦
        adapter.apply_turn(
            uid,
            conv_id,
            HookTurnInput(
                user_text="2026-12-10 提醒我陪阿姨复查",
                reply_text="好，12月10日提醒你陪阿姨复查。",
                reference_date=date(2026, 12, 4),
                turn_at=stale_time,
            ),
        )
        hooks_after = adapter.apply_turn(
            uid,
            conv_id,
            HookTurnInput(
                user_text="2026-12-08 提醒我陪妈妈做心电图",
                reply_text="好，12月8日提醒你陪妈妈做心电图。",
                reference_date=date(2026, 12, 4),
                turn_at=stale_time,
            ),
        )
        pairs = {(h.due_date, h.target, h.summary) for h in hooks_after}
        assert len(hooks_after) == 3, hooks_after
        assert any(d == date(2026, 12, 10) and t == "阿姨" and "复查" in s for d, t, s in pairs)
        assert any(d == date(2026, 12, 8) and t == "妈妈" and "心电图" in s for d, t, s in pairs)

        # 3) 对该混合旧格式行再次用新版逻辑更正后，仍继续保留 12-08 拦截能力
        adapter.update_user_hook(
            uid,
            str(row.id),
            fields_set=frozenset({"summary", "target", "due_date"}),
            summary="陪爸爸拿降压药",
            target="爸爸",
            due_date=date(2026, 12, 11),
        )
        hooks_after_reedit = adapter.apply_turn(
            uid,
            conv_id,
            HookTurnInput(
                user_text="2026-12-08 提醒我陪阿姨复查",
                reply_text="好，12月8日提醒你陪阿姨复查。",
                reference_date=date(2026, 12, 4),
                turn_at=stale_time,
            ),
        )
        assert len(hooks_after_reedit) == 3, hooks_after_reedit
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


@pytest.mark.parametrize(
    ("edit_count", "later_reschedule", "current_due_day"),
    [(1, False, 10), (1, True, 11), (2, False, 12)],
    ids=["current-date", "rescheduled-after-edit", "several-legacy-identities"],
)
def test_ambiguous_legacy_dates_are_not_assigned_to_a_past_identity(edit_count, later_reschedule, current_due_day):
    from datetime import UTC

    from app.db.models import ChatUnfinishedHook
    from app.domain.chat.unfinished_hooks import HookCandidate, HookTurnInput, build_hook_dedupe_key
    from app.infra._unfinished_hook_guards import _blocked_candidate, _remember_snapshot

    def candidate(day: int) -> HookCandidate:
        due = date(2026, 12, day)
        return HookCandidate(
            kind="assistant_followup",
            owner="assistant",
            summary="陪阿姨复查",
            target="阿姨",
            due_date=due,
            dedupe_key=build_hook_dedupe_key("陪阿姨复查", "阿姨", due),
            evidence_source="user",
            evidence_text=f"12月{day}日提醒我陪阿姨复查",
        )

    edit_time = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    last_turn_at = edit_time + timedelta(minutes=1) if later_reschedule else edit_time
    known = candidate(9)
    distinct = candidate(10)
    previous_dates = [date(2026, 12, day) for day in (8, 9, 10)]
    previous_keys = [known.dedupe_key]
    if edit_count == 2:
        second_due = date(2026, 12, 11)
        previous_dates.append(second_due)
        previous_keys.append(build_hook_dedupe_key("陪妈妈做心电图", "妈妈", second_due))
    current_due = date(2026, 12, current_due_day)
    row = ChatUnfinishedHook(
        id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        kind="assistant_followup",
        owner="assistant",
        status="open",
        summary="陪爸爸拿降压药",
        target="爸爸",
        due_date=current_due,
        dedupe_key=build_hook_dedupe_key("陪爸爸拿降压药", "爸爸", current_due),
        evidence_source="user",
        evidence_text="用户更正：陪爸爸拿降压药",
        previous_due_dates=previous_dates,
        previous_dedupe_keys=previous_keys,
        match_only=False,
        user_edited=True,
        user_edited_at=edit_time,
        last_turn_at=last_turn_at,
        last_turn_seq=4 if later_reschedule else None,
        updated_at=last_turn_at,
        version=edit_count + 1,
    )
    stale_turn = HookTurnInput(
        user_text="12月10日提醒我陪阿姨复查",
        reply_text="好，我记着。",
        reference_date=date(2026, 12, 4),
        turn_at=edit_time - timedelta(minutes=1),
    )

    assert _blocked_candidate(row, known, stale_turn)
    assert not _blocked_candidate(row, distinct, stale_turn)
    _remember_snapshot(row, summary=row.summary, target=row.target, due_date=row.due_date, dedupe_key=row.dedupe_key)
    assert _blocked_candidate(row, known, stale_turn)
    assert not _blocked_candidate(row, distinct, stale_turn)
