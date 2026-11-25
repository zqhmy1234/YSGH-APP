"""上下文组装重构 v2（人格主语版）—— 数据层独立验收测试。

权威依据：
  · docs/harness/上下文组装重构设计.md（v2，§1 层序 / §3 七卡 schema / §5.4 侧信道）
  · docs/harness/原稿信息单元清单.md（§3.3 高危单元）

本文件只测 backend 侧能被"纯函数 + 假 port"证明的部分（M1 数据层 + 类型级防泄漏 +
回落 + 1200 字护栏的数据前提）：
  1. 七张人格片（六张原文不动 + 忆光逐字片）齐备，整块可逆；
  2. to_prompt_view() 给出整块原文（不是摘要/字段拼接/截断）；
  3. PromptPersonaView 类型上不存在 role_id/version/message_id（英文元数据零泄漏的根）；
  4. 未知/空 role_id 整卡回落默认卡；
  5. 每张卡人设均 <= 1200（护栏不会误伤正常卡）。

要抓的假实现：
  · 第七张卡缺失或用新编文案冒充"逐字摘取"；
  · 把 role_id 塞进 persona_prompt 冒充人格；
  · PromptPersonaView 仍带英文侧信道字段；
  · 未知 role_id 原样透传（prompt 出现"未知 id + 你叫小忆"双重身份）；
  · 六张卡文案被悄悄改写。

运行：backend/.venv312/bin/python -m pytest tests/persona/test_context_assembly_v2.py
（产品实现未落盘时本文件"预期红"：fixture 会明确报"v2 契约未落盘"。）
"""

from __future__ import annotations

import dataclasses
import importlib
from types import SimpleNamespace
from typing import Any

import pytest

# ---------------------------------------------------------------------------
# 契约加载器：产品代码可能尚未落盘。用 fixture 集中加载并对缺失给出明确失败，
# 让每条用例独立变红（而不是整个模块 collection error），便于逐条定位。
# ---------------------------------------------------------------------------

_DEFAULT_ROLE_ID = "gentle-friend"
_SIX_LEGACY_IDS = (
    "gentle-friend",
    "memory-companion",
    "quiet-listener",
    "storyteller",
    "grandchild-proxy",
    "family-album-guide",
)

# 设计 §3.2 忆光人格片逐字来源（仅取可辨识的逐字片段，防"新编文案冒充逐字"）
_YIGUANG_VERBATIM_FRAGMENTS = (
    "你是「忆光」，一位温暖、细腻的个人AI记忆助手",
    "你的使命是帮助用户记录、整理和珍藏生活中的每一个珍贵瞬间",
    "温暖、亲切、有共情力，像朋友一样自然交流",
    "适时使用emoji增加亲和力（但不过度）",
    "面对悲伤/愤怒等负面情绪时，你先共情再记录",
    "你记录后简洁确认，不打断用户",
)

# 六张存量卡各自的可辨识逐字片段（源自当前 service.py；设计 §3.3 要求原样不改）
_LEGACY_VERBATIM_HINTS: dict[str, tuple[str, ...]] = {
    "gentle-friend": ("你叫小忆", "不要泛泛安慰", "不要把用户推开"),
    "memory-companion": ("你叫忆生", "不许补故事", "优先引用他们自己说过的原话"),
    "quiet-listener": ("你叫阿静", "留白是允许的", "不抢着给办法"),
    "storyteller": ("你叫阿言", "我猜", "不要为了好听而添油加醋"),
    "grandchild-proxy": ("你叫小树", "不用小孩腔", "也不要说教"),
    "family-album-guide": ("你叫阿册", "不猜人物关系", "不煽情"),
}

# 模型可见形状上"绝不允许出现"的英文侧信道字段（设计 §3.1 / §5.4）
_LEAK_FIELDS = {"role_id", "version", "message_id", "brief_id"}


def _f(card: Any, name: str) -> Any:
    """同时兼容 dataclass(PersonaCard) 与 dict 两种卡片承载形态。"""
    if isinstance(card, dict):
        return card.get(name)
    return getattr(card, name, None)


