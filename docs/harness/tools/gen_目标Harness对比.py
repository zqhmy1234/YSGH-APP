#!/usr/bin/env python3
"""Corrected old-vs-new harness comparison.

Key corrections:
- writes cross the process boundary: agent -> backend API -> B5 canonical ledger
- recall cross the process boundary: agent -> backend search kernel -> Qdrant/BGE/PG
- B5 canonical ledger already exists (migration f6a7b8c9d0e1); it is wiring, not new schema
- 6 memory tools change, 6 others do not (5 collections + fetch)
"""
from __future__ import annotations

from pathlib import Path

W, H = 2600, 1640
OUT = Path(__file__).resolve().parent.parent / "assets" / "目标Harness对比.svg"

INK = "#16202A"
MUTED = "#5B6572"
LINE = "#CBD5E1"
BG = "#F7F9FC"
BLUE = "#2563EB"
BLUE_BG = "#EFF6FF"
GREEN = "#059669"
GREEN_BG = "#ECFDF5"
ORANGE = "#B45309"
ORANGE_BG = "#FFFBEB"
ROSE = "#BE123C"
ROSE_BG = "#FFF1F2"
GREY = "#6B7280"
GREY_BG = "#F3F4F6"
WHITE = "#FFFFFF"


def esc(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def rect(x, y, w, h, fill=WHITE, stroke=LINE, rx=14, sw=1.5, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d}/>'
    )


def text(x, y, value, size=18, fill=INK, weight="normal", anchor="start"):
    return (
        f'<text x="{x}" y="{y}" font-family="PingFang SC, Noto Sans CJK SC, Helvetica, Arial" '
        f'font-size="{size}" font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">{esc(value)}</text>'
    )


def block(x, y, lines, size=16, fill=INK, line_height=23, weight="normal"):
    return "".join(
        text(x, y + i * line_height, line, size=size, fill=fill, weight=weight)
        for i, line in enumerate(lines)
    )


def arrow(x1, y1, x2, y2, color=BLUE, width=2.4, dash=None, marker="arrow-blue"):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return (
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" '
        f'stroke-width="{width}"{d} marker-end="url(#{marker})"/>'
    )


def polyline(points, color=BLUE, width=2.2, dash=None, marker="arrow-blue"):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    pts = " ".join(f"{x},{y}" for x, y in points)
    return (
        f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="{width}"{d} '
        f'marker-end="url(#{marker})"/>'
    )


def badge(x, y, label, fg=GREEN, bg=GREEN_BG):
    w = max(78, 18 + len(label) * 15.5)
    return rect(x, y, w, 30, fill=bg, stroke=fg, rx=15, sw=1.2) + text(
        x + w / 2, y + 21, label, size=15, fill=fg, weight="700", anchor="middle"
    )


def section(x, y, label, color=INK):
    return text(x, y, label, size=20, fill=color, weight="800")


def lane_label(x, y, label, color):
    return text(x, y, label, size=17, fill=color, weight="800")


svg = [
    f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">',
    "<defs>",
    '<marker id="arrow-blue" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="#2563EB"/></marker>',
    '<marker id="arrow-green" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="#059669"/></marker>',
    '<marker id="arrow-grey" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="#6B7280"/></marker>',
    '<marker id="arrow-rose" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="#BE123C"/></marker>',
    '<marker id="arrow-orange" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="#B45309"/></marker>',
    "</defs>",
    f'<rect width="{W}" height="{H}" fill="{BG}"/>',
    text(56, 70, "新旧 Harness 对比·修正版：主链不动，记忆改成跨进程的 canonical 记账与召回", size=38, weight="800"),
    text(
        56,
        106,
        "左：现在（legacy 直连旧表）　｜　右：同一 legacy + 把 HEAD 旧 harness 已实现过的机制接回 backend　｜　竖虚线＝进程边界",
        size=18,
        fill=MUTED,
    ),
]

# Panels
svg.append(rect(40, 140, 1240, 1470, fill=WHITE, stroke="#D7DEE8", rx=24, sw=2))
svg.append(rect(1320, 140, 1240, 1470, fill=WHITE, stroke="#D7DEE8", rx=24, sw=2))
svg.append(rect(40, 140, 1240, 8, fill=BLUE, stroke=BLUE, rx=4, sw=0))
svg.append(rect(1320, 140, 1240, 8, fill=GREEN, stroke=GREEN, rx=4, sw=0))

