#!/usr/bin/env python3
"""生成 docs/现状/架构/assets 下的架构图（SVG）。

为什么要脚本：图会随代码变，手画必然过期。这里所有坐标由数据算出，
改层、改模块、改状态只改上方常量，重跑即可。

分层口径（以 backend/app 代码为准，不看旧文档）：
  L0 基础设施   app/infra        — 适配器：DB/对象存储/队列/外部服务
  L1 领域规则   app/domain       — 纯业务规则，单一真源，不碰 IO
  L2 协议       app/ports        — Port/Protocol + DTO 契约
  L3 业务编排   app/api/rules + app/services — 用例编排、入口适配
  L4 编排器     —— 设计有、代码无（六条路由尚分散在 L3）
  L5 接入       FastAPI itself   — 鉴权/参数校验有；限流无；幂等下沉在 L0
  L6 端侧       不在本稿范围
"""
from __future__ import annotations

import pathlib

OUT = pathlib.Path(__file__).resolve().parents[1] / "docs/现状/架构/assets"
OUT.mkdir(parents=True, exist_ok=True)

INK = "#1F2933"
MUTED = "#5F6B7A"
LINE = "#C7CDD4"
FILL = "#FFFFFF"
BAND = "#F6F7F9"


def esc(s: str) -> str:
    return (
        s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


def text(x: int, y: int, s: str, size: int = 14, weight: int = 400, fill: str = INK, anchor: str = "start") -> str:
    return (
        f'<text x="{x}" y="{y}" font-family="PingFang SC, Hiragino Sans GB, sans-serif" '
        f'font-size="{size}" font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">{esc(s)}</text>'
    )


def box(x: int, y: int, w: int, h: int, fill: str = FILL, stroke: str = LINE, dash: str = "", rx: int = 10) -> str:
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" stroke-width="1"{d}/>'


def arrow(x1: int, y1: int, x2: int, y2: int, dash: str = "") -> str:
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return (
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{MUTED}" stroke-width="1.2"'
        f'{d} marker-end="url(#a)"/>'
    )


def svg(width: int, height: int, body: str, title: str) -> str:
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img">
<title>{esc(title)}</title>
<defs><marker id="a" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
<path d="M2 1L8 5L2 9" fill="none" stroke="{MUTED}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></marker></defs>
<rect width="{width}" height="{height}" fill="{FILL}"/>
{body}
</svg>
'''


# ── 图 1：七层总图 ────────────────────────────────────────────────
LAYERS = [
    ("L6", "端侧", "本人 / 子女 / 老人 / 妈妈 四端", "不在本稿", "#9AA5B1", "4 3"),
    ("L5", "接入", "FastAPI：鉴权 · 参数校验 · 错误码　（限流无；幂等下沉 L0）", "部分", INK, ""),
    ("L4", "编排器", "六条路由：陪伴 / 检索 / 摄入 / 回响 / 设置 / 混合", "设计有 · 代码无", "#B45309", "6 4"),
    ("L3", "业务编排", "app/api/rules（5）+ app/services（44）：用例编排 · 入口适配", "有", INK, ""),
    ("L2", "协议", "app/ports：Port / Protocol + DTO，不碰 SQLAlchemy", "有", INK, ""),
    ("L1", "领域规则", "app/domain：纯规则单一真源（分类 / 召回 / 共情 / 投影）", "有", INK, ""),
    ("L0", "基础设施", "app/infra：DB · 对象存储 · 队列 · 外部服务适配", "有", INK, ""),
]


def fig_layers() -> str:
    w, rowh, gap, top = 1040, 74, 12, 64
    body = [text(48, 40, "忆述光华 · 七层分层（以 backend/app 代码为准）", 20, 500)]
    body.append(text(48, 58, "L0–L3 有真实实现；L4 仅有设计；L5 由框架承担；L6 不在本稿", 13, 400, MUTED))
    y = top
    for code, name, desc, status, color, dash in LAYERS:
        body.append(box(48, y, w - 96, rowh, BAND if code in ("L6", "L4") else FILL, LINE, dash))
        body.append(box(48, y, 6, rowh, color, color, "", 3))
        body.append(text(72, y + 28, f"{code}  {name}", 17, 500))
        body.append(text(72, y + 52, desc, 13, 400, MUTED))
        body.append(text(w - 64, y + 30, status, 13, 500, color, "end"))
        y += rowh + gap
    body.append(arrow(28, top + 20, 28, y - gap - 10))
    body.append(text(18, top + 210, "依赖单向向下", 12, 400, MUTED, "middle").replace(
        "<text ", '<text transform="rotate(-90 18 ' + str(top + 210) + ')" '))
    return svg(w, y + 10, "\n".join(body), "七层分层总图")


# ── 图 2：层到目录 ────────────────────────────────────────────────
def fig_dirs() -> str:
    w = 1040
    rows = [
        ("L3 业务编排", "backend/app/api/rules/*.py  ·  backend/app/services/*.py", "5 + 44 个文件"),
        ("L2 协议", "backend/app/ports/*.py", "Port / Protocol / DTO"),
        ("L1 领域规则", "backend/app/domain/**", "纯函数，无 IO"),
        ("L0 基础设施", "backend/app/infra/*.py", "适配器，唯一碰 DB/网络的地方"),
    ]
    body = [text(48, 40, "层 → 代码目录：一条规则只能落在一层", 20, 500)]
    body.append(text(48, 58, "同一件事在两处实现 = 迟早分叉。这里是唯一映射表。", 13, 400, MUTED))
    y = 84
    for lay, path, note in rows:
        body.append(box(48, y, 300, 64, BAND))
        body.append(text(64, y + 28, lay, 15, 500))
        body.append(text(64, y + 50, note, 12, 400, MUTED))
        body.append(arrow(352, y + 32, 392, y + 32))
        body.append(box(396, y, w - 444, 64))
        body.append(text(412, y + 27, path, 13, 400))
        body.append(text(412, y + 48, "层外调用方禁止直接引用本层", 12, 400, MUTED))
        y += 80
    y += 4
    body.append(box(48, y, w - 96, 74, BAND, LINE, "6 4"))
    body.append(text(64, y + 28, "跨层禁令", 15, 500))
    body.append(text(64, y + 50, "L3 不得写 SQL；L1 不得 import infra；L2 不得返回 ORM 对象；L0 不得写业务判断。", 13, 400, MUTED))
    return svg(w, y + 96, "\n".join(body), "层到目录映射")


# ── 图 3：一条内容的一生 ──────────────────────────────────────────
def fig_content_life() -> str:
    w = 1080
    steps = [
        ("上传", "POST /contents/upload-file", "L3 校验 + L0 落原件"),
        ("排队", "Redis · rq", "管线入队，可重跑"),
        ("提取", "L0 适配器", "文本 / 缩略图 / 语音转写"),
        ("分类", "L1 规则 + 模型", "7 类 + 情绪"),
        ("聚合", "L3 编排", "L0 瞬间 → L1 日 → L2 主题"),
        ("可检索", "L2 协议 → L0", "向量入库，可搜到"),
    ]
    body = [text(48, 40, "一条内容的一生：从上传到能被搜到", 20, 500)]
    body.append(text(48, 58, "每一段都能单独重跑；status=done 但搜不到 = 假完成", 13, 400, MUTED))
    x, y, bw, bh = 48, 92, 152, 96
    for i, (name, where, how) in enumerate(steps):
        body.append(box(x, y, bw, bh))
        body.append(text(x + 14, y + 30, name, 15, 500))
        body.append(text(x + 14, y + 54, where, 11, 400, MUTED))
        body.append(text(x + 14, y + 76, how, 11, 400, MUTED))
        if i < len(steps) - 1:
            body.append(arrow(x + bw + 4, y + bh // 2, x + bw + 20, y + bh // 2))
        x += bw + 24
    y2 = y + bh + 28
    body.append(box(48, y2, w - 96, 58, BAND))
    body.append(text(64, y2 + 24, "三个失败点", 14, 500))
    body.append(text(64, y2 + 44, "① 提取失败但标 done　② 聚合跳过导致时间轴空　③ 向量没入库但列表能看到", 13, 400, MUTED))
    return svg(w, y2 + 78, "\n".join(body), "一条内容的一生")


# ── 图 4：一次对话 ────────────────────────────────────────────────
def fig_chat() -> str:
    w = 1080
    body = [text(48, 40, "一次对话：用户说一句话，到落库为止", 20, 500)]
    body.append(text(48, 58, "模型只出提案；写库一律回 backend；凭据不下放 agent", 13, 400, MUTED))
    y = 96
    lanes = [
        ("L5 接入", "POST /api/v1/chat/messages", "鉴权 · 频率 · 参数校验"),
        ("L3 业务", "chat.py：危机分级 · 画像投影 · 落用户消息", "调用 agent，再落回复"),
        ("核心 A", "agent 8300：LangGraph 单 Agent", "16 工具 · 5 技能 · 输出闸 → 共情守卫"),
        ("L2 端口", "Lingqu 网关 4001 / 嵌入 8020", "模型调用与向量化都经端口"),
        ("L0 适配", "memory 工具 → /api/v1/memory/agent", "canonical 账本，evidence 必填"),
    ]
    for i, (lay, what, how) in enumerate(lanes):
        body.append(box(48, y, 210, 76, BAND))
        body.append(text(64, y + 30, lay, 15, 500))
        body.append(text(64, y + 52, how, 11, 400, MUTED))
        body.append(arrow(262, y + 38, 300, y + 38))
        body.append(box(304, y, w - 352, 76))
        body.append(text(320, y + 32, what, 13, 400))
        body.append(text(320, y + 54, "trace 里有 request_id，失败必须落三态，不许静默", 11, 400, MUTED))
        y += 92
    return svg(w, y + 8, "\n".join(body), "一次对话链路")


if __name__ == "__main__":
    files = {
        "00-七层总图.svg": fig_layers(),
        "01-层到目录.svg": fig_dirs(),
        "02-一条内容的一生.svg": fig_content_life(),
        "03-一次对话.svg": fig_chat(),
    }
    for name, content in files.items():
        (OUT / name).write_text(content, encoding="utf-8")
        print(f"  {name}  {len(content)} bytes")
    print(f"输出目录：{OUT}")
