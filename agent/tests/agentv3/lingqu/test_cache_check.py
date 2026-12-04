import json
import sys
from types import SimpleNamespace

import pytest

from adapters.lingqu.cli import main
from adapters.lingqu.engine import _cached_prompt_tokens


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({"prompt_tokens_details": {"cached_tokens": 0}}, 0),
        ({"prompt_cache_hit_tokens": 1200}, 1200),
        ({"cache_read_input_tokens": 900}, 900),
        ({"prompt_tokens": 1400}, None),
    ],
)
def test_cached_token_field_preserves_reported_zero_and_missing_values(usage, expected):
    assert _cached_prompt_tokens(usage) == expected


def test_cache_check_compares_two_requests_on_the_same_gateway(monkeypatch, capsys):
    monkeypatch.setenv("COMPANY_LLM_API_KEY", "offline-fixture")
    monkeypatch.setenv("COMPANY_LLM_BASE_URL", "http://127.0.0.1:4000/v1")
    monkeypatch.delenv("LINGQU_QWEN_API_KEY", raising=False)
    monkeypatch.delenv("LINGQU_QWEN_BASE_URL", raising=False)
    requests = []

    def completion(**kwargs):
        requests.append(kwargs)
        choice = SimpleNamespace(message=SimpleNamespace(content="OK"), finish_reason="stop")
        usage = SimpleNamespace(
            prompt_tokens=3000,
            prompt_tokens_details=SimpleNamespace(cached_tokens=0 if len(requests) == 1 else 2900),
        )
        return SimpleNamespace(choices=[choice], usage=usage, model="qwen3.8-flash")

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=completion))
    assert main(["cache-check", "qwen/qwen3.8-flash"]) == 0

    first, second = requests
    assert first["messages"][0] == second["messages"][0]
    assert first["messages"][1] != second["messages"][1]
    assert first["model"] == second["model"] == "openai/qwen3.8-flash"
    stdout = capsys.readouterr().out
    report = json.loads(stdout)
    assert report["via_company_gateway"] is True
    assert report["shared_prefix_bytes"] > 5000
    assert [sample["cached_prompt_tokens"] for sample in report["requests"]] == [0, 2900]
    assert report["second_request_cache_hit"] is True
    assert "offline-fixture" not in stdout
