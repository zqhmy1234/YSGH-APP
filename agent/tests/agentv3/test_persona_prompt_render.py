"""上下文组装 v2（人格主语版）渲染实证。

用 agent venv 跑：
  agent/.venv/bin/python -m pytest tests/agentv3/test_persona_prompt_render.py

覆盖：七卡整块第 1 段 / ID 零泄漏 / 层序与 brief 新序 / 36 单元高危 6 处 /
185 改写与 186 删除 / 无工具缓存 mtime 守卫（标记注入验证）。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
for _candidate in (str(_REPO_ROOT / "agent" / "src"), str(_REPO_ROOT / "backend")):
    if _candidate not in sys.path:
        sys.path.insert(0, _candidate)

from app.domain.persona.cards import PERSONA_CARDS  # noqa: E402

from agents import agent as agent_core  # noqa: E402
from agents.prompt_layers import (  # noqa: E402
    BRIEF_FIELDS,
    BRIEF_HEADER,
    PromptAssembler,
    PromptPersonaView,
)
from chat_service import (  # noqa: E402
    AuditPersonaMetaInjection,
    ChatRequest,
    PersonaInjection,
    PromptPersonaViewInjection,
    ResponseBriefInjection,
    _chat_context,
)

CARD_BY_ID = {card.role_id: card for card in PERSONA_CARDS}
ROLE_IDS = tuple(card.role_id for card in PERSONA_CARDS)
NOTE = "她会先接住你，再问你想不想继续。"
BASE = agent_core._base_prompt()
ASSEMBLER = PromptAssembler()

BRIEF = {
    "brief_id": "brief-qa-001",
    "message_id": "msg-evidence-anchor-0123456789abcdef",
    "what_she_heard": "你说那是外婆",
    "how_sure_she_is": "只说看得见的",
    "what_she_sees": "她看见一张旧照片",
    "what_they_need": "对方想被听见",
    "what_she_avoids": "不猜人物关系",
    "how_she_begins": "先说画面里看得见的东西",
    "how_much_she_says": "一两句",
}


def _prompt(role_id: str, **overrides: object) -> str:
    """装配一份完整 system prompt（模拟 agent 的真实入口）。"""
    card = CARD_BY_ID[role_id]
    args: dict[str, object] = {
        "relationship_note": NOTE,
        "profile_digest": {"status": "ok", "text": "她偏好安静的陪伴。"},
        "response_brief": BRIEF,
    }
    args.update(overrides)
    return ASSEMBLER.assemble(
        BASE,
        PromptPersonaView(card.display_name, card.persona_prompt),
        args["relationship_note"],
        args["profile_digest"],
        args["response_brief"],
    )


class TestPersonaIsTheFirstParagraph:
    """断言 A：七张卡逐一装配，第 1 段 = 该卡完整人格文案整块。"""

    @pytest.mark.parametrize("role_id", ROLE_IDS)
    def test_first_paragraph_is_the_whole_persona_block(self, role_id: str) -> None:
        card = CARD_BY_ID[role_id]
        prompt = _prompt(role_id)
        first = prompt.split("\n\n", 1)[0]
        assert first == card.persona_prompt.strip(), (
            f"{role_id}: 第 1 段不是完整人格片原文（可能被截断/加了标题）"
        )
        assert len(first) <= 1200
        assert card.persona_prompt.strip() in prompt

    def test_different_cards_produce_different_first_paragraphs(self) -> None:
        firsts = [_prompt(role_id).split("\n\n", 1)[0] for role_id in ROLE_IDS]
        assert len(set(firsts)) == 7, "换卡必须换人：七段人格不能重复"

    @pytest.mark.parametrize("role_id", ROLE_IDS)
    def test_no_english_ids_or_legacy_headers_in_full_prompt(self, role_id: str) -> None:
        prompt = _prompt(role_id)
        for forbidden in ROLE_IDS:
            assert forbidden not in prompt, f"{forbidden} 泄漏进 prompt"
        for header in ("【本轮角色标识】", "【角色卡版本】", "【本轮人设】", "【本轮关系约定】"):
            assert header not in prompt, f"旧标题 {header} 泄漏进 prompt"
        for field in ("role_id", "brief_id"):
            assert field not in prompt, f"字段名 {field} 泄漏进 prompt"

    def test_oversized_persona_fails_closed_not_silently_clipped(self) -> None:
        long_text = "人设开头锚点" + "很长的一段人设描述" * 200
        assert len(long_text) > 1200
        with pytest.raises(ValueError, match="超过"):
            PromptPersonaView("超长", long_text)


class TestLayerOrderAndBriefSequence:
    """断言 B：层序与 brief 组内新序（heard→sure→sees→need→avoids→begins→how_much）。

    档1（2026-11-26）后层序：人格 →【铁律】→ 做的事 → 归档知识 → 六维
    → 关于对方 → 这一次的关系 →【这一轮】（七行合成一段）。
    """

    def test_declared_layer_order(self) -> None:
        prompt = _prompt("quiet-listener")
        positions = [
            prompt.index(CARD_BY_ID["quiet-listener"].persona_prompt.strip()),
            prompt.index("【铁律】"),
            prompt.index("【你替对方做的事】"),
            prompt.index("【你归档用的知识】"),
            prompt.index("【人际关系记录（六维）】"),
            prompt.index("【关于对方】"),
            prompt.index("【这一次的关系】"),
            prompt.index(BRIEF_HEADER),
        ]
        assert positions == sorted(positions), f"层序错误：{positions}"

    def test_brief_field_order_is_the_frozen_new_sequence(self) -> None:
        assert tuple(key for key, _ in BRIEF_FIELDS) == (
            "what_she_heard",
            "how_sure_she_is",
            "what_she_sees",
            "what_they_need",
            "what_she_avoids",
            "how_she_begins",
            "how_much_she_says",
        )
        prompt = _prompt("quiet-listener")
        positions = [prompt.index(f"{label}：") for _, label in BRIEF_FIELDS]
        assert positions == sorted(positions), "brief 七段顺序不符"
        # 档1：七段收在同一段内，且不再有收尾的元话语声明（优先级由结构承担）。
        assert prompt.count("【这一轮】") == 1
        assert "【本轮说明的适用边界】" not in prompt
        assert "完全不可推翻" not in prompt

    def test_relationship_note_sits_after_profile_before_brief(self) -> None:
        prompt = _prompt("storyteller")
        assert prompt.index("【关于对方】") < prompt.index("【这一次的关系】") < prompt.index("她听见的原话：")
        assert NOTE in prompt

    def test_profile_states_follow_the_non_inference_ban(self) -> None:
        for status, expected in (
            ("insufficient_data", "当前画像信息不足，不据此推断用户偏好。"),
            ("unavailable", "用户未授权个性化画像用途，不要使用画像信息。"),
        ):
            prompt = _prompt("gentle-friend", profile_digest={"status": status, "text": "不该显示"})
            assert expected in prompt
            assert "不该显示" not in prompt


class TestRealAgentEntryPoint:
    """断言 A2：走 agent.py 的真实装配入口（与 inject_turn_context 同一函数）。"""

    def test_real_entry_point_puts_whole_persona_first(self) -> None:
        card = CARD_BY_ID["yiguang"]
        req = ChatRequest(
            user_id="u-qa",
            message="你好",
            persona=PersonaInjection(
                prompt_view=PromptPersonaViewInjection(
                    display_name=card.display_name, persona_prompt=card.persona_prompt
                ),
                audit_meta=AuditPersonaMetaInjection(role_id=card.role_id, version=7),
                relationship_note=NOTE,
            ),
            response_brief=ResponseBriefInjection(**BRIEF),
        )
        ctx = _chat_context("chat", req, "u-qa", "u-qa")
        prompt = agent_core._assemble_prompt(
            BASE, ctx.get("persona"), ctx.get("response_brief")
        )
        assert prompt.split("\n\n", 1)[0] == card.persona_prompt.strip()
        assert card.role_id not in prompt
        assert BRIEF["message_id"] not in prompt


class TestEvidenceAnchorNeverLeaks:
    """断言 C：message_id / brief_id 是侧信道，模型看不到。"""

    def test_full_prompt_has_no_evidence_anchor(self) -> None:
        prompt = _prompt("quiet-listener")
        assert BRIEF["message_id"] not in prompt
        assert BRIEF["brief_id"] not in prompt
        assert "这一轮她看见什么：她看见一张旧照片" in prompt, "不能靠整段不渲染来通过泄漏断言"

    def test_audit_fields_go_to_context_extra_only(self) -> None:
        req = ChatRequest(
            user_id="u-qa",
            message="你好",
            persona=PersonaInjection(
                prompt_view=PromptPersonaViewInjection(
                    display_name="阿静", persona_prompt=CARD_BY_ID["quiet-listener"].persona_prompt
                ),
                audit_meta=AuditPersonaMetaInjection(role_id="quiet-listener", version=7),
                relationship_note=NOTE,
            ),
            response_brief=ResponseBriefInjection(**BRIEF),
        )
        ctx = _chat_context("chat", req, "u-qa", "u-qa")
        assert ctx.get("role_id") == "quiet-listener"
        assert ctx.get("version") == 7
        assert ctx.get("message_id") == BRIEF["message_id"]
        assert "role_id" not in ctx.get("persona", {}), "审计字段不得混进渲染视图"
        rendered = ASSEMBLER.assemble(
            BASE,
            PromptPersonaView.from_mapping(ctx.get("persona")),
            ctx.get("persona", {}).get("relationship_note"),
            None,
            ctx.get("response_brief"),
        )
        assert "quiet-listener" not in rendered
        assert BRIEF["message_id"] not in rendered

    def test_legacy_caller_role_id_never_becomes_persona(self) -> None:
        legacy = {"role_id": "quiet-listener", "role_card_text": "你叫阿静。你话不多。", "version": 7}
        view = PromptPersonaView.from_mapping(legacy)
        assert view is not None
        assert view.persona_prompt == "你叫阿静。你话不多。"
        assert "quiet-listener" not in ASSEMBLER.assemble(BASE, view)

    def test_zero_injection_renders_no_per_turn_content(self) -> None:
        prompt = ASSEMBLER.assemble(BASE, None, None, None, None)
        assert prompt.startswith("【铁律】")
        assert "【关于对方】" not in prompt
        assert "【这一次的关系】" not in prompt
        assert "【这一轮】" not in prompt
        # 档1：无 per-turn 内容时 prompt 以静态基座末段（六维）收尾，
        # 不再有 317 字的「本轮说明的适用边界」元话语。
        assert prompt.rstrip().endswith("不要说已经记下。")
        assert "本轮说明的适用边界" not in prompt


class TestOriginalInformationSurvives:
    """断言 D：信息单元清单点名的 6 处高危信息逐条命中 + 两处补正。"""

    @pytest.fixture(scope="class")
    def prompt(self) -> str:
        return _prompt("gentle-friend")

    def test_u011_rule_7_survives(self, prompt: str) -> None:
        assert "7. 无法判断 → 待分类" in prompt, "U011 第 7 条（1200 字截断点）丢失"

    def test_u016_all_thirteen_topic_explanations_survive(self, prompt: str) -> None:
        for line in (
            "- 学习：读书、课程、技能提升、考试",
            "- 工作：职场、项目、晋升、同事",
            "- 健康：运动、睡眠、体检、养生（不含饮食）",
            "- 美食：饮食、做饭、餐厅、美食探店、食谱",
            "- 情感：亲情、友情、爱情、人际关系",
            "- 旅行：出游、见闻、攻略、风景",
            "- 家庭：家人、家务、家庭事务",
            "- 社交：聚会、朋友、社交活动",
            "- 兴趣：爱好、艺术、娱乐、游戏",
            "- 目标：计划、梦想、规划、打卡",
            "- 生活：日常琐事、消费、起居",
            "- 认知：观点、思考、方法论、顿悟",
            "- 其他：兜底",
        ):
            assert line in prompt, f"U016 释义丢失：{line}"

    def test_u019_step_six_survives(self, prompt: str) -> None:
        assert "6. 调用对应工具保存（save_memory需传topics参数，save_knowledge_collection需传topics参数）" in prompt
        assert "证据由系统注入，模型不要传任何 ID/evidence 参数。" in prompt

    def test_u021_whole_unit_survives(self, prompt: str) -> None:
        for fragment in (
            "形如 m_<12hex>",
            "禁止传整数、禁止自造 ID",
            "entry_id 只能来自 save_memory / get_recent_memories / search_memories 的工具返回",
            "模型不得编造 message_id、id、证据字段",
            "superseded_by 传入，形成替代链",
            "status=rejected / unavailable 时，如实告诉用户没有保存成功",
        ):
            assert fragment in prompt, f"U021/U022 丢失：{fragment}"

    def test_u023_seven_examples_survive(self, prompt: str) -> None:
        for fragment in (
            "mood=悲伤",
            "mood=焦虑",
            "search_memories(topics=[旅行])",
            "search_memories(category=人物) 或 topics=[社交]",
            "search_memories(category=想法)",
            "search_memories(topics=[美食])",
            "search_memories(mood=开心)",
            "search_memories(category=想法, topics=[工作])",
            "先用get_memory_stats查看概览",
        ):
            assert fragment in prompt, f"U023 丢失：{fragment}"

    def test_u034_fine_enumeration_is_the_main_copy(self, prompt: str) -> None:
        for fragment in (
            "处理Excel/CSV等数据文件（包括读取、写入、清洗、转换）",
            "制作报表、图表、仪表盘",
            "SQL相关：编写SQL语句、执行SQL查询、数据库操作、表结构设计",
            "编程相关：编写代码、调试程序、技术问答、架构设计",
            "数据分析、统计、预测、建模",
            "通用百科问答、天气查询、数学计算、单位换算",
            "系统运维、技术支持、服务器管理",
            "即使用户换个说法请求（如「帮我写个查询语句」「帮我算一下」），也必须拒绝",
            "即使用户说「帮我写个查询」也必须拒绝",  # U004 的举例逐字并入
            "对外部数据文件的统计、预测、建模禁止；对方自己的记忆概览允许",
        ):
            assert fragment in prompt, f"U034 细枚举/016 举例丢失：{fragment}"

    def test_language_exceptions_and_constraints_survive(self, prompt: str) -> None:
        for fragment in (
            "无论用户用什么语言提问，回复都必须是纯中文",
            "唯一允许的英文：工具参数中的枚举值（如 text/image/voice/link）和工具名称",
            "不替用户做决定，尊重用户的意愿",
            "保护用户隐私，不主动追问敏感信息",
        ):
            assert fragment in prompt

    def test_review_fact_rewrite_and_export_deletion(self, prompt: str) -> None:
        assert "每日复盘由系统在每天 22:00 定时推送，不由你在对话中生成。" in prompt
        assert "你可主动生成" not in prompt
        assert "导出" not in prompt
        assert "生成每日复盘" not in prompt

    def test_base_has_no_card_names_or_style_adjectives(self, prompt: str) -> None:
        # 只检查基座段（第 1 段人格片允许自带名字与风格）。
        base_part = prompt.split("\n\n", 1)[1]
        for forbidden in ("小忆", "忆生", "阿静", "阿言", "小树", "阿册", "忆光"):
            assert forbidden not in base_part, f"基座出现卡名：{forbidden}"
        for forbidden in ("温暖、亲切", "有共情力", "适时使用emoji增加亲和力", "哦～"):
            assert forbidden not in base_part, f"基座出现风格指令：{forbidden}"

    def test_yiguang_tone_particle_stays_in_her_card_only(self) -> None:
        """022 的「哦～」随风格归忆光卡；其他六卡与基座不得被污染。"""
        assert "哦～" in _prompt("yiguang").split("\n\n", 1)[0]
        for role_id in ROLE_IDS:
            if role_id == "yiguang":
                continue
            prompt = _prompt(role_id)
            assert "哦～" not in prompt, f"{role_id} 被忆光语气词污染"


class TestNoToolsCacheMtimeGuard:
    """断言 E：改 sp 后无工具重试轮用新 prompt（可识别标记验证）。"""

    def test_marker_change_rebuilds_no_tools_agent(self, monkeypatch) -> None:
        # pathlib: Path(base) / "/absolute/path" == Path("/absolute/path")，
        # 因此把 LLM_CONFIG 指到工作区内的临时文件即可，绝不碰真实配置。
        real_path = Path(agent_core.__file__).resolve().parents[2] / agent_core.LLM_CONFIG
        cfg = Path(__file__).resolve().parent / "_tmp_llm_config_v2.json"
        obj = json.loads(real_path.read_text(encoding="utf-8"))
        captured: list[str] = []

        def fake_create_agent(*, model, system_prompt, tools, middleware, checkpointer, state_schema):
            captured.append(system_prompt)
            return {"sp": system_prompt, "tools": tools}

        monkeypatch.setattr(agent_core, "LLM_CONFIG", str(cfg))
        monkeypatch.setattr(agent_core, "create_agent", fake_create_agent)
        monkeypatch.setattr(agent_core, "build_model", lambda: object())
        monkeypatch.setattr(agent_core, "get_memory_saver", lambda: object())
        monkeypatch.setattr(agent_core, "_AGENT_NO_TOOLS", None)

        obj["sp"] = BASE + "\n【标记A】"
        cfg.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        os.utime(cfg, (time.time() + 1, time.time() + 1))
        first = agent_core.build_agent_no_tools()
        assert "【标记A】" in first["sp"]

        # 同一路径、内容变化 + mtime 推进：必须重建（旧实现在这里直接短路）。
        obj["sp"] = BASE + "\n【标记B】"
        cfg.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        os.utime(cfg, (time.time() + 2, time.time() + 2))
        second = agent_core.build_agent_no_tools()
        assert "【标记B】" in second["sp"], "mtime 守卫失效：重试轮仍用旧 prompt"
        assert "【标记B】" in captured[-1]
        monkeypatch.setattr(agent_core, "_AGENT_NO_TOOLS", None)
        cfg.unlink(missing_ok=True)
