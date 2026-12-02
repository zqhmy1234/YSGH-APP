#!/usr/bin/env python3
"""生成 docs/现状/架构/assets 下的架构图（SVG）。

为什么要脚本：图会随代码变，手画必然过期。改层、改状态只改上方常量，重跑即可。

分层口径（2026-11-30 以 backend/app 代码为准）：
  L0 基础设施   app/infra                — 适配器：DB / 对象存储 / 队列 / 外部服务
  L1 业务逻辑   app/domain               — 规则与 IO 混在一起（14 个文件直连 db/infra）
  L2 协议       app/ports                — Port / Protocol + DTO
  L3 业务编排   app/api/rules + services — 用例编排、入口适配
  L4 编排       —— 无独立模块，散在 services/pipeline.py、api/chat.py、api/rules/echo.py
  L5 接入       FastAPI：middleware + deps — RequestID/CORS/限流/鉴权/错误码
  L6 端侧       不在本稿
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
WARN = "#B45309"
GREY = "#9AA5B1"


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def text(
    x: int,
    y: int,
    s: str,
    size: int = 14,
    weight: int = 400,
    fill: str = INK,
    anchor: str = "start",
    rot: int | None = None,
) -> str:
    t = f' transform="rotate({rot} {x} {y})"' if rot is not None else ""
    return (
        f'<text x="{x}" y="{y}" font-family="PingFang SC, Hiragino Sans GB, sans-serif" '
        f'font-size="{size}" font-weight="{weight}" fill="{fill}" text-anchor="{anchor}"{t}>{esc(s)}</text>'
    )


def box(x: int, y: int, w: int, h: int, fill: str = FILL, stroke: str = LINE, dash: str = "", rx: int = 10) -> str:
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="1"{d}/>'
    )


def arrow(x1: int, y1: int, x2: int, y2: int, dash: str = "") -> str:
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return (
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{MUTED}" stroke-width="1.2"{d} marker-end="url(#a)"/>'
    )


def svg(w: int, h: int, body: str, title: str) -> str:
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img">
<title>{esc(title)}</title>
<defs><marker id="a" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
<path d="M2 1L8 5L2 9" fill="none" stroke="{MUTED}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
</marker></defs>
<rect width="{w}" height="{h}" fill="{FILL}"/>
{body}
</svg>
'''


LAYERS = [
    ("L6", "端侧", "本人 / 子女 / 老人 / 妈妈 四端", "不在本稿", GREY, "4 3"),
    ("L5", "接入", "FastAPI：RequestID · CORS · 限流 · 鉴权依赖 · 错误码", "有", INK, ""),
    ("L4", "编排", "无独立模块：摄入在 pipeline.py，对话在 chat.py，回响在 rules/echo.py", "有（分散）", WARN, "6 4"),
    ("L3", "业务编排", "app/api/rules（5）+ app/services（44）：用例编排 · 入口适配", "有", INK, ""),
    ("L2", "协议", "app/ports：Port / Protocol + DTO，不碰 SQLAlchemy", "有", INK, ""),
    ("L1", "业务逻辑", "app/domain：判断 + 直接读写（14 个文件碰 db/infra）", "有", INK, ""),
    ("L0", "基础设施", "app/infra：DB · 对象存储 · 队列 · 外部服务适配", "有", INK, ""),
]


def fig_layers() -> str:
    w, rowh, gap, top = 1040, 76, 12, 64
    b = [text(48, 40, "忆述光华 · 七层分层（2026-11-30，以 backend/app 代码为准）", 20, 500)]
    b.append(text(48, 58, "L0–L3 归属清晰；L4 有实现但分散；L5 由 FastAPI 承担；L6 不在本稿", 13, 400, MUTED))
    y = top
    for code, name, desc, status, color, dash in LAYERS:
        b.append(box(48, y, w - 96, rowh, BAND if code == "L6" else FILL, LINE, dash))
        b.append(box(48, y, 6, rowh, color, color, "", 3))
        b.append(text(72, y + 28, f"{code}  {name}", 17, 500))
        b.append(text(72, y + 54, desc, 12 if len(desc) > 46 else 13, 400, MUTED))
        b.append(text(w - 64, y + 30, status, 13, 500, color, "end"))
        y += rowh + gap
    b.append(arrow(28, top + 20, 28, y - gap - 10))
    b.append(text(18, top + 230, "依赖单向向下", 12, 400, MUTED, "middle", -90))
    return svg(w, y + 8, "\n".join(b), "七层分层总图")


def fig_dirs() -> str:
    w = 1040
    rows = [
        ("L5 接入", "app/main.py · core/middleware.py · core/ratelimit.py · api/deps.py", "中间件 + 依赖注入"),
        ("L4 编排", "services/pipeline.py · api/chat.py · api/rules/echo.py", "无独立模块，按用例分散"),
        ("L3 业务编排", "api/rules/*.py  ·  services/*.py", "5 + 44 个文件"),
        ("L2 协议", "app/ports/*.py", "Port / Protocol / DTO"),
        ("L1 业务逻辑", "app/domain/**", "判断 + 直接读写"),
        ("L0 基础设施", "app/infra/*.py", "唯一碰 DB / 网络的地方"),
    ]
    b = [text(48, 40, "层 → 代码目录：一条规则只能落在一层", 20, 500)]
    b.append(text(48, 58, "同一件事在两处实现 = 迟早分叉。这里是唯一映射表。", 13, 400, MUTED))
    y = 84
    for lay, path, note in rows:
        b.append(box(48, y, 210, 64, BAND))
        b.append(text(64, y + 28, lay, 15, 500))
        b.append(text(64, y + 50, note, 11, 400, MUTED))
        b.append(arrow(262, y + 32, 300, y + 32))
        b.append(box(304, y, w - 352, 64))
        b.append(text(320, y + 34, path, 11 if len(path) > 62 else 12, 400))
        y += 78
    b.append(box(48, y, w - 96, 74, BAND, LINE, "6 4"))
    b.append(text(64, y + 28, "跨层禁令", 15, 500))
    b.append(
        text(
            64,
            y + 50,
            "L3 不写 SQL；L2 不返回 ORM 对象；L0 不写业务判断。（L1 现状未守：14 个文件直接碰 db/infra）",
            13,
            400,
            MUTED,
        )
    )
    return svg(w, y + 96, "\n".join(b), "层到目录映射")


def fig_content() -> str:
    w = 1080
    steps = [
        ("上传", "POST /contents/upload-file", "L5 校验 · L0 落原件"),
        ("排队", "Redis · rq", "入队，可重跑"),
        ("提取", "L0 适配器", "文本 / 缩略图 / 转写"),
        ("分类", "L1 规则 + 模型", "7 类 + 情绪"),
        ("聚合", "L4 编排", "L0 瞬间 → L1 日 → L2 主题"),
        ("可检索", "L2 协议 → L0", "向量入库，能搜到"),
    ]
    b = [text(48, 40, "一条内容的一生：从上传到能被搜到", 20, 500)]
    b.append(text(48, 58, "每段可单独重跑；status=done 但搜不到 = 假完成", 13, 400, MUTED))
    x, y, bw, bh = 48, 92, 152, 96
    for i, (name, where, how) in enumerate(steps):
        b.append(box(x, y, bw, bh))
        b.append(text(x + 14, y + 30, name, 15, 500))
        b.append(text(x + 14, y + 54, where, 11, 400, MUTED))
        b.append(text(x + 14, y + 76, how, 11, 400, MUTED))
        if i < len(steps) - 1:
            b.append(arrow(x + bw + 4, y + bh // 2, x + bw + 20, y + bh // 2))
        x += bw + 24
    y2 = y + bh + 28
    b.append(box(48, y2, w - 96, 58, BAND))
    b.append(text(64, y2 + 24, "三个失败点", 14, 500))
    b.append(text(64, y2 + 44, "① 提取失败但标 done　② 聚合跳过导致时间轴空　③ 向量没入库但列表能看到", 13, 400, MUTED))
    return svg(w, y2 + 78, "\n".join(b), "一条内容的一生")


def fig_chat() -> str:
    w = 1080
    b = [text(48, 40, "一次对话：用户说一句话，到落库为止", 20, 500)]
    b.append(text(48, 58, "模型只出提案；写库一律回 backend；凭据不下放 agent", 13, 400, MUTED))
    lanes = [
        ("L5 接入", "POST /api/v1/chat/messages", "鉴权 · 限流 · 参数校验"),
        ("L3 业务", "chat.py：危机分级 · 画像投影 · 落用户消息", "调 agent，再落回复"),
        ("核心 A", "agent 8300：LangGraph 单 Agent", "16 工具 · 5 技能 · 输出闸 → 共情守卫"),
        ("L2 协议", "Lingqu 网关 4001 / 嵌入 8020", "模型调用与向量化都经端口"),
        ("L0 适配", "memory 工具 → /api/v1/memory/agent", "canonical 账本，evidence 必填"),
    ]
    y = 96
    for lay, what, how in lanes:
        b.append(box(48, y, 200, 76, BAND))
        b.append(text(64, y + 30, lay, 15, 500))
        b.append(text(64, y + 52, how, 11, 400, MUTED))
        b.append(arrow(252, y + 38, 290, y + 38))
        b.append(box(294, y, w - 342, 76))
        b.append(text(310, y + 32, what, 13, 400))
        b.append(text(310, y + 54, "trace 带 request_id；失败必须落三态，不许静默", 11, 400, MUTED))
        y += 92
    return svg(w, y + 8, "\n".join(b), "一次对话链路")


def fig_delete() -> str:
    w = 1080
    b = [text(48, 40, "删除不是删掉：软删 → 回收站 → 恢复 或 彻底删", 20, 500)]
    b.append(text(48, 58, "对外一律按 deleted_at 过滤；向量库与列表必须同步不可见", 13, 400, MUTED))
    stages = [
        ("在用", "deleted_at IS NULL", "列表 / 搜索 / 回响 都可见"),
        ("软删", "deleted_at = now()", "立刻从所有出口消失"),
        ("回收站", "按 deleted_at 排序", "可看、可恢复"),
        ("彻底删", "清原件 + 向量", "不可恢复"),
    ]
    x, y, bw, bh = 48, 96, 220, 92
    for i, (name, how, note) in enumerate(stages):
        b.append(box(x, y, bw, bh))
        b.append(text(x + 16, y + 30, name, 16, 500))
        b.append(text(x + 16, y + 54, how, 11, 400, MUTED))
        b.append(text(x + 16, y + 76, note, 11, 400, MUTED))
        if i < len(stages) - 1:
            b.append(arrow(x + bw + 6, y + bh // 2, x + bw + 26, y + bh // 2))
        x += bw + 32
    y2 = y + bh + 34
    b.append(box(48, y2, w - 96, 76, BAND))
    b.append(text(64, y2 + 26, "两条容易漏的", 14, 500))
    b.append(text(64, y2 + 48, "① 软删后仍能被搜索命中（向量库没同步）　② 纠错仍能写进已软删内容", 13, 400, MUTED))
    return svg(w, y2 + 96, "\n".join(b), "删除生命周期")


def fig_recall() -> str:
    w = 1080
    b = [text(48, 40, "检索：多路召回 → 融合 → 重排；任何一路挂了要显式降级", 20, 500)]
    b.append(text(48, 58, "RRF k=60；改写列与原文列各自独立排序，不互相投票", 13, 400, MUTED))
    y = 96
    rows = [
        ("查询改写", "LLM 拆句 / alternates ≤6", "每列独立一票"),
        ("多路召回", "Qdrant dense + sparse · PG keyword", "任一通道空不影响其他"),
        ("融合", "RRF k=60", "不是简单加权"),
        ("重排", "rerank 在融合之后", "默认关，开启才生效"),
        ("降级", "向量不可用 → 关键词 ilike", "必须标 degraded=true"),
    ]
    for name, how, note in rows:
        b.append(box(48, y, 180, 62, BAND))
        b.append(text(64, y + 28, name, 15, 500))
        b.append(text(64, y + 48, note, 11, 400, MUTED))
        b.append(arrow(232, y + 31, 268, y + 31))
        b.append(box(272, y, w - 320, 62))
        b.append(text(288, y + 36, how, 13, 400))
        y += 76
    b.append(
        text(
            48,
            y + 24,
            "降级不是失败：接口照常 200，但响应里必须能看到 degraded，否则用户以为「就是没有」。",
            13,
            400,
            MUTED,
        )
    )
    return svg(w, y + 44, "\n".join(b), "检索降级链")


def fig_pipeline() -> str:
    w = 1080
    b = [text(48, 40, "异步管线：一条内容在队列里的四种状态", 20, 500)]
    b.append(text(48, 58, "非关键步骤可静默降级；ASR 主步骤失败必须显式写 failed", 13, 400, MUTED))
    y = 100
    states = [
        ("queued", "入队成功，未开工", "rq · Redis"),
        ("processing", "逐级推进 L0 → L1 → L2 → L3", "index_level 记进度"),
        ("done", "产物齐：文本 / 缩略图 / 向量", "能被搜到才算 done"),
        ("failed", "终态失败，带原因", "retryable 才重投"),
    ]
    x, bw, bh = 48, 228, 84
    for i, (st, note, how) in enumerate(states):
        b.append(box(x, y, bw, bh))
        b.append(text(x + 16, y + 30, st, 15, 500))
        b.append(text(x + 16, y + 52, note, 11, 400, MUTED))
        b.append(text(x + 16, y + 72, how, 11, 400, MUTED))
        if i < len(states) - 1:
            b.append(arrow(x + bw + 6, y + bh // 2, x + bw + 26, y + bh // 2))
        x += bw + 30
    y2 = y + bh + 30
    b.append(box(48, y2, w - 96, 92, BAND))
    b.append(text(64, y2 + 26, "卡住时的两条兜底", 14, 500))
    b.append(
        text(
            64,
            y2 + 50,
            "① retryable 失败由 RQ 重投；② 重投耗尽仍失败 → workers/requeue_job.py 超龄重扫",
            13,
            400,
            MUTED,
        )
    )
    b.append(text(64, y2 + 72, "实测踩过：processing 卡死无人收尸，表现为「一直转圈」而没有任何报错。", 13, 400, MUTED))
    return svg(w, y2 + 112, "\n".join(b), "异步管线状态机")


if __name__ == "__main__":
    files = {
        "00-七层总图.svg": fig_layers(),
        "01-层到目录.svg": fig_dirs(),
        "02-一条内容的一生.svg": fig_content(),
        "03-一次对话.svg": fig_chat(),
        "04-删除生命周期.svg": fig_delete(),
        "05-检索降级链.svg": fig_recall(),
        "06-异步管线.svg": fig_pipeline(),
    }
    for name, content in files.items():
        (OUT / name).write_text(content, encoding="utf-8")
        print(f"  {name}  {len(content)} bytes")
    print(f"输出目录：{OUT}")