# Left header
svg.append(text(70, 190, "现在：团队自研 Legacy Harness", size=28, weight="800"))
svg.append(text(70, 220, "12 工具 · Agent 直连旧 memories 表 · 没有 evidence / 双时间", size=16, fill=MUTED))
svg.append(badge(1130, 166, "当前主链", fg=BLUE, bg=BLUE_BG))

# Right header
svg.append(text(1350, 190, "修正目标：同一主链 + 记忆机制接回", size=28, weight="800"))
svg.append(text(1350, 220, "机制不是从零学 Linger：HEAD 38d263e 旧 harness 已实现过；工作树已删除、未提交", size=16, fill=MUTED))
svg.append(badge(2260, 166, "目标态", fg=GREEN, bg=GREEN_BG))

# Process lane separators and labels
svg.append(text(70, 258, "Agent 进程", size=17, fill=BLUE, weight="800"))
svg.append(text(830, 258, "Backend 进程", size=17, fill=GREY, weight="800"))
svg.append('<line x1="740" y1="240" x2="740" y2="1560" stroke="#B9C2CF" stroke-width="2" stroke-dasharray="7 6"/>')
svg.append(text(1350, 258, "Agent 进程", size=17, fill=GREEN, weight="800"))
svg.append(text(2110, 258, "Backend 进程", size=17, fill=GREY, weight="800"))
svg.append('<line x1="2020" y1="240" x2="2020" y2="1560" stroke="#B9C2CF" stroke-width="2" stroke-dasharray="7 6"/>')

# ================= LEFT =================
# Row 1
svg.append(rect(70, 280, 630, 70, fill=BLUE_BG, stroke=BLUE))
svg.append(text(88, 308, "legacy_agent_main.py", size=19, weight="800"))
svg.append(text(88, 334, "POST /v1/chat · /v1/chat/stream", size=15, fill=MUTED))
svg.append(rect(780, 280, 450, 70, fill=GREY_BG, stroke=GREY))
svg.append(text(798, 308, "Backend /api/v1/chat", size=19, weight="800"))
svg.append(text(798, 334, "JWT · X-Agent-Token · SSE 反代", size=15, fill=MUTED))
svg.append(arrow(780, 315, 700, 315, color=BLUE))

# Row 2 loop
svg.append(rect(70, 380, 630, 150, fill=BLUE_BG, stroke=BLUE, sw=2))
svg.append(text(90, 410, "agents/agent.py → create_agent(...)", size=21, weight="800", fill="#1E40AF"))
svg.append(block(90, 438, [
    "checkpointer：PostgreSQL · thread_id · 40 条消息窗口",
    "output validator + 无工具重试 · 悬空 tool_call 修复",
    "system prompt：config/agent_llm_config.json",
], size=15, fill="#1F2937", line_height=24))
svg.append(badge(600, 396, "不变", fg=GREEN, bg=GREEN_BG))
svg.append(arrow(385, 350, 385, 380, color=BLUE))

# Old table
svg.append(rect(780, 380, 450, 150, fill=ROSE_BG, stroke="#FDA4AF"))
svg.append(text(798, 410, "旧 memories 表", size=19, weight="800", fill="#9F1239"))
svg.append(block(798, 438, [
    "content + summary + 模型自报标签",
    "没有 evidence 列",
    "没有 valid_from / recorded_at",
    "没有 superseded_by / change log",
], size=15, fill="#7F1D1D", line_height=24))
svg.append(arrow(700, 600, 800, 510, color=ROSE, marker="arrow-rose"))
svg.append(text(705, 575, "SQL 直连", size=14, fill=ROSE, weight="700"))

# Tools
svg.append(rect(70, 570, 630, 185, fill=WHITE, stroke=BLUE))
svg.append(text(90, 600, "12 个工具（实测）", size=19, weight="800", fill=BLUE))
svg.append(block(90, 628, [
    "记忆 6：save / search / recent / stats",
    "　　　 update_summary / delete",
    "收藏 5：save / search / knowledge_summary",
    "　　　 delete_collection / link_memory",
    "抓取 1：fetch_url_content",
    "search：本地 ilike 先，再合并 backend RAG",
], size=14, fill=INK, line_height=22))
# Backend search
svg.append(rect(780, 570, 450, 185, fill=GREY_BG, stroke=LINE))
svg.append(text(798, 600, "Backend /api/v1/search/agent", size=18, weight="800"))
svg.append(block(798, 628, [
    "Qdrant + BGE-M3 dense/sparse",
    "time_from/to = payload filter",
    "没有统一 RRF 计票 / 没有双列",
    "failure 可能表现为空列表",
], size=15, fill=MUTED, line_height=24))
svg.append(arrow(700, 680, 780, 680, color=GREY, marker="arrow-grey"))
svg.append(text(703, 668, "HTTP", size=13, fill=GREY, weight="700"))

