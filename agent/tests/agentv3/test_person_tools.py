"""第25项 T04：人物两工具的入参映射、403/422 降级与 list envelope 锁。

零 DB、零真实网络：客户端层用 httpx.MockTransport，工具层用假 client 替换
get_backend_client。重点是 GET 的 ``data`` 为数组时不再被 request() 误判为
bad_response——这是架构师点名的第一易错点。
"""

from __future__ import annotations

import json

import httpx

from clients import backend_client as bc
from tools import person_tools as pt


class _FakeClient:
    """工具层假出口：记录调用参数，按预设返回或抛错。"""

    def __init__(
        self,
        *,
        response=None,
        error=None,
        record_error=None,
        list_response=None,
        list_error=None,
    ) -> None:
        self.response = response
        self.error = error
        self.record_error = record_error
        if list_response is None and isinstance(response, bc.BackendResponse) and isinstance(response.data, list):
            list_response = response
        self.list_response = list_response if list_response is not None else bc.BackendResponse(200, [])
        self.list_error = list_error
        self.calls: list[tuple[str, object]] = []

    def list_persons(self, limit: int = 50) -> bc.BackendResponse:
        self.calls.append(("list", limit))
        if self.list_error is not None:
            raise self.list_error
        if self.error is not None:
            raise self.error
        return self.list_response

    def record_person(self, payload: dict) -> bc.BackendResponse:
        self.calls.append(("record", payload))
        if self.record_error is not None:
            raise self.record_error
        if self.error is not None:
            raise self.error
        return self.response

    def update_person(self, person_id: str, payload: dict) -> bc.BackendResponse:
        self.calls.append(("update", person_id, payload))
        if self.record_error is not None:
            raise self.record_error
        if self.error is not None:
            raise self.error
        return self.response


def _invoke(tool, kwargs: dict) -> dict:
    return json.loads(str(tool.invoke(kwargs)))


# ── list envelope：真实数组不能被误判 ──────────────────────────────────────


