"""第 6 项 T03：关怀代发的 prompt 分支契约（零网络 / 零 DB）。

命门：sp 通用条款是「用户分享情绪 → save_memory」+「✅ 已保存」格式；
系统转述的情绪观察必须显式标注性质，否则模型会当用户倾诉写假记忆。

档1（2026-11-26）：sp 里那条同义常驻段已删除——它没有触发条件，模型无从判断
当前这轮适不适用，可能把真实倾诉误判为代发而拒绝落库。`_render_care` 是唯一真源，
本文件因此同时守两件事：条件段内容齐全 + sp 里不得再出现同义复制。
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
    # 层序：care 块是装配的最后一段（档1 起不再有收尾的元话语声明）。
    assert prompt.rstrip().endswith("只轻问候，一小句即可，不展开追问。")
    assert "本轮说明的适用边界" not in prompt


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


def test_sp_has_no_duplicate_care_rules_and_tools_unchanged():
    """档1 反向断言：care 规矩不得回到 sp 常驻段（否则又变成无触发条件的双写）。"""
    path = _REPO_ROOT / "agent" / "config" / "agent_llm_config.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert len(cfg["tools"]) == 16  # D1 find_file 14→15；C2 export_knowledge_collections 15→16
    assert "care_observation=true 时" not in cfg["sp"], (
        "sp 又出现无触发条件的关怀常驻段——唯一真源应是 prompt_layers._render_care"
    )
    assert "不要调用 save_memory" not in cfg["sp"], "sp 出现关怀禁令副本，双写回归"
    assert "cadence_tier" not in cfg["sp"], "sp 出现关怀字段名，双写回归"
    for sample in _COPY_SAMPLES:
        assert sample not in cfg["sp"]
