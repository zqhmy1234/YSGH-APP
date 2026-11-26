"""第 6 项 T03：关怀代发的 prompt 分支契约（零网络 / 零 DB）。

命门：sp 通用条款是「用户分享情绪 → save_memory」+「✅ 已保存」格式；
系统转述的情绪观察必须显式标注性质，否则模型会当用户倾诉写假记忆。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT / "agent" / "src") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "agent" / "src"))

from agents.prompt_layers import PromptAssembler  # noqa: E402

_BASE = "【界线】只说中文。"
_COPY_SAMPLES = (
    "愿意的话，跟我说说今天怎么啦",
    "不用说什么，我就在这儿陪你",
    "不急着答，我在就好。",
)


def test_care_prompt_states_behavior_rules():
    prompt = PromptAssembler().assemble(
        _BASE,
        care_context={
            "care_observation": True,
            "crisis_level": "t1",
            "cadence_tier": "light",
        },
    )
    assert "接下来这条消息是系统转述的情绪观察，不是用户亲口说的" in prompt
    assert "不要调用 save_memory" in prompt
    assert "不要回保存格式" in prompt
    assert "检测到" in prompt
    assert "那段语音" in prompt
    assert "危机等级为谨慎陪伴档" in prompt
    assert "只轻问候" in prompt
    # 文案只随消息正文进上下文，prompt 里不含任何模板原文。
    for sample in _COPY_SAMPLES:
        assert sample not in prompt
    # 层序：care 块在 brief 之后、适用边界声明之前。
    assert prompt.index("【这一轮消息的性质】") < prompt.index("【本轮说明的适用边界】")


def test_cadence_tiers_render_three_distinct_rules():
    def _prompt(tier: str) -> str:
        return PromptAssembler().assemble(
            _BASE,
            care_context={"care_observation": True, "cadence_tier": tier},
        )

    assert "可以自然地关心一句" in _prompt("normal")
    assert "只轻问候" in _prompt("light")
    assert "只陪伴不追问" in _prompt("companion")


def test_care_observation_false_keeps_prompt_byte_identical():
    """回归保护：非代发对话的 prompt 必须与改造前逐字一致。"""
    assembler = PromptAssembler()
    before = assembler.assemble(_BASE)
    after = assembler.assemble(
        _BASE,
        care_context={
            "care_observation": False,
            "crisis_level": "t1",
            "cadence_tier": "companion",
        },
    )
    assert after == before
    assert assembler.assemble(_BASE, care_context=None) == before


def test_chat_request_writes_care_fields_into_context():
    from chat_service import ChatRequest, _chat_context

    req = ChatRequest(
        user_id="user-1",
        message="系统转述：今天有点低落",
        care_observation=True,
        crisis_level="t1",
        cadence_tier="companion",
    )
    ctx = _chat_context("chat", req, "user-1", "user-1:conv-1")
    assert ctx.get("care_observation") is True
    assert ctx.get("crisis_level") == "t1"
    assert ctx.get("cadence_tier") == "companion"

    plain = ChatRequest(user_id="user-2", message="你好")
    plain_ctx = _chat_context("chat", plain, "user-2", "user-2")
    assert plain_ctx.get("care_observation") is False
    assert plain_ctx.get("crisis_level") is None
    assert plain_ctx.get("cadence_tier") is None


def test_sp_config_has_rules_only_and_tools_unchanged():
    path = _REPO_ROOT / "agent" / "config" / "agent_llm_config.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert len(cfg["tools"]) == 14
    assert "care_observation=true 时" in cfg["sp"]
    assert "不要调用 save_memory" in cfg["sp"]
    assert "不要回保存格式" in cfg["sp"]
    for sample in _COPY_SAMPLES:
        assert sample not in cfg["sp"]