# reliability / LLM
svg.append(rect(70, 790, 300, 85, fill=WHITE, stroke=LINE))
svg.append(text(88, 818, "llm_provider.py", size=17, weight="800"))
svg.append(text(88, 842, "qwen3.8-flash / DeepSeek", size=14, fill=MUTED))
svg.append(text(88, 862, "不是 Lingqu", size=13, fill=ROSE, weight="700"))
svg.append(polyline([(100, 530), (58, 530), (58, 832), (70, 832)], color=BLUE, width=2.2))
svg.append(rect(400, 790, 300, 85, fill=WHITE, stroke=LINE))
svg.append(text(418, 818, "可靠性", size=17, weight="800"))
svg.append(text(418, 842, "token / degradation / /health", size=14, fill=MUTED))
svg.append(text(418, 862, "output validator", size=14, fill=MUTED))

# checkpoint / persona
svg.append(rect(780, 790, 450, 85, fill=GREY_BG, stroke=LINE))
svg.append(text(798, 818, "LangGraph checkpoint", size=17, weight="800"))
svg.append(text(798, 842, "PostgreSQL · thread_id", size=14, fill=MUTED))
svg.append(polyline([(660, 530), (715, 530), (715, 832), (780, 832)], color=GREY, width=1.8, dash="5 5", marker="arrow-grey"))
svg.append(rect(780, 900, 450, 80, fill=WHITE, stroke=LINE, dash="6 5"))
svg.append(text(798, 928, "Persona / 角色卡（旁路）", size=17, weight="800", fill=MUTED))
svg.append(text(798, 952, "backend persona 选 gentle-friend；legacy 不读 assets/cards", size=13, fill=MUTED))

# Pain
svg.append(rect(70, 900, 630, 200, fill=ROSE_BG, stroke="#FDA4AF"))
svg.append(text(90, 930, "现状四个硬瓶颈", size=18, weight="800", fill="#9F1239"))
svg.append(block(90, 960, [
    "写入无 evidence / 无双时间 / 无 change log。",
    "更正新旧并列，夜间加工可能覆盖用户修正。",
    "召回没有统一计票；时间硬过滤；原文摘要混排。",
    "通道失败可能显示“没记录”，没有 partial/gap。",
], size=14, fill="#7F1D1D", line_height=24))

# Ghost
svg.append(rect(70, 1130, 1160, 90, fill=GREY_BG, stroke=GREY, dash="8 6"))
svg.append(text(90, 1160, "已删除：Agent-v3 五角色 harness（工作树 D，HEAD 38d263e 里还在）", size=18, weight="800", fill=GREY))
svg.append(text(90, 1188, "Orchestrator + Muse / Librarian / Provenance / Sculptor / Serendipity：不恢复整套，只取回记忆机制", size=14, fill=GREY))

# footnote
svg.append(text(70, 1260, "注：memories 表没有 evidence / valid_from / recorded_at；不要往旧表硬加字段。", size=14, fill=ROSE, weight="700"))
svg.append(text(70, 1288, "注：旧 harness 的 ledger / librarian / nightly 已在 HEAD 实现过这些机制；工作树删除只是未提交状态。", size=14, fill=MUTED))

# ================= RIGHT =================
# Row 1
svg.append(rect(1350, 280, 630, 70, fill=GREEN_BG, stroke=GREEN))
svg.append(text(1368, 308, "legacy_agent_main.py", size=19, weight="800"))
svg.append(text(1368, 334, "POST /v1/chat · /v1/chat/stream", size=15, fill=MUTED))
svg.append(rect(2060, 280, 460, 70, fill=GREY_BG, stroke=GREY))
svg.append(text(2078, 308, "Backend /api/v1/chat", size=19, weight="800"))
svg.append(text(2078, 334, "JWT · X-Agent-Token · SSE 反代", size=15, fill=MUTED))
svg.append(arrow(2060, 315, 1980, 315, color=GREEN, marker="arrow-green"))