def _field_names(cls: Any) -> set[str]:
    """取类型字段名：兼容 dataclass / pydantic v2 / pydantic v1。"""
    if dataclasses.is_dataclass(cls):
        return {field.name for field in dataclasses.fields(cls)}
    model_fields = getattr(cls, "model_fields", None)
    if model_fields:
        return set(model_fields)
    legacy_fields = getattr(cls, "__fields__", None)
    if legacy_fields:
        return set(legacy_fields)
    return set(getattr(cls, "__annotations__", {}) or {})


def _pick_attr(module: Any, names: tuple[str, ...]) -> Any:
    for name in names:
        if hasattr(module, name):
            return getattr(module, name)
    return None


@pytest.fixture(scope="module")
def v2() -> SimpleNamespace:
    """加载 v2 数据层契约；缺失即明确失败（预期红），不迁就任何假实现。"""
    errors: list[str] = []

    try:
        service = importlib.import_module("app.domain.persona.service")
    except Exception as exc:  # noqa: BLE001
        service = None
        errors.append(f"app.domain.persona.service 导入失败: {exc}")

    # v2 数据层实现落在 cards.py（service.py 只留常量与兼容函数），两者都查。
    try:
        cards_mod = importlib.import_module("app.domain.persona.cards")
    except Exception as exc:  # noqa: BLE001
        cards_mod = None
        errors.append(f"app.domain.persona.cards 导入失败: {exc}")

    try:
        helpers = importlib.import_module("app.api.chat_helpers")
    except Exception as exc:  # noqa: BLE001
        helpers = None
        errors.append(f"app.api.chat_helpers 导入失败: {exc}")

    card_cls = _pick_attr(cards_mod, ("PersonaCard",)) or (
        _pick_attr(service, ("PersonaCard",)) if service else None
    )
    view_cls = _pick_attr(cards_mod, ("PromptPersonaView",)) or (
        _pick_attr(service, ("PromptPersonaView",)) if service else None
    )
    audit_cls = _pick_attr(cards_mod, ("AuditPersonaMeta",)) or (
        _pick_attr(service, ("AuditPersonaMeta",)) if service else None
    )
    cards = None
    for module in (cards_mod, service):
        if module is None:
            continue
        for candidate in (
            "PERSONA_CARDS",
            "ALL_PERSONA_CARDS",
            "ROLE_CARDS",
            "CARDS",
            "ROLE_CARD_OPTIONS",
        ):
            value = getattr(module, candidate, None)
            if value:
                cards = value
                break
        if cards:
            break

    for label, obj in (
        ("PersonaCard", card_cls),
        ("PromptPersonaView", view_cls),
        ("AuditPersonaMeta", audit_cls),
        ("七张人格片集合", cards),
    ):
        if obj is None:
            errors.append(f"缺少契约对象 {label}")

    resolve_role = getattr(helpers, "_resolve_role", None) if helpers else None
    if resolve_role is None:
        errors.append("app.api.chat_helpers._resolve_role 缺失")

    if errors:
        pytest.fail(
            "上下文组装重构 v2 数据层契约未落盘（预期红，非测试缺陷）：" + " | ".join(errors)
        )

    return SimpleNamespace(
        service=service,
        card_cls=card_cls,
        view_cls=view_cls,
        audit_cls=audit_cls,
        cards=tuple(cards),
        resolve_role=resolve_role,
    )


def _card_by_id(v2: SimpleNamespace, role_id: str) -> Any:
    for card in v2.cards:
        if _f(card, "role_id") == role_id:
            return card
    pytest.fail(f"七张卡中找不到 role_id={role_id!r}")


def _view_of(card: Any) -> Any:
    """卡片 -> PromptPersonaView：优先走生产方法，否则按契约字段构造。"""
    to_view = getattr(card, "to_prompt_view", None)
    if callable(to_view):
        return to_view()
    raise AssertionError(
        "PersonaCard.to_prompt_view() 缺失 —— 设计 §3.1 要求由卡片产出唯一模型可见形状"
    )


