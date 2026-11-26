"""第 6 项 T04 派发编排测试。

40 vs 1200 条 mock state 本地序列化基准（非生产性能结论）：
    messages=40   bytes=7684   serialize_ms=0.052
    messages=1200 bytes=231704 serialize_ms=0.803
只测 JSON 序列化，不含 PostgresSaver 锁持有 / 网络往返，真机压测仍是上线前置。
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime

import pytest
from app.api.rules import crisis as crisis_rules
from app.core.config import settings
from app.db.models import CareFallbackCooldown, CareSignal, ChatMessage, Message
from app.services.care import dispatcher
from sqlalchemy import delete, select

pytestmark = pytest.mark.integration


class _FixedDateTime(datetime):
    """固定 +08:00 12:00（白天），避免深夜跑测试时命中静默时段。"""

    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 11, 27, 4, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch):
    monkeypatch.setattr(dispatcher, "datetime", _FixedDateTime)


@pytest.fixture(autouse=True)
def _cleanup_care(db_user):
    """公共 cleanup_user_data 尚未登记 T01 新表，本文件自己收尾。

    scan_and_dispatch 无 user_id 过滤、扫全库 NEW 信号；setup 先清掉其他用户
    残留的 NEW 信号，让各用例"本次唯一信号"的精确 stats 断言成立（不放宽断言）。
    teardown 仍只清当前 user，不动其他用例的数据。
    """
    db, user = db_user
    db.execute(
        delete(CareSignal).where(
            CareSignal.status == "NEW", CareSignal.user_id != str(user.id)
        )
    )
    db.commit()
    yield
    db.rollback()
    db.execute(delete(CareSignal).where(CareSignal.user_id == str(user.id)))
    db.execute(delete(CareFallbackCooldown).where(CareFallbackCooldown.user_id == str(user.id)))
    db.commit()


def _signal(db, user_id, *, level="none", label="sad", content_id=None, seq=1) -> CareSignal:
    row = CareSignal(
        user_id=str(user_id),
        rotation_seq=seq,
        content_id=content_id,
        source="voice",
        detected_label=label,
        confidence=0.8,
        observed_at=datetime.now(UTC),
        text_ref="今天有点低落",
        crisis_level=level,
        status="NEW",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


class _FakeResponse:
    status_code = 200

    def json(self) -> dict:
        return {"data": {"conversation_id": "conv-1", "reply": {"text": "我在"}}}


class _FakeClient:
    captured: dict = {}

    def __init__(self, **kwargs) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None

    def post(self, url, json, headers):
        _FakeClient.captured = {"url": url, "body": json, "headers": headers}
        return _FakeResponse()


def test_send_via_endpoint_carries_hidden_and_care_flags(monkeypatch):
    """正规端点收到的 body：hidden + care_observation + crisis/cadence 全齐。"""
    monkeypatch.setattr(settings, "care_scheduler_token", "internal-secret")
    monkeypatch.setattr(dispatcher.httpx, "Client", _FakeClient)
    conv, reply = dispatcher._send_via_endpoint(
        user_id="user-1",
        conversation_id="conv-1",
        message="系统转述",
        crisis_level="t1",
        cadence_tier="light",
    )
    assert conv == "conv-1" and reply == "我在"
    body = _FakeClient.captured["body"]
    assert body["hidden"] is True
    assert body["care_observation"] is True
    assert body["crisis_level"] == "t1"
    assert body["cadence_tier"] == "light"
    headers = _FakeClient.captured["headers"]
    assert headers["X-CareScheduler-Token"] == "internal-secret"
    assert headers["X-Care-Target-User-Id"] == "user-1"


def test_scan_dispatch_sends_with_pool_sentence_and_notification(db_user, monkeypatch):
    """成功路径：模板来自 pool、信号 SENT、通知 payload 带 conversation_id。"""
    db, user = db_user
    signal = _signal(db, user.id, level="t1")
    captured: dict = {}

    def _fake_send(**kwargs):
        captured.update(kwargs)
        return str(uuid.uuid4()), "回复"

    monkeypatch.setattr(dispatcher, "_send_via_endpoint", _fake_send)
    stats = dispatcher.scan_and_dispatch(db)
    assert stats == {"scanned": 1, "sent": 1, "skipped": 0, "failed": 0}

    pool = dispatcher._load_pool()
    sentences = {
        str(entry["template"]) for entry in pool
    } | {str(v) for entry in pool for v in (entry.get("variants") or [])}
    assert any(sentence in captured["message"] for sentence in sentences), "例句必须来自 template_pool"
    assert "风格参考" in captured["message"]
    assert captured["crisis_level"] == "t1"  # t1 必须随 payload 进端点，令共情检查 fail-closed
    assert captured["cadence_tier"] == "normal"

    db.refresh(signal)
    assert signal.status == "SENT"
    assert signal.decision == "SEND"

    notice = db.scalar(
        select(Message).where(Message.user_id == str(user.id), Message.msg_type == "care_followup")
    )
    assert notice is not None
    assert uuid.UUID(str(notice.payload["conversation_id"]))
    assert notice.payload["signal_ids"] == [str(signal.id)]


def test_bypass_crisis_uses_zero_llm_and_hidden_rows(db_user, monkeypatch):
    """t2 固定话术旁路：0 次 LLM，hidden 观察行 + 可见固定回复行。"""
    db, user = db_user
    signal = _signal(db, user.id, level="t2")

    def _must_not_call_llm(**kwargs):
        raise AssertionError("t2 旁路不得调用 agent")

    monkeypatch.setattr(dispatcher, "_send_via_endpoint", _must_not_call_llm)
    stats = dispatcher.scan_and_dispatch(db)
    assert stats["sent"] == 1
    db.refresh(signal)
    assert signal.status == "SENT" and signal.decision == "BYPASS_CRISIS"

    rows = db.execute(
        select(ChatMessage).where(ChatMessage.user_id == str(user.id)).order_by(ChatMessage.created_at)
    ).scalars().all()
    assert len(rows) == 2
    assert rows[0].hidden is True and rows[0].role == "user"
    assert rows[1].hidden is False and rows[1].role == "assistant"
    assert rows[1].content == crisis_rules.t2_reply()


def test_dry_run_changes_nothing(db_user, monkeypatch):
    db, user = db_user
    signal = _signal(db, user.id)

    def _must_not_call(**kwargs):
        raise AssertionError("dry-run 不得发消息")

    monkeypatch.setattr(dispatcher, "_send_via_endpoint", _must_not_call)
    stats = dispatcher.scan_and_dispatch(db, dry_run=True)
    assert stats == {"scanned": 1, "sent": 1, "skipped": 0, "failed": 0}
    db.refresh(signal)
    assert signal.status == "NEW"
    assert not db.scalars(
        select(Message).where(Message.user_id == str(user.id), Message.msg_type == "care_followup")
    ).all()


def test_checkpoint_state_serialization_benchmark():
    """40 vs 1200 条 mock state 的序列化量级（数字见模块 docstring）。"""
    measurements: dict[int, tuple[int, float]] = {}
    for count in (40, 1200):
        state = {
            "messages": [
                {"type": "human", "content": "基准消息文本" * 8, "id": f"m-{i}"} for i in range(count)
            ]
        }
        started = time.perf_counter()
        payload = json.dumps(state, ensure_ascii=False)
        measurements[count] = (len(payload.encode()), (time.perf_counter() - started) * 1000)
    assert measurements[1200][0] > measurements[40][0] * 20
    # 只量级断言，不锁死毫秒数（机器差异大）；真实数字写在本文件 docstring。
    assert measurements[1200][1] >= 0