# Loop
svg.append(rect(1350, 380, 630, 150, fill=GREEN_BG, stroke=GREEN, sw=2))
svg.append(text(1370, 410, "agents/agent.py → create_agent(...)", size=21, weight="800", fill="#065F46"))
svg.append(block(1370, 438, [
    "checkpointer / 40 条窗口 / output validator：不动",
    "不移植 runAgentTask；不引入第二个 loop",
    "SSE / thread_id / user_id fail-closed：不动",
    "角色卡 / Persona 旁路不变；Lingqu 不引入",
], size=14, fill="#1F2937", line_height=22))
svg.append(badge(1880, 396, "不变", fg=GREEN, bg=GREEN_BG))
svg.append(arrow(1665, 350, 1665, 380, color=GREEN, marker="arrow-green"))

# Memory API
svg.append(rect(2060, 380, 460, 120, fill=GREEN_BG, stroke=GREEN))
svg.append(text(2078, 408, "Backend Memory API（已有）", size=18, weight="800", fill="#065F46"))
svg.append(text(2078, 434, "POST /api/v1/memory/agent · GET 同路径", size=14, fill="#065F46"))
svg.append(text(2078, 454, "propose → validate → commit；整批失败回滚", size=13, fill="#065F46"))
svg.append(text(2078, 476, "agent 只走 HTTP，不直连 canonical 表", size=13, fill=MUTED))

# B5 ledger
svg.append(rect(2060, 510, 460, 130, fill=GREEN_BG, stroke=GREEN, sw=2))
svg.append(text(2078, 540, "B5 canonical ledger（已存在）", size=18, weight="800", fill="#065F46"))
svg.append(block(2078, 566, [
    "memory_entries / fact_claims / corrections",
    "batches / change_log / drafts",
    "迁移 f6a7b8c9d0e1 · 不是新增，是接线",
    "change log 由应用写，模型不写",
], size=13, fill="#065F46", line_height=20))
svg.append(arrow(2290, 500, 2290, 510, color=GREEN, marker="arrow-green"))

# Tools
svg.append(rect(1350, 570, 630, 180, fill=WHITE, stroke=GREEN, sw=2))
svg.append(text(1370, 600, "12 个工具：接口名不变，背后分叉", size=18, weight="800", fill="#065F46"))
svg.append(block(1370, 628, [
    "受影响 6：save / search / recent / stats",
    "　　　　　 update_summary / delete",
    "不动 6：collection 5 + fetch_url_content",
    "save/update/delete → Memory API；recent/stats → read model；search → Search API",
], size=14, fill=INK, line_height=22))
svg.append(arrow(1980, 640, 2060, 460, color=GREEN, marker="arrow-green"))
svg.append(text(1994, 600, "HTTP 写", size=13, fill=GREEN, weight="700"))

# Search API
svg.append(rect(2060, 660, 460, 130, fill=GREEN_BG, stroke=GREEN))
svg.append(text(2078, 690, "Backend Search Kernel", size=18, weight="800", fill="#065F46"))
svg.append(block(2078, 716, [
    "dense/sparse = Qdrant+BGE-M3 真身",
    "keyword / time / ledger 多路",
    "RRF k=60 · alternates≤6 · 双列 S/W · 时间加权",
    "partial/gap 显式；empty 只在原文列查过后报",
], size=13, fill="#065F46", line_height=22))
svg.append(arrow(1980, 710, 2060, 730, color=GREEN, marker="arrow-green"))
svg.append(text(1994, 692, "HTTP 搜", size=13, fill=GREEN, weight="700"))

# Qdrant
svg.append(rect(2060, 810, 460, 85, fill=GREY_BG, stroke=LINE))
svg.append(text(2078, 838, "Qdrant + BGE-M3", size=17, weight="800"))
svg.append(text(2078, 862, "dense + sparse 保留；关键词只做精确补充", size=13, fill=MUTED))
svg.append(arrow(2290, 790, 2290, 810, color=GREEN, marker="arrow-green"))
# Search reads ledger
svg.append(arrow(2180, 660, 2180, 640, color=GREEN, marker="arrow-green", width=1.8))
svg.append(text(2184, 652, "读", size=12, fill=GREEN, weight="700"))

