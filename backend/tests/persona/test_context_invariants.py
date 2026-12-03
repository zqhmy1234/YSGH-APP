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


def test_revoking_personalization_stops_profile_sensitive_injection_and_decryption(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.models import ProfileSensitive
    from app.db.session import SessionLocal
    from app.infra.consent import DbConsentAdapter

    uid, headers = auth_headers("c11_revoke")
    sync_calls: list[dict] = []
    stream_calls: list[dict] = []

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        sync_calls.append(kw.get("invariants") or {})
        return AgentChatResult(text="收到。", latency_ms=5, raw={"reply": "收到。"})

    def _fake_stream(user_id: str, message: str, conversation_id: str, **kw):
        stream_calls.append(kw.get("invariants") or {})
        yield ("delta", "收到。")
        yield ("done", {"reply": "收到。", "latency_ms": 5, "meta": {}})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)
    monkeypatch.setattr("app.api.chat.stream_agent_chat", _fake_stream)

    db = SessionLocal()
    try:
        _grant_personalization(db, uid)
        assert (
            client.post(
                "/api/v1/profile/sensitive",
                json={"topic": "旧画像敏感话题", "disposition": "forbid", "locked": True},
                headers=headers,
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/v1/persona/invariants",
                json={"address_user": "陈叔", "taboos": ["显式禁忌"]},
                headers=headers,
            ).status_code
            == 200
        )

        # 授权生效时：旧画像敏感话题与显式禁忌均进入聊天载荷
        assert client.post("/api/v1/chat/messages", json={"content": "你好"}, headers=headers).status_code == 200
        assert "旧画像敏感话题" in sync_calls[-1]["taboos"]
        assert "显式禁忌" in sync_calls[-1]["taboos"]

        # 撤回 personalization 授权后：不得再解密或向聊天载荷注入 profile_sensitive
        DbConsentAdapter(db).set(uid, "personalization", False)
        decrypted_called = []
        orig_topic_prop = ProfileSensitive.topic.fget

        def _spy_topic(self):
            decrypted_called.append(self.id)
            return orig_topic_prop(self)

        monkeypatch.setattr(ProfileSensitive, "topic", property(_spy_topic))

        get_after = client.get("/api/v1/persona/invariants", headers=headers).json()["data"]
        assert "旧画像敏感话题" not in get_after["taboos"]
        assert get_after["taboos"] == ["显式禁忌"]

        assert client.post("/api/v1/chat/messages", json={"content": "再聊一句"}, headers=headers).status_code == 200
        assert "旧画像敏感话题" not in sync_calls[-1]["taboos"]
        assert sync_calls[-1]["taboos"] == ["显式禁忌"]

        with client.stream(
            "POST",
            "/api/v1/chat/messages/stream",
            json={"content": "流式再聊一句"},
            headers=headers,
        ) as resp_stream:
            assert resp_stream.status_code == 200
            _ = "".join(resp_stream.iter_text())
        assert "旧画像敏感话题" not in stream_calls[-1]["taboos"]
        assert stream_calls[-1]["taboos"] == ["显式禁忌"]
        assert decrypted_called == [], "撤回个性化授权后不应解密 profile_sensitive 敏感话题"
    finally:
        cleanup_user(db, uid)
        db.close()


