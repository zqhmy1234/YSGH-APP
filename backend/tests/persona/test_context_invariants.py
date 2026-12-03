"""C-11 不变量表后端契约、权威来源合并、隔离与聊天注入验收测试。

覆盖：
  1. 正常用户入口 GET / PUT / PATCH /api/v1/persona/invariants 与未鉴权 401；
  2. 旧账号 / 缺项返回空/未知，不虚构默认值（绝不把 users.nickname="新用户" 或 created_at 编成不变量）；
  3. 复用现有存储：persons.kin_term（受 personalization 授权约束，且用户显式确认优先覆盖）
     与 profile_sensitive（forbid/caution/review，locked 优先，allow/mention 不入禁忌）；
  4. 两用户交错读写与 chat /messages + /messages/stream 注入隔离，改称呼后下一轮携带新值。
"""

from __future__ import annotations

import json
import uuid

from app.services.external.agent import AgentChatResult


def _grant_personalization(db, user_id: str) -> None:
    from app.infra.consent import DbConsentAdapter

    DbConsentAdapter(db).set(user_id, "personalization", True)


def test_invariants_requires_auth(client):
    assert client.get("/api/v1/persona/invariants").status_code == 401
    assert client.put("/api/v1/persona/invariants", json={}).status_code == 401
    assert client.patch("/api/v1/persona/invariants", json={}).status_code == 401


