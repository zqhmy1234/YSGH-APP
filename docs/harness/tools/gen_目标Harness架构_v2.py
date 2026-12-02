"""生成 docs/harness/assets/目标Harness架构_v2.svg。

目标态架构图：主链 + Lingqu 出口 + backend 记忆边界。不做新旧对比。
纯标准库，直接写 SVG 文本。
"""
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "assets" / "目标Harness架构_v2.svg"

BG = "#FFFFFF"
INK = "#1F2937"
MUTED = "#6B7280"
LINE = "#D1D5DB"
BLUE_BG = "#EFF6FF"
BLUE = "#2563EB"
TEAL_BG = "#F0FDFA"
TEAL = "#0D9488"
AMBER_BG = "#FFFBEB"
AMBER = "#D97706"
SLATE_BG = "#F8FAFC"


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def text(x, y, s, size=16, weight=400, fill=INK, anchor="start"):
    return (
        f'<text x="{x}" y="{y}" font-family="PingFang SC, Hiragino Sans GB, Microsoft YaHei, sans-serif" '
        f'font-size="{size}" font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">{esc(s)}</text>'
    )


def rect(x, y, w, h, fill=WHITE if (WHITE := "#FFFFFF") else BG, stroke=LINE, rx=12, sw=1.5, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d}/>'


def arrow(x1, y1, x2, y2, color=BLUE, marker="arrow-blue"):
    return (
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="2" '
        f'marker-end="url(#{marker})"/>'
    )


def box(x, y, w, h, title, sub, fill, stroke, tsize=17):
    return [
        rect(x, y, w, h, fill=fill, stroke=stroke),
        text(x + 18, y + 30, title, size=tsize, weight=700, fill=stroke),
        text(x + 18, y + 55, sub, size=13, fill=MUTED),
    ]