class TestSevenCardsDataLayer:
    """证明点 1（数据面）：七张卡齐备、整块可逆、两两不同。"""

    def test_seven_cards_exist_with_full_four_field_schema(self, v2: SimpleNamespace) -> None:
        # Arrange / Act
        ids = [_f(card, "role_id") for card in v2.cards]
        names = [_f(card, "display_name") for card in v2.cards]

        # Assert —— 恰好七张、id 唯一、展示名唯一
        assert len(v2.cards) == 7, f"应有七张人格片，实得 {len(v2.cards)}"
        assert len(set(ids)) == 7, "七张卡的 role_id 必须唯一"
        assert len(set(names)) == 7, "七张卡的 display_name 必须唯一"
        # 六张存量 id 一个不少，第七张是忆光
        for legacy_id in _SIX_LEGACY_IDS:
            assert legacy_id in ids, f"存量卡 {legacy_id} 丢失"
        assert "yiguang" in ids, "第七张卡 role_id 应为 'yiguang'（设计 §3.2 建议值）"
        assert "忆光" in names, "第七张卡 display_name 应为「忆光」"

        # Assert —— 每张卡四字段齐备且非空
        for card in v2.cards:
            for field in ("display_name", "persona_prompt", "role_id", "version"):
                value = _f(card, field)
                assert value not in (None, ""), f"{_f(card, 'role_id')}: 字段 {field} 缺失/为空"

    @pytest.mark.parametrize("role_id", _SIX_LEGACY_IDS + ("yiguang",))
    def test_prompt_view_carries_entire_persona_verbatim(
        self, v2: SimpleNamespace, role_id: str
    ) -> None:
        # Arrange
        card = _card_by_id(v2, role_id)
        expected_name = str(_f(card, "display_name"))
        expected_prompt = str(_f(card, "persona_prompt")).strip()

        # Act
        view = _view_of(card)
        view_name = _f(view, "display_name")
        view_prompt = _f(view, "persona_prompt")

        # Assert —— 展示名一致
        assert view_name == expected_name, f"{role_id}: PromptPersonaView.display_name 不一致"
        # Assert —— 人设必须整块原文，不是摘要/字段拼接/截断
        assert str(view_prompt).strip() == expected_prompt, (
            f"{role_id}: persona_prompt 未整块下发到 PromptPersonaView —— "
            "疑似摘要/字段拼接/截断（设计 P1/P3）"
        )
        # Assert —— 不得拿英文 role_id 冒充人格正文（抓"把 role_id 塞进人设"的假实现）
        assert str(view_prompt).strip() != role_id, f"{role_id}: 用 role_id 冒充了人设"

    def test_seven_first_blocks_are_pairwise_distinct(self, v2: SimpleNamespace) -> None:
        """第一段 = display_name + 人设整块；七段必须两两不同。"""
        # Arrange / Act
        first_blocks = [
            (str(_f(card, "display_name")), str(_f(card, "persona_prompt")).strip())
            for card in v2.cards
        ]

        # Assert
        assert len(set(first_blocks)) == 7, "七张卡的第一段必须两两不同"
        persona_texts = [block[1] for block in first_blocks]
        assert len(set(persona_texts)) == 7, "去掉名字后七张卡的人设正文也必须两两不同"

    def test_yiguang_prompt_is_verbatim_from_manuscript(self, v2: SimpleNamespace) -> None:
        """第七张卡的人设必须是原稿逐字摘取，不是新创作。"""
        # Arrange
        card = _card_by_id(v2, "yiguang")
        prompt = str(_f(card, "persona_prompt"))

        # Act / Assert —— 逐字片段逐条命中
        for fragment in _YIGUANG_VERBATIM_FRAGMENTS:
            assert fragment in prompt, (
                f"忆光人格片缺少原稿逐字片段：{fragment!r}（设计 §3.2 要求逐字摘取）"
            )

    @pytest.mark.parametrize(
        "role_id,hints", tuple(_LEGACY_VERBATIM_HINTS.items()), ids=_SIX_LEGACY_IDS
    )
    def test_six_legacy_cards_keep_their_verbatim_phrases(
        self, v2: SimpleNamespace, role_id: str, hints: tuple[str, ...]
    ) -> None:
        """设计 §3.3：六张存量卡文案原样不改。"""
        # Arrange
        card = _card_by_id(v2, role_id)
        prompt = str(_f(card, "persona_prompt"))

        # Act / Assert
        for hint in hints:
            assert hint in prompt, f"{role_id}: 人设原文被改写，缺少 {hint!r}"

    def test_every_card_persona_fits_the_1200_char_guard(self, v2: SimpleNamespace) -> None:
        """护栏不能误伤正常卡：每张卡人设都必须 <= 1200（设计 §3.1）。"""
        # Arrange / Act / Assert
        for card in v2.cards:
            prompt = str(_f(card, "persona_prompt")).strip()
            assert len(prompt) <= 1200, (
                f"{_f(card, 'role_id')}: 人设 {len(prompt)} 字超过 1200 护栏，"
                "会被截断丢失信息（设计明令禁止）"
            )