def test_invariants_taboos_encrypted_at_rest_and_covered_by_export_and_purge(
    client, auth_headers, cleanup_user, monkeypatch
):
    from datetime import UTC, datetime, timedelta

    from app.api import export as export_api
    from app.db.models import User
    from app.db.session import SessionLocal
    from app.domain.memory import purge as purge_mod
    from app.domain.memory.purge import purge_due_account
    from sqlalchemy import text as sa_text

    export_api._EXPORT_BUCKETS.clear()
    uid, headers = auth_headers("c11_lifecycle")
    db = SessionLocal()
    try:
        # 1) 新接口写入的禁忌在库内为 AES-GCM 密文，不存在明文 taboos 列
        put_resp = client.put(
            "/api/v1/persona/invariants",
            json={
                "address_user": "陈叔",
                "address_people": [{"name": "王秀兰", "call_as": "我妈"}],
                "promises": ["每周日提醒打电话"],
                "taboos": ["不要提离婚细节", "不要提旧病历"],
                "relationship_years": "认识三年",
            },
            headers=headers,
        )
        assert put_resp.status_code == 200, put_resp.text

        cols = set(
            db.execute(
                sa_text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'user_context_invariants'"
                )
            ).scalars()
        )
        assert "taboos_enc" in cols
        assert "taboos" not in cols, "不得保留明文 taboos 列"

        raw_enc = db.execute(
            sa_text("SELECT taboos_enc::text FROM user_context_invariants WHERE user_id = :uid"),
            {"uid": uid},
        ).scalar_one()
        assert "v1:" in raw_enc
        assert "不要提离婚细节" not in raw_enc
        assert "不要提旧病历" not in raw_enc

        # 2) 标准全量导出包含不变量表（禁忌按导出备份口径解密为明文，不含原始 user_id）
        exp_resp = client.get("/api/v1/export", headers=headers)
        assert exp_resp.status_code == 200, exp_resp.text
        exported = exp_resp.json()
        inv_exp = exported["profile"]["invariants"]
        assert inv_exp is not None
        assert inv_exp["address_user"] == "陈叔"
        assert inv_exp["address_people"] == [{"name": "王秀兰", "call_as": "我妈"}]
        assert inv_exp["promises"] == ["每周日提醒打电话"]
        assert inv_exp["taboos"] == ["不要提离婚细节", "不要提旧病历"]
        assert inv_exp["relationship_years"] == "认识三年"
        assert "user_id" not in inv_exp

        # 3) 账号注销满 30 天后，清理回执 done 且 user_context_invariants 物理清除
        del_resp = client.request("DELETE", "/api/v1/users/me", headers=headers, json={"confirm": "delete"})
        assert del_resp.status_code == 200, del_resp.text
        user = db.get(User, uid)
        assert user is not None
        user.deleted_at = datetime.now(UTC) - timedelta(days=31)
        db.commit()

        class _OkResp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        monkeypatch.setattr(purge_mod, "urlopen", lambda req, timeout=None: _OkResp())
        receipt = purge_due_account(db, uid, now=datetime.now(UTC))
        assert receipt.status == "done", receipt.warnings
        assert receipt.counts.get("user_context_invariants") == 1
        remaining = db.execute(
            sa_text("SELECT count(*) FROM user_context_invariants WHERE user_id = :uid"),
            {"uid": uid},
        ).scalar_one()
        assert remaining == 0
    finally:
        cleanup_user(db, uid)
        db.close()


def test_invariants_write_capacity_matches_500_char_outbound_budget(client, auth_headers, cleanup_user):
    from app.db.session import SessionLocal
    from app.domain.persona.invariants import MAX_INVARIANTS_RENDER_CHARS, rendered_invariants_length

    uid, headers = auth_headers("c11_budget")
    db = SessionLocal()
    try:
        # 1) 42 字人物称呼在 500 字总预算内可正常写入并原样返回
        alias_42 = "一二三四五六七八九十" * 4 + "甲乙"
        ok_alias = client.put(
            "/api/v1/persona/invariants",
            json={
                "address_user": "陈叔",
                "address_people": [{"name": "王秀兰", "call_as": alias_42}],
            },
            headers=headers,
        )
        assert ok_alias.status_code == 200, ok_alias.text
        assert ok_alias.json()["data"]["address_people"][0]["call_as"] == alias_42

        # 2) 超出 500 字出站预算的较长禁忌列表在写入即返回 422，不再静默接纳后出站丢项
        too_many_taboos = [f"第{i:02d}条不要主动提及旧年往事和敏感回忆细节内容" for i in range(1, 25)]
        bad_put = client.put(
            "/api/v1/persona/invariants",
            json={"address_user": "陈叔", "taboos": too_many_taboos},
            headers=headers,
        )
        assert bad_put.status_code == 422

        # 3) 贴近 500 字边界的禁忌列表可正常保存，随后再 PATCH 累加超限内容时返回 422 且不破坏原值
        fitting_taboos = [f"第{i:02d}条禁忌不要主动提及旧事细节" for i in range(1, 24)]
        assert (
            rendered_invariants_length(address_user="陈叔", taboos=fitting_taboos, relationship_years="认识三年")
            <= MAX_INVARIANTS_RENDER_CHARS
        )
        ok_fit = client.put(
            "/api/v1/persona/invariants",
            json={"address_user": "陈叔", "taboos": fitting_taboos, "relationship_years": "认识三年"},
            headers=headers,
        )
        assert ok_fit.status_code == 200, ok_fit.text
        assert ok_fit.json()["data"]["taboos"][-1] == fitting_taboos[-1]

        bad_patch = client.patch(
            "/api/v1/persona/invariants",
            json={"promises": ["这条追加的承诺会让整张不变量表渲染长度突破五百字出站预算限制所以必须拒绝"]},
            headers=headers,
        )
        assert bad_patch.status_code == 422
        still_intact = client.get("/api/v1/persona/invariants", headers=headers).json()["data"]
        assert still_intact["taboos"][-1] == fitting_taboos[-1]
    finally:
        cleanup_user(db, uid)
        db.close()