def test_backend_client_accepts_real_list_envelope(monkeypatch):
    """客户端层锁：GET 返回 ApiResponse[list] 时 request(expect_list=True) 可通过。"""
    person = {
        "person_id": "p-1",
        "display_name": "三舅",
        "origin": "血缘",
        "closeness": 5,
        "side": "外",
        "effective_state": "在世但疏远",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/persons/agent"
        assert request.url.params.get("limit") == "7"
        assert request.headers.get("X-Agent-Token") == "tok"
        assert request.headers.get("X-On-Behalf-Of") == "u-1"
        return httpx.Response(200, json={"code": 0, "message": "", "data": [person]})

    original_client = bc.httpx.Client

    def client_factory(**kwargs):
        return original_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(bc, "_current_user_id", lambda user_id: "u-1")
    monkeypatch.setattr(bc.httpx, "Client", client_factory)
    client = bc.BackendClient(base_url="http://test", token="tok", timeout_s=1.0)  # noqa: S106
    response = client.list_persons(limit=7)
    assert response.status_code == 200
    assert isinstance(response.data, list)
    assert response.data[0]["person_id"] == "p-1"


def test_backend_client_still_rejects_wrong_envelope_shape(monkeypatch):
    """反向锁：期望 list 却收到 dict，仍归一为 bad_response（口径没被放宽成永真）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 0, "message": "", "data": {"items": []}})

    original_client = bc.httpx.Client

    def client_factory(**kwargs):
        return original_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(bc, "_current_user_id", lambda user_id: "u-1")
    monkeypatch.setattr(bc.httpx, "Client", client_factory)
    client = bc.BackendClient(base_url="http://test", token="tok", timeout_s=1.0)  # noqa: S106
    try:
        client.list_persons()
    except bc.BackendUnavailable as exc:
        assert exc.kind == "bad_response"
    else:
        raise AssertionError("dict data should not satisfy expect_list=True")


def test_list_tool_returns_items_and_empty_suppressed(monkeypatch):
    fake = _FakeClient(response=bc.BackendResponse(200, [{"person_id": "p-1", "display_name": "三舅"}]))
    monkeypatch.setattr(pt, "get_backend_client", lambda: fake)
    out = _invoke(pt.list_persons, {"limit": 7})
    assert out["suppressed"] == ""
    assert out["items"][0]["person_id"] == "p-1"
    assert fake.calls == [("list", 7)]


def test_list_tool_clamps_limit(monkeypatch):
    fake = _FakeClient(response=bc.BackendResponse(200, []))
    monkeypatch.setattr(pt, "get_backend_client", lambda: fake)
    _invoke(pt.list_persons, {"limit": 999})
    assert fake.calls == [("list", 100)]


# ── 403 降级 ────────────────────────────────────────────────────────────────


def test_list_tool_403_gives_empty_items_and_hint(monkeypatch):
    error = bc.BackendUnavailable("http_403:/api/v1/persons/agent", kind="http", status_code=403)
    monkeypatch.setattr(pt, "get_backend_client", lambda: _FakeClient(error=error))
    out = _invoke(pt.list_persons, {})
    assert out == {"items": [], "suppressed": "未授权，去设置开启 personalization"}


def test_list_tool_unauthorized_and_truly_empty_are_distinguishable(monkeypatch):
    """#53 回归：未授权(403) → suppressed 非空；正常空(200 []) → suppressed 为空。

    后端 ``GET /persons/agent`` 未授权已改为 403（此前 200+[]），这条锁住
    agent 侧不再把「没授权」和「确实没人」当成同一种输出。
    """
    error = bc.BackendUnavailable("http_403:/api/v1/persons/agent", kind="http", status_code=403)
    monkeypatch.setattr(pt, "get_backend_client", lambda: _FakeClient(error=error))
    unauthorized = _invoke(pt.list_persons, {})
    assert unauthorized["items"] == []
    assert unauthorized["suppressed"] != ""

    empty = _FakeClient(response=bc.BackendResponse(200, []))
    monkeypatch.setattr(pt, "get_backend_client", lambda: empty)
    truly_empty = _invoke(pt.list_persons, {})
    assert truly_empty == {"items": [], "suppressed": ""}


def test_record_tool_403_gives_rejected_and_hint(monkeypatch):
    error = bc.BackendUnavailable("http_403:/api/v1/persons/agent", kind="http", status_code=403)
    monkeypatch.setattr(pt, "get_backend_client", lambda: _FakeClient(error=error))
    out = _invoke(pt.record_person, {"display_name": "三舅"})
    assert out["status"] == "rejected"
    assert out["reason"] == "未授权，去设置开启 personalization"
    assert out["person_id"] == ""


# ── 422 降级 ────────────────────────────────────────────────────────────────


def test_record_tool_422_gives_invalid_hint(monkeypatch):
    monkeypatch.setattr(
        pt,
        "get_backend_client",
        lambda: _FakeClient(
            response=None,
            record_error=bc.BackendContractError("contract_422"),
            list_response=bc.BackendResponse(200, []),
        ),
    )
    out = _invoke(pt.record_person, {"display_name": "三舅", "closeness": 99})
    assert out["status"] == "rejected"
    assert out["reason"] == "参数不合法"


# ── record 入参映射 ─────────────────────────────────────────────────────────


def test_record_tool_maps_six_dimensions_and_generates_key(monkeypatch):
    fake = _FakeClient(response=bc.BackendResponse(200, {"person_id": "p-2", "effective_state": "在世但疏远"}))
    monkeypatch.setattr(pt, "get_backend_client", lambda: fake)
    out = _invoke(
        pt.record_person,
        {
            "display_name": "三舅",
            "kin_term": "三舅",
            "origin": "血缘",
            "type_label": ["长辈"],
            "closeness": 5,
            "closeness_overridden": True,
            "generation_delta": 1,
            "rank": "三",
            "side": "外",
            "exchange": {"instrumental": 2, "affective": 3, "obligation": 2, "actual": 2},
            "phase_state": {"state": "在世"},
            "phase_events": [{"type": "疏远↓", "note": "常年不走动"}],
            "valid_from": "2025-01-01",
        },
    )
    assert out == {"status": "ok", "person_id": "p-2", "effective_state": "在世但疏远", "reason": ""}
    payload = [call[1] for call in fake.calls if call[0] == "record"][0]
    assert payload["display_name"] == "三舅"
    assert payload["origin"] == "血缘"
    assert payload["side"] == "外"
    assert payload["closeness"] == 5
    assert payload["exchange"]["affective"] == 3
    assert payload["phase_events"][0]["type"] == "疏远↓"
    assert "epistemic" not in payload
    assert "confirmed" not in payload
    assert len(payload["idempotency_key"]) >= 8


def test_record_tool_uses_supplied_key_when_given(monkeypatch):
    fake = _FakeClient(response=bc.BackendResponse(200, {"person_id": "p-3", "effective_state": "未评估"}))
    monkeypatch.setattr(pt, "get_backend_client", lambda: fake)
    _invoke(pt.record_person, {"display_name": "老乡", "idempotency_key": "manual-key-0001"})
    payload = [call[1] for call in fake.calls if call[0] == "record"][0]
    assert payload["idempotency_key"] == "manual-key-0001"


def test_record_tool_empty_name_is_rejected_before_http(monkeypatch):
    fake = _FakeClient(response=bc.BackendResponse(200, {"person_id": "p-4"}))
    monkeypatch.setattr(pt, "get_backend_client", lambda: fake)
    out = _invoke(pt.record_person, {"display_name": "   "})
    assert out["status"] == "rejected"
    assert out["reason"] == "参数不合法"
    assert fake.calls == []


def test_record_tool_create_returns_exists_without_second_write(monkeypatch):
    fake = _FakeClient(
        list_response=bc.BackendResponse(200, [{"person_id": "p-1", "display_name": "三舅"}]),
    )
    monkeypatch.setattr(pt, "get_backend_client", lambda: fake)
    out = _invoke(pt.record_person, {"display_name": "三舅"})
    assert out["status"] == "exists"
    assert out["person_id"] == "p-1"
    assert [c[0] for c in fake.calls] == ["list"]


def test_record_tool_update_sends_only_explicit_fields(monkeypatch):
    fake = _FakeClient(response=bc.BackendResponse(200, {"person_id": "p-1", "effective_state": "在世但疏远"}))
    monkeypatch.setattr(pt, "get_backend_client", lambda: fake)
    out = _invoke(pt.record_person, {"mode": "update", "person_id": "p-1", "kin_term": "三舅"})
    assert out["status"] == "ok"
    assert fake.calls == [("update", "p-1", {"kin_term": "三舅"})]


# ── 取值域镜像与注册 ────────────────────────────────────────────────────────


def test_value_domain_matches_t01_ports():
    assert pt.ORIGINS == ("血缘", "姻亲", "地缘", "业缘", "学缘", "趣缘", "拟制", "制度服务", "数字算法", "其他未知")
    assert pt.SIDES == ("直系", "内", "外", "配偶方", "拟制内", "不适用")
    assert pt.EXCHANGE_AXES == ("instrumental", "affective", "obligation", "actual")
    assert pt.PHASE_EVENTS == ("亲近↑", "疏远↓", "断交", "回暖", "重新联系", "冲突", "和解")
    assert pt.ORIENTATIONS == ("顾人|顾己", "真情|功利", "自愿|被动", "谦让|争取", "救助|冷漠", "热情|冷淡")
    assert (pt.ORIGIN_DEFAULT, pt.SIDE_DEFAULT) == ("other_unknown", "na")
    assert (pt.MAX_TYPE_LABEL, pt.MAX_ORIENTATIONS, pt.MAX_PHASE_EVENTS, pt.MAX_NOTE_CHARS) == (10, 6, 50, 200)


def test_two_tools_registered_in_single_source():
    from agents.agent import _TOOL_LIST

    names = [getattr(item, "name", "") for item in _TOOL_LIST()]
    assert len(names) == 18  # #50/#20 纳入后 16→18；person 两工具仍在末尾
    assert "list_persons" in names
    assert "record_person" in names