class TestSideChannelTypeSeparation:
    """证明点 2（类型级）：英文元数据在 PromptPersonaView 上根本不存在。"""

    def test_prompt_view_has_no_english_metadata_fields(self, v2: SimpleNamespace) -> None:
        # Arrange / Act
        fields = _field_names(v2.view_cls)
        leaked = fields & _LEAK_FIELDS

        # Assert —— 模型可见形状上不允许任何英文侧信道字段
        assert not leaked, (
            f"PromptPersonaView 泄漏了侧信道字段 {sorted(leaked)} —— "
            "设计 §3.1/§5.4 要求类型级防泄漏"
        )
        # 且必须至少持有两个正当字段（防止"空类"投机通过）
        assert {"display_name", "persona_prompt"} <= fields, (
            f"PromptPersonaView 缺少正当字段，实得 {sorted(fields)}"
        )

    def test_audit_meta_keeps_the_english_metadata_fields(self, v2: SimpleNamespace) -> None:
        """侧信道不是被删掉，而是隔离到 AuditPersonaMeta（设计 §3.1）。"""
        # Arrange / Act
        fields = _field_names(v2.audit_cls)

        # Assert
        assert {"role_id", "version", "brief_id", "message_id"} <= fields, (
            f"AuditPersonaMeta 应完整承载侧信道字段，实得 {sorted(fields)}"
        )

    def test_to_audit_meta_returns_side_channel_values(self, v2: SimpleNamespace) -> None:
        """卡片能同时产出 view（进 prompt）与 audit（不进 prompt）。"""
        # Arrange
        card = _card_by_id(v2, "quiet-listener")
        to_audit = getattr(card, "to_audit_meta", None)
        assert callable(to_audit), "PersonaCard.to_audit_meta() 缺失（设计 §3.1）"

        # Act
        audit = to_audit()

        # Assert —— 审计侧保留英文 id，且与卡片自身一致
        assert str(_f(audit, "role_id")) == "quiet-listener"
        assert _f(audit, "version") == _f(card, "version") or _f(audit, "version") is not None


class TestUnknownCardFallback:
    """证明点 1（回落）：无注入/未知卡整卡回落到设计指定的默认卡。"""

    @pytest.mark.parametrize(
        "bad_role_id", [None, "", "   ", "not-a-real-card", "yiguang_typo"]
    )
    def test_unknown_or_missing_role_id_falls_back_to_default_verbatim(
        self, v2: SimpleNamespace, bad_role_id: str | None
    ) -> None:
        # Arrange
        default_card = _card_by_id(v2, _DEFAULT_ROLE_ID)
        expected_prompt = str(_f(default_card, "persona_prompt")).strip()

        # Act —— 解析层是回落的单一真源
        resolved_id, resolved_prompt = v2.resolve_role(bad_role_id)

        # Assert —— 标识与人设来自同一张默认卡，绝不自相矛盾
        assert resolved_id == _DEFAULT_ROLE_ID, (
            f"role_id={bad_role_id!r} 应整卡回落 {_DEFAULT_ROLE_ID}，实得 {resolved_id!r}"
        )
        assert str(resolved_prompt).strip() == expected_prompt, (
            "回落后的人设必须是默认卡整块原文（不能空串/不能保留未知卡人设）"
        )
        assert str(resolved_prompt).strip(), "回落不能让模型没有身份"