def test_concurrent_first_and_existing_patches_are_atomic(auth_headers, cleanup_user):
    import threading

    from app.db.session import SessionLocal
    from app.domain.persona.invariants import InvariantsUpdate
    from app.infra.invariants import DbInvariantsAdapter

    uid, _ = auth_headers("c11_conc")
    db = SessionLocal()
    try:
        # 1) 两笔首次并发 PATCH：无主键冲突、双字段保留、version == 2
        barrier1 = threading.Barrier(2)
        errors1: list[BaseException] = []

        def _first_worker(patch: InvariantsUpdate, fields: frozenset[str]) -> None:
            s = SessionLocal()
            try:
                barrier1.wait(timeout=5)
                DbInvariantsAdapter(s).update(uid, patch, fields_set=fields)
            except BaseException as exc:  # noqa: BLE001
                errors1.append(exc)
            finally:
                s.close()

        t1 = threading.Thread(
            target=_first_worker,
            args=(InvariantsUpdate(address_user="陈叔"), frozenset({"address_user"})),
        )
        t2 = threading.Thread(
            target=_first_worker,
            args=(InvariantsUpdate(relationship_years="认识三年"), frozenset({"relationship_years"})),
        )
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)
        assert errors1 == [], f"首次并发 PATCH 异常：{errors1}"

        snap1 = DbInvariantsAdapter(db).snapshot(uid)
        assert snap1.address_user == "陈叔"
        assert snap1.relationship_years == "认识三年"
        assert snap1.version == 2

        # 2) 已有行上的两笔并发 PATCH：双方成功且 version 累加 2（2 -> 4）
        barrier2 = threading.Barrier(2)
        errors2: list[BaseException] = []

        def _second_worker(patch: InvariantsUpdate, fields: frozenset[str]) -> None:
            s = SessionLocal()
            try:
                barrier2.wait(timeout=5)
                DbInvariantsAdapter(s).update(uid, patch, fields_set=fields)
            except BaseException as exc:  # noqa: BLE001
                errors2.append(exc)
            finally:
                s.close()

        t3 = threading.Thread(
            target=_second_worker,
            args=(InvariantsUpdate(promises=("每周日提醒打电话",)), frozenset({"promises"})),
        )
        t4 = threading.Thread(
            target=_second_worker,
            args=(InvariantsUpdate(taboos=("不提催婚",)), frozenset({"taboos"})),
        )
        t3.start()
        t4.start()
        t3.join(timeout=15)
        t4.join(timeout=15)
        assert errors2 == [], f"已有行并发 PATCH 异常：{errors2}"

        db.expire_all()
        snap2 = DbInvariantsAdapter(db).snapshot(uid)
        assert snap2.address_user == "陈叔"
        assert snap2.relationship_years == "认识三年"
        assert snap2.promises == ("每周日提醒打电话",)
        assert snap2.taboos == ("不提催婚",)
        assert snap2.version == 4
    finally:
        cleanup_user(db, uid)
        db.close()


