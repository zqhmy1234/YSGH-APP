"""回执渲染契约（零网络 / 零 DB）：格式归代码，模型只贴 receipt。

这些用例守的是「回执不再由模型自由发挥」这件事：
  · 字段顺序稳定、可被下游按位置解析
  · 空值不补占位（宁可少一段，也不编「无」）
  · 内部字段（entry_id / content_format）永不出现
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT / "agent" / "src") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "agent" / "src"))

from tools.receipt import (  # noqa: E402
    CONTENT_PREVIEW_CHARS,
    render_collection_receipt,
    render_memory_receipt,
)

CFG = json.loads(
    (_REPO_ROOT / "agent" / "config" / "agent_llm_config.json").read_text(encoding="utf-8")
)


def test_memory_receipt_has_fixed_five_segments() -> None:
    line = render_memory_receipt(
        content="今天带孩子去看病，她没哭。",
        category="事件",
        mood="平静",
        topics=["家庭", "健康"],
    )
    parts = line.split("｜")
    assert parts[0] == "已保存"
    assert parts[1] == "今天带孩子去看病，她没哭。"
    assert parts[2] == "事件"
    assert parts[3] == "平静"
    assert parts[4] == "家庭、健康"
    assert len(parts) == 5, "没有同行/地点时不得追加空段"


def test_optional_segments_only_appear_when_present() -> None:
    line = render_memory_receipt(
        content="和妈妈去了菜场",
        category="事件",
        mood="平静",
        topics=["生活"],
        people=["妈妈"],
        location="菜场",
    )
    assert line.endswith("｜同行：妈妈｜地点：菜场")
    no_place = render_memory_receipt(
        content="和妈妈去了菜场", category="事件", mood="平静", topics=["生活"], people=["妈妈"]
    )
    assert "地点" not in no_place


def test_content_is_previewed_not_full() -> None:
    long_text = "很长的内容" * 40
    line = render_memory_receipt(content=long_text, category="想法", mood="平静", topics=["认知"])
    assert long_text not in line
    assert len(line.split("｜")[1]) <= CONTENT_PREVIEW_CHARS


def test_topics_capped_and_accepts_json_string() -> None:
    assert render_memory_receipt(
        content="x", category="想法", mood="平静", topics='["学习","工作","生活"]'
    ).endswith("学习、工作"), "主题最多两个；JSON 字符串要能解析"
    assert render_memory_receipt(
        content="x", category="想法", mood="平静", topics="学习，工作"
    ).endswith("学习、工作"), "中文逗号分隔也要能解析"


def test_never_leaks_internal_fields() -> None:
    line = render_memory_receipt(
        content="某段记忆", category="事件", mood="平静", topics=["生活"], people=["同事"]
    )
    for forbidden in ("m_", "entry_id", "content_format", "collection_id"):
        assert forbidden not in line, f"回执泄漏内部字段 {forbidden}"


def test_collection_receipt_shape() -> None:
    line = render_collection_receipt(
        title="一篇讲睡眠的文章", content_type="文章", topics=["健康"], mood="平静"
    )
    parts = line.split("｜")
    assert parts[:4] == ["已收藏", "一篇讲睡眠的文章", "文章", "健康"]
    assert line.endswith("情绪：平静")
    # 没有标题时退回收到的正文前 50 字，不留空段
    fallback = render_collection_receipt(content="正文开头", content_type="帖子", topics=["兴趣"])
    assert fallback.split("｜")[1] == "正文开头"


def test_sp_only_points_at_receipt_not_repeats_the_template() -> None:
    """sp 里不得再出现回执字段模板——模板归代码，prompt 只留指针。"""
    sp = CFG["sp"]
    assert "receipt" in sp, "协议层必须告诉模型去贴工具返回的 receipt"
    for gone in ("已保存｜", "已收藏｜", "前 50 字"):
        assert gone not in sp, f"回执模板又回到 sp：{gone}"