def main():
    W, H = 1320, 940
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">',
        "<defs>",
        '<marker id="arrow-blue" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M0 0L10 5L0 10Z" fill="#2563EB"/></marker>',
        '<marker id="arrow-teal" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M0 0L10 5L0 10Z" fill="#0D9488"/></marker>',
        '<marker id="arrow-amber" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M0 0L10 5L0 10Z" fill="#D97706"/></marker>',
        "</defs>",
        rect(0, 0, W, H, fill=BG, stroke=BG),
        text(56, 66, "目标 Harness 架构 · 正式主链 + Lingqu 出口 + canonical 记忆", size=32, weight=800),
        text(56, 100, "agent 负责编排 · backend 负责账本与召回 · Lingqu 负责模型出口", size=17, fill=MUTED),
    ]

    # 三列泳道
    parts += [
        rect(40, 140, 380, 740, fill=BLUE_BG, stroke=BLUE, rx=20),
        rect(450, 140, 400, 740, fill=TEAL_BG, stroke=TEAL, rx=20),
        rect(880, 140, 400, 740, fill=AMBER_BG, stroke=AMBER, rx=20),
        text(60, 178, "Agent 进程", size=19, weight=800, fill=BLUE),
        text(470, 178, "Lingqu 模型网关", size=19, weight=800, fill=TEAL),
        text(900, 178, "Backend 进程", size=19, weight=800, fill=AMBER),
    ]

    # Agent 进程
    parts += box(64, 206, 332, 78, "main.py → chat_service.py", "HTTP · SSE · 限流 · 身份注入", BLUE_BG, BLUE)
    parts += [arrow(230, 284, 230, 310)]
    parts += box(64, 312, 332, 78, "agents/agent.py", "LangGraph create_agent · 单例", BLUE_BG, BLUE)
    parts += [arrow(230, 390, 230, 416)]
    parts += box(64, 418, 332, 78, "12 个工具", "记忆 6 · 收藏 5 · 抓取 1", BLUE_BG, BLUE)
    parts += [arrow(230, 496, 230, 522)]
    parts += box(64, 524, 332, 78, "LingquChatModel", "BaseChatModel 适配器 · 协议翻译", BLUE_BG, BLUE)
    parts += [arrow(230, 602, 230, 628)]
    parts += box(64, 630, 332, 78, "checkpointer", "PostgreSQL · thread_id · 40 条窗口", BLUE_BG, BLUE)
    parts += [
        text(64, 748, "model = LingquChatModel", size=14, fill=BLUE),
        text(64, 778, "tools → backend HTTP 契约", size=14, fill=BLUE),
        text(64, 808, "进程内不直连 Qdrant / COS / canonical 表", size=13, fill=MUTED),
    ]

    # Lingqu
    parts += box(474, 206, 352, 78, "LingquGateway", "complete() · probe() · doctor()", TEAL_BG, TEAL)
    parts += [arrow(650, 284, 650, 310)]
    parts += box(474, 312, 352, 78, "catalog · 13 profiles / 5 providers", "purpose=chat · 故障转移链", TEAL_BG, TEAL)
    parts += [arrow(650, 390, 650, 416)]
    parts += box(474, 418, 352, 78, "SecretResolver", "统一 key + 单家覆盖 · 脱敏指纹", TEAL_BG, TEAL)
    parts += [arrow(650, 496, 650, 522)]
    parts += box(474, 524, 352, 78, "LiteLLMEngine", "唯一 import litellm 的位置", TEAL_BG, TEAL)
    parts += [arrow(650, 602, 650, 628)]
    parts += box(474, 630, 352, 78, "Telemetry", "环形缓冲 500 · 不含 prompt / key", TEAL_BG, TEAL)
    parts += [rect(474, 716, 352, 44, fill=TEAL_BG, stroke=TEAL, rx=10)]
    parts += [text(492, 744, "purpose=digest · Fact Job 模型调用", size=14, fill=TEAL)]
    parts += [
        text(474, 790, "DashScope · DeepSeek · Kimi", size=14, fill=TEAL),
        text(474, 816, "MiniMax · GLM", size=14, fill=TEAL),
        text(474, 842, "AGENT_LLM_BACKEND=lingqu|direct", size=13, fill=MUTED),
    ]

    # Backend
    parts += box(904, 206, 352, 78, "POST /api/v1/memory/agent", "canonical 账本写入 · evidence 必填", AMBER_BG, AMBER)
    parts += [arrow(1080, 284, 1080, 310)]
    parts += box(904, 312, 352, 78, "canonical 记忆账本 · 六表", "双时间 · 修正链 · batch 幂等", AMBER_BG, AMBER)
    parts += [arrow(1080, 390, 1080, 416)]
    parts += box(904, 418, 352, 78, "POST /api/v1/search/agent", "Recall Kernel · RRF k=60", AMBER_BG, AMBER)
    parts += [arrow(1080, 496, 1080, 522)]
    parts += box(904, 524, 352, 78, "Qdrant + BGE-M3", "dense / sparse · PG keyword", AMBER_BG, AMBER)
    parts += [arrow(1080, 602, 1080, 628)]
    parts += box(904, 630, 352, 78, "Fact Job（worker）", "3000 字窗 · hash 幂等 · digest 经 Lingqu", AMBER_BG, AMBER)
    parts += [
        text(904, 748, "双列：原文 S / 摘要 W", size=14, fill=AMBER),
        text(904, 778, "时间只加权 · partial / gap 三态", size=14, fill=AMBER),
        text(904, 808, "每条命中带 evidence_id", size=13, fill=MUTED),
    ]

    # 跨列箭头
    parts += [
        arrow(396, 245, 474, 245, color=TEAL, marker="arrow-teal"),
        text(408, 236, "model", size=12, fill=TEAL),
        arrow(396, 457, 904, 457, color=AMBER, marker="arrow-amber"),
        text(628, 448, "记忆工具 → backend HTTP 契约", size=13, fill=AMBER, anchor="middle"),
        arrow(904, 680, 828, 738, color=TEAL, marker="arrow-teal"),
        text(862, 706, "digest", size=12, fill=TEAL),
    ]

    parts += [
        rect(40, 898, 1240, 0, fill=BG, stroke=BG),
        text(56, 922, "职责边界：一条对话只有一个模型出口；记忆读写全部经 backend；三者之间只有契约。", size=14, fill=MUTED),
        "</svg>",
    ]

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(parts), encoding="utf-8")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