def test_legacy_growth_does_not_block_address_patch_or_evict_explicit_taboos(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.session import SessionLocal
    from app.domain.persona.invariants import (
        MAX_INVARIANTS_RENDER_CHARS,
        merge_person_addresses,
        merge_taboos,
        rendered_invariants_length,
    )
    from app.infra.person import DbPersonAdapter

    uid, headers = auth_headers("c11_legacy_growth")
    chat_payloads: list[dict] = []

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        chat_payloads.append(kw.get("invariants") or {})
        return AgentChatResult(text="收到。", latency_ms=5, raw={"reply": "收到。"})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

    db = SessionLocal()
    try:
        _grant_personalization(db, uid)

        # 1) 用户先成功保存显式不变量（含两条完整显式禁忌）
        explicit_taboo_1 = "显式确认禁忌一：绝对不要主动提起二零一九年老厂改制下岗那段烦心事"
        explicit_taboo_2 = "显式确认禁忌二：不要拿别人家孩子结婚生子的节奏来催促或比较"
        init_resp = client.put(
            "/api/v1/persona/invariants",
            json={
                "address_user": "旧称呼老李",
                "address_people": [{"name": "王秀兰", "call_as": "我妈"}],
                "promises": ["每周日提醒给妈妈打电话问血压"],
                "taboos": [explicit_taboo_1, explicit_taboo_2],
                "relationship_years": "认识三年",
            },
            headers=headers,
        )
        assert init_resp.status_code == 200, init_resp.text
        assert init_resp.json()["data"]["version"] == 1

        # 2) 随后旧来源（persons.kin_term + profile_sensitive）大幅增长，未限流合并块 > 1,100 字
        person_port = DbPersonAdapter(db)
        legacy_people: list[tuple[str, str]] = []
        for i in range(1, 16):
            name = f"旧联系人{i:02d}号长姓名"
            kin = f"旧称呼关系描述第{i:02d}号亲友"
            person_port.create(
                uid,
                display_name=name,
                idempotency_key=f"lg-{i}-{uuid.uuid4().hex[:8]}",
                relation="family",
                kin_term=kin,
            )
            legacy_people.append((name, kin))
        db.commit()

        legacy_topics: list[str] = []
        for i in range(1, 16):
            topic = f"旧画像敏感话题第{i:02d}条不要主动提起当年旧事与家庭矛盾细节"
            assert (
                client.post(
                    "/api/v1/profile/sensitive",
                    json={"topic": topic, "disposition": "forbid", "locked": True},
                    headers=headers,
                ).status_code
                == 200
            )
            legacy_topics.append(topic)

        unbounded_len = rendered_invariants_length(
            address_user="新称呼陈叔",
            address_people=merge_person_addresses([{"name": "王秀兰", "call_as": "我妈"}], legacy_people),
            promises=["每周日提醒给妈妈打电话问血压"],
            taboos=merge_taboos([explicit_taboo_1, explicit_taboo_2], legacy_topics),
            relationship_years="认识三年",
        )
        assert unbounded_len > 1000, f"前置构造未达到旧来源大幅膨胀条件：{unbounded_len}"

        # 3) 仅更新称呼的 PATCH 必须返回 200（不得被旧来源增长拦截为 422）
        patch_resp = client.patch(
            "/api/v1/persona/invariants",
            json={"address_user": "新称呼陈叔"},
            headers=headers,
        )
        assert patch_resp.status_code == 200, patch_resp.text
        patched = patch_resp.json()["data"]
        assert patched["version"] == 2
        assert patched["address_user"] == "新称呼陈叔"

        # 4) 合并快照与实际聊天出站载荷：总渲染严格 <= 500 字，显式字段 100% 完整保留，剩余预算纳入旧来源
        chat_resp = client.post("/api/v1/chat/messages", json={"content": "还记得我的禁忌吗"}, headers=headers)
        assert chat_resp.status_code == 200
        outbound = chat_payloads[-1]
        for view in (patched, outbound):
            assert view["address_user"] == "新称呼陈叔"
            assert {"name": "王秀兰", "call_as": "我妈"} in view["address_people"]
            assert view["promises"] == ["每周日提醒给妈妈打电话问血压"]
            assert explicit_taboo_1 in view["taboos"]
            assert explicit_taboo_2 in view["taboos"]
            assert view["relationship_years"] == "认识三年"
            # 剩余预算继续纳入部分旧来源（非全丢）
            assert len(view["taboos"]) > 2 or len(view["address_people"]) > 1
            actual_len = rendered_invariants_length(
                address_user=view["address_user"],
                address_people=view["address_people"],
                promises=view["promises"],
                taboos=view["taboos"],
                relationship_years=view["relationship_years"],
            )
            assert actual_len <= MAX_INVARIANTS_RENDER_CHARS, f"出站渲染超 500 字上限：{actual_len}"
    finally:
        cleanup_user(db, uid)
        db.close()