def test_legacy_account_returns_empty_without_fabricated_defaults(client, auth_headers, cleanup_user):
    from app.db.models import User
    from app.db.session import SessionLocal

    uid, headers = auth_headers("c11_legacy")
    db = SessionLocal()
    try:
        user = db.get(User, uid)
        assert user is not None
        user.nickname = "新用户"
        db.commit()

        resp = client.get("/api/v1/persona/invariants", headers=headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["user_id"] == uid
        assert data["source"] == "empty"
        assert data["version"] == 0
        assert data["address_user"] is None
        assert data["address_people"] == []
        assert data["promises"] == []
        assert data["taboos"] == []
        assert data["relationship_years"] is None
    finally:
        cleanup_user(db, uid)
        db.close()


def test_put_patch_precedence_and_existing_sources_merge(client, auth_headers, cleanup_user):
    from app.db.session import SessionLocal
    from app.infra.person import DbPersonAdapter

    uid, headers = auth_headers("c11_merge")
    db = SessionLocal()
    try:
        # 1) 写入现有 persons.kin_term（未授权前不泄露）
        person_port = DbPersonAdapter(db)
        mom = person_port.create(
            uid,
            display_name="王秀兰",
            idempotency_key=f"k-{uuid.uuid4().hex[:12]}",
            relation="family",
            kin_term="阿姨",
        )
        dad = person_port.create(
            uid,
            display_name="陈明远",
            idempotency_key=f"k-{uuid.uuid4().hex[:12]}",
            relation="family",
            kin_term="我爸",
        )
        db.commit()

        before_consent = client.get("/api/v1/persona/invariants", headers=headers).json()["data"]
        assert before_consent["address_people"] == [], "未授权 personalization 时不得读出 persons.kin_term"

        # 2) 授权 personalization 后，现有 persons.kin_term 自动进入不变量表
        _grant_personalization(db, uid)
        with_consent = client.get("/api/v1/persona/invariants", headers=headers).json()["data"]
        people_map = {item["name"]: item["call_as"] for item in with_consent["address_people"]}
        assert people_map == {"王秀兰": "阿姨", "陈明远": "我爸"}

        # 3) 写入现有 profile_sensitive（forbid/caution 进入禁忌，allow 不进入）
        assert (
            client.post(
                "/api/v1/profile/sensitive",
                json={"topic": "老厂改制", "disposition": "forbid", "locked": True},
                headers=headers,
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/profile/sensitive",
                json={"topic": "旅游", "disposition": "allow", "locked": True},
                headers=headers,
            ).status_code
            == 200
        )

        # 4) 用户通过正常入口 PUT /api/v1/persona/invariants 确认四项，并覆盖王秀兰称呼
        put_resp = client.put(
            "/api/v1/persona/invariants",
            json={
                "address_user": "老李",
                "address_people": [{"name": "王秀兰", "call_as": "我妈"}],
                "promises": ["每周日提醒给妈妈打电话"],
                "taboos": ["不提催婚", "老厂改制"],
                "relationship_years": "认识三年",
            },
            headers=headers,
        )
        assert put_resp.status_code == 200, put_resp.text
        data = put_resp.json()["data"]
        assert data["version"] == 1
        assert data["source"] == "user"
        assert data["address_user"] == "老李"
        # 用户确认值优先覆盖 persons.kin_term，同时保留 persons 中其他未冲突人物
        merged_people = {item["name"]: item["call_as"] for item in data["address_people"]}
        assert merged_people == {"王秀兰": "我妈", "陈明远": "我爸"}
        assert data["promises"] == ["每周日提醒给妈妈打电话"]
        assert data["taboos"] == ["不提催婚", "老厂改制"]  # 去重且不含 allow 的“旅游”
        assert data["relationship_years"] == "认识三年"

        # 5) extra="forbid" 拒绝未知字段
        bad = client.patch("/api/v1/persona/invariants", json={"bogus": 1}, headers=headers)
        assert bad.status_code == 422

        # 6) PATCH 只改称呼，其余承诺/禁忌/关系年限/人物称呼保持不动
        patch_resp = client.patch(
            "/api/v1/persona/invariants",
            json={"address_user": "陈叔"},
            headers=headers,
        )
        assert patch_resp.status_code == 200, patch_resp.text
        patched = patch_resp.json()["data"]
        assert patched["version"] == 2
        assert patched["address_user"] == "陈叔"
        assert patched["promises"] == ["每周日提醒给妈妈打电话"]
        assert patched["relationship_years"] == "认识三年"

        # 7) 软删 persons 行后，该人物不再出现于不变量表
        person_port.soft_delete(uid, dad.person_id)
        db.commit()
        after_del = client.get("/api/v1/persona/invariants", headers=headers).json()["data"]
        assert {item["name"] for item in after_del["address_people"]} == {"王秀兰"}
        assert mom.person_id
    finally:
        cleanup_user(db, uid)
        db.close()


def test_chat_sync_and_stream_inject_fresh_invariants_and_isolate_users(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.session import SessionLocal

    uid_a, headers_a = auth_headers("c11_chat_a")
    uid_b, headers_b = auth_headers("c11_chat_b")
    sync_calls: list[dict] = []
    stream_calls: list[dict] = []

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        sync_calls.append({"user_id": user_id, "conversation_id": conversation_id, "invariants": kw.get("invariants")})
        addr = (kw.get("invariants") or {}).get("address_user") or "未设"
        return AgentChatResult(text=f"{addr}，收到啦。", latency_ms=10, raw={"reply": f"{addr}，收到啦。"})

    def _fake_stream(user_id: str, message: str, conversation_id: str, **kw):
        stream_calls.append(
            {
                "user_id": user_id,
                "conversation_id": conversation_id,
                "invariants": kw.get("invariants"),
            }
        )
        addr = (kw.get("invariants") or {}).get("address_user") or "未设"
        reply = f"{addr}，流式收到。"
        yield ("delta", reply)
        yield ("done", {"reply": reply, "latency_ms": 12, "meta": {}})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)
    monkeypatch.setattr("app.api.chat.stream_agent_chat", _fake_stream)

    db = SessionLocal()
    try:
        client.put(
            "/api/v1/persona/invariants",
            json={
                "address_user": "旧称呼老李",
                "promises": ["周日提醒打电话"],
                "taboos": ["不提加班"],
                "relationship_years": "认识三年",
            },
            headers=headers_a,
        )
        # 用户 B 保持旧账号缺项状态，检查无串读、无虚构默认值

        # 轮 1：用户 A 与用户 B 交错请求（同步）
        r_a1 = client.post("/api/v1/chat/messages", json={"content": "你好"}, headers=headers_a)
        assert r_a1.status_code == 200, r_a1.text
        conv_a = r_a1.json()["data"]["conversation_id"]
        assert sync_calls[-1]["user_id"] == uid_a
        assert sync_calls[-1]["invariants"]["address_user"] == "旧称呼老李"
        assert sync_calls[-1]["invariants"]["promises"] == ["周日提醒打电话"]
        assert sync_calls[-1]["invariants"]["taboos"] == ["不提加班"]
        assert sync_calls[-1]["invariants"]["relationship_years"] == "认识三年"

        r_b1 = client.post("/api/v1/chat/messages", json={"content": "你好"}, headers=headers_b)
        assert r_b1.status_code == 200, r_b1.text
        assert sync_calls[-1]["user_id"] == uid_b
        assert sync_calls[-1]["invariants"] == {
            "address_user": None,
            "address_people": [],
            "promises": [],
            "taboos": [],
            "relationship_years": None,
        }

        # 用户 A 通过正常入口修改称呼
        p_a = client.patch("/api/v1/persona/invariants", json={"address_user": "陈叔"}, headers=headers_a)
        assert p_a.status_code == 200, p_a.text

        # 轮 2：同一会话复发（同步 + 流式均拿到新称呼）
        r_a2 = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_a, "content": "还记得怎么叫我吗"},
            headers=headers_a,
        )
        assert r_a2.status_code == 200, r_a2.text
        assert sync_calls[-1]["invariants"]["address_user"] == "陈叔"
        assert "陈叔" in r_a2.json()["data"]["reply"]["text"]

        with client.stream(
            "POST",
            "/api/v1/chat/messages/stream",
            json={"conversation_id": conv_a, "content": "流式再确认一次称呼"},
            headers=headers_a,
        ) as resp_stream:
            assert resp_stream.status_code == 200
            body = "".join(resp_stream.iter_text())
        assert stream_calls[-1]["user_id"] == uid_a
        assert stream_calls[-1]["invariants"]["address_user"] == "陈叔"
        assert "陈叔" in body
        assert "user_id" not in stream_calls[-1]["invariants"]
        assert "version" not in stream_calls[-1]["invariants"]
        # 确保 done 事件可解析
        done_lines = [ln[len("data: ") :] for ln in body.splitlines() if ln.startswith("data: ")]
        assert any("陈叔" in json.dumps(json.loads(item), ensure_ascii=False) for item in done_lines)
    finally:
        cleanup_user(db, uid_a)
        cleanup_user(db, uid_b)
        db.close()