# LLM / checkpoint
svg.append(rect(1350, 790, 300, 85, fill=WHITE, stroke=LINE))
svg.append(text(1368, 818, "llm_provider.py", size=17, weight="800"))
svg.append(text(1368, 842, "qwen3.8-flash / DeepSeek", size=14, fill=MUTED))
svg.append(text(1368, 862, "不是 Lingqu", size=13, fill=ROSE, weight="700"))
svg.append(polyline([(1380, 530), (1335, 530), (1335, 832), (1350, 832)], color=BLUE, width=2.0))
svg.append(rect(1660, 790, 320, 85, fill=GREY_BG, stroke=LINE))
svg.append(text(1678, 818, "LangGraph checkpoint", size=17, weight="800"))
svg.append(text(1678, 842, "PostgreSQL · thread_id", size=14, fill=MUTED))
svg.append(polyline([(1950, 530), (2000, 530), (2000, 832), (1980, 832)], color=GREY, width=1.8, dash="5 5", marker="arrow-grey"))

# Fact job
svg.append(rect(2060, 920, 460, 100, fill=ORANGE_BG, stroke=ORANGE))
svg.append(text(2078, 950, "Backend Fact Job（后台）", size=18, weight="800", fill="#92400E"))
svg.append(block(2078, 976, [
    "3000 字窗口 · 内容 hash · batch key 幂等",
    "重跑不出双份；失败窗口下次重试",
], size=14, fill="#92400E", line_height=21))
svg.append(polyline([(2520, 970), (2540, 970), (2540, 575), (2520, 575)], color=ORANGE, width=2.0, marker="arrow-orange"))

# Change list
svg.append(rect(1350, 920, 630, 240, fill=GREEN_BG, stroke="#A7F3D0"))
svg.append(text(1370, 950, "变化清单", size=18, weight="800", fill="#065F46"))
svg.append(block(1370, 982, [
    "记忆 6：3 写/2 读 → Memory API；1 搜 → Search Kernel。",
    "读：search 等 → Backend Search Kernel → Qdrant/BGE + ledger。",
    "加工：Backend worker → 同一 ledger，batch hash 幂等。",
    "证据：每条 entry 必带 evidence，双时间 + change log。",
    "边界：不恢复五角色，不移植 runAgentTask，不直连 canonical。",
], size=14, fill="#064E3B", line_height=26))

# Source badge
svg.append(rect(1350, 1190, 1170, 80, fill=GREY_BG, stroke=GREY, dash="7 5"))
svg.append(text(1370, 1220, "机制来源：HEAD 38d263e 旧 harness（ledger / librarian / nightly）", size=17, weight="800", fill=GREY))
svg.append(text(1370, 1246, "语义来自 Hindsight 记忆内核 + Linger RRF；实现从 HEAD 取回，接线到 legacy，不恢复整套。", size=13, fill=MUTED))

# Old-harness weaknesses
svg.append(rect(1350, 1280, 1170, 150, fill=ORANGE_BG, stroke="#FCD34D"))
svg.append(text(1370, 1310, "取回时别照抄的旧 harness 弱点", size=18, weight="800", fill="#92400E"))
svg.append(block(1370, 1340, [
    "① pg_memory 未联调；四层被 backend_memory 折叠成两层（PREFERENCE/ASSET → narrative）。",
    "② digest 不带 evidence_id；时间仍是硬过滤；test_linger_parity 用 FakeSearch 忽略日期（空验证）。",
    "③ 迁移期：旧 memories 表暂留、B5 并行；投影/回填/切换点未拍板。",
], size=13, fill="#92400E", line_height=24))

# Bottom note
svg.append(text(70, 1360, "结论：主链不变；变的是“写哪里、怎么记账、谁来召回、跨进程走哪条 API”。", size=19, weight="800", fill=INK))
svg.append(text(70, 1392, "schema 边界：不往 memories 旧表加 evidence；用已存在的 B5 canonical ledger（f6a7b8c9d0e1）。", size=15, fill=ROSE, weight="700"))
svg.append(text(70, 1420, "工具边界：6 个记忆工具受影响；5 个收藏工具 + fetch_url_content 不动。", size=15, fill=MUTED))
svg.append(text(70, 1448, "召回边界：Qdrant/BGE 与时间过滤都在 backend；agent 只收 SearchResult（grounded/partial/empty）。", size=15, fill=MUTED))

svg.append("</svg>")
OUT.write_text("".join(svg), encoding="utf-8")
print(OUT)
