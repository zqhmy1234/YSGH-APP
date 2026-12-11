"""敏感词规则引擎（B5b 护栏规则层升级 · 2026-08-20）

设计（用户拍板：两档处置 + 开源词表 + 号码全拦）：
- 词表类（涉政/色情/涉枪爆/广告）→ 整条拦截（action=reject）
- 号码类（身份证/手机/银行卡，正则）→ 打码保存（action=mask，保留回忆主体）
- 归一化：去空格/全半角/大小写 → 防简单变体绕过
- 词表：Apache-2.0 开源词库（backend/data/sensitive/，含 LICENSE），按类加载
- 无词表文件时回退内置最小词表（不阻断系统启动）
- 词表热更新（#12 · 2026-12-01）：按文件指纹（mtime_ns+size）失效重载，
  改词表文件不必重启服务

返回：{"pass": bool, "action": "reject"|"mask"|"pass", "reason": str,
       "masked_text": str|None, "matched": [词], "categories": [类]}
"""
from __future__ import annotations

import logging
import re
import threading
import unicodedata
from collections.abc import Mapping
from pathlib import Path

logger = logging.getLogger("yishu.sensitive")

# 数据目录：backend/data/sensitive（sensitive_words.py 现位于 backend/app/infra/；
# 从 services/external 搬来后层级少一层，parent×3 才回到 backend/）
_DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "sensitive"

# 号码正则（中文环境 \b 失效——中文与数字间无 ASCII 边界，用前后向断言）
_RE_ID_CARD = re.compile(r"(?<![\d])[1-9]\d{16}[\dXx](?![\d])")   # 18 位身份证
_RE_PHONE = re.compile(r"(?<![\d])1[3-9]\d{9}(?![\d])")           # 11 位手机号
_RE_BANK_CARD = re.compile(r"(?<![\d])\d{16,19}(?![\d])")         # 银行卡

# 内置兜底词表（词表文件缺失时用；真实词库加载后仍补充这些高频词）
_FALLBACK_WORDS = {
    "政治类": ["习近平", "法轮功", "六四", "天安门事件"],
    "色情类": ["裸聊", "招嫖", "儿童色情", "约炮", "援交", "卖淫"],
    "涉枪涉爆": ["枪支", "炸弹", "炸药", "枪支弹药", "土制炸弹", "爆炸物"],
    "广告类": ["代开发票", "刷单", "博彩", "赌博"],
}

# 分类文件 → 类别名
_CATEGORY_FILES = {
    "政治类.txt": "政治类",
    "色情类.txt": "色情类",
    "涉枪涉爆违法信息关键词.txt": "涉枪涉爆",
    "广告.txt": "广告类",
    "网址.txt": "违规网址",
}

# 词表类 → 处置（两档：reject 整条拦截；mask 打码保留）
_CATEGORY_ACTION = {
    "政治类": "reject",
    "色情类": "reject",
    "涉枪涉爆": "reject",
    "广告类": "mask",   # 广告词打码即可（如"代开发票"替换）
    "违规网址": "mask",  # 违规域名打码（保留文本主体；用户 2026-08-20 拍板先接入）
}

# ---------------------------------------------------------------------------
# 事件级敏感类别（B5b 事件级分类器规则层：5-8 类，设计清单 分手/离世/健康/
# 金钱/家庭矛盾 先行，补齐 法律纠纷/意外创伤；词表文件在 backend/data/sensitive/）
# 与硬规则词表（reject/mask）不同：事件级敏感是"软"敏感（话题级，不影响入库，
# 只影响回响/追问等主动提及路径），因此独立成表、独立判定入口。
_EVENT_CATEGORY_FILES = {
    "事件类_分手.txt": "分手",
    "事件类_离世.txt": "离世",
    "事件类_健康.txt": "健康",
    "事件类_金钱.txt": "金钱",
    "事件类_家庭矛盾.txt": "家庭矛盾",
    "事件类_法律纠纷.txt": "法律纠纷",
    "事件类_意外创伤.txt": "意外创伤",
}

# 事件类别内置兜底词（文件缺失时用；与 _FALLBACK_WORDS 同理）
#
# D10-9-D（2026-09-25 用户拍板「按建议来」）：**软话题规则词表兜底扩容**。
# 为什么扩容：软话题的"主动提及"保护此前**完全依赖 LLM 补漏**（`detect_event_sensitive`
# 返回 [] 时无人再挡），而 LLM 可能不可用/异常 —— 扩容后常见口语表达由**规则层**
# 兜住（零成本、确定性），LLM 降级时仍有一层保护。
#
# **为什么不担心误报**：本表是**软表** —— 命中只影响"是否标记为敏感话题"
# （⇒ 不主动提及），**不拒发、不影响入库**。误报代价 = 少一次回响；漏报代价 = 用户
# 被戳心。故此处刻意**偏保守**（宁多标）。反之，硬规则表（`_FALLBACK_WORDS`）
# 是 reject/mask，必须严进。
_EVENT_FALLBACK_WORDS = {
    "分手": ["分手", "离婚", "前任", "劈腿", "出轨", "别联系了", "感情破裂", "复合"],
    "离世": ["去世", "离世", "过世", "逝世", "葬礼", "忌日", "灵堂", "殉职", "夭折", "不在了"],
    "健康": ["癌症", "肿瘤", "住院", "手术", "抑郁症", "自杀", "化疗", "放疗", "重病", "绝症", "急诊"],
    "金钱": ["欠债", "破产", "失业", "借钱", "网贷", "高利贷", "负债", "欠钱", "裁员", "还不上"],
    "家庭矛盾": ["家暴", "吵架", "冷战", "婆媳", "断绝关系", "闹翻", "冷暴力", "分居"],
    "法律纠纷": ["官司", "坐牢", "拘留", "起诉", "判刑", "律师函", "仲裁", "刑拘"],
    "意外创伤": ["车祸", "火灾", "溺水", "性侵", "绑架", "摔伤", "烫伤", "失血"],
}

# 违规词回流（B5b）：运行时热加入的词汇（检测违规 → 入规则表；进程内即刻生效，
# 持久化在 sensitive_words 表 level=3，由调用方负责写库）。
# 归入独立类别"回流词"，避免污染文件词表的类别语义。
_EVENT_REFLUX_WORDS: set[str] = set()
_REFLUX_CATEGORY = "回流词"

# 硬规则回流词（D10-5 · 2026-09-25）：**被 moderate/LLM 判定违规（reject）** 的词条。
# 与 `_EVENT_REFLUX_WORDS`（软事件级：只影响"是否敏感话题"标记，不拒发）**刻意分开**：
#   · 硬词 ⇒ `check_sensitive` 直接 `reject`，兑现 guard.py 声明的"自动入规则表、
#     下一轮不必再调 LLM"（此前声明与实现不符：回流词只进软表，硬规则从不读）；
#   · 软词 ⇒ 只有事件级标记（把"分手/离世"这类话题升级为拒发是**错误的**，
#     审计 D10-5 明确警告过这个坑）。
_HARD_REFLUX_WORDS: set[str] = set()


# 网址黑名单：1.5 万域名，禁止子串匹配（太慢）→ 提取域名后集合 O(1) 查询
_RE_URL_DOMAIN = re.compile(
    r"(?i)(?:https?://|www\.)?([a-z0-9][a-z0-9-]*\.(?:com|cn|net|org|cc|top|xyz|vip|club|site|online|wang|work|info|biz|me|tv|io|app|dev|pro)(?:\.[a-z]{2})?)"
)


def _normalize(text: str) -> str:
    """归一化：全角→半角、去空白、小写（防简单变体绕过）"""
    t = unicodedata.normalize("NFKC", text)
    t = re.sub(r"[\s\u3000]", "", t)
    return t.lower()


def _load_word_file(path: Path) -> set[str]:
    """加载逗号/换行分隔的词表文件（去空、去尾逗号）"""
    words: set[str] = set()
    raw = path.read_text(encoding="utf-8", errors="replace")
    for line in raw.splitlines():
        tokens = [t.strip() for t in line.split(",") if len(t.strip()) >= 2]
        words.update(tokens)
    return words


# ---------------------------------------------------------------------------
# 词表缓存（#12 · 2026-12-01）
#
# 原实现用 `@lru_cache(maxsize=1)` 缓存词表：**进程活多久缓存就活多久**，
# 运维改完 `backend/data/sensitive/*.txt` 必须重启整个服务才生效（改文件静默
# 不生效——最难查的一类配置问题）。
#
# 现改为**按文件指纹（mtime_ns + size）失效**：每次取词表先 stat 一遍（几个
# 小文件，开销 µs 级），指纹变了就重载。无词表文件时仍回退内置最小词表
# （不阻断启动），这是模块原有承诺。
#
# 线程安全：`_CACHE_LOCK` 只保护「读/写缓存句柄」，**构建过程在锁外**——
# 词表构建要读磁盘，持锁做 IO 会让并发请求排队。两个线程同时重建是安全的
# （各自构建出内容相同的 dict，后写者覆盖，值一致）。
#
# 已知语义边界（刻意保留，不做额外机制）：`add_violation_word` 热加入的词
# 直接写进缓存里的 set，**词表文件一旦变更就会随重载丢失**——与进程重启
# 等价，调用方本来就要负责持久化（见该函数 docstring）。
_CACHE_LOCK = threading.Lock()


def _files_stamp(files: Mapping[str, str]) -> tuple[tuple[str, int | None, int | None], ...]:
    """词表文件指纹：((文件名, mtime_ns, size), ...)；文件缺失记 (name, None, None)

    缺失也要进指纹：文件「从无到有」同样要求重载（否则新建词表文件不生效）。
    用 st_mtime_ns（纳秒）而非 st_mtime：秒级精度下同一秒内的两次写入会被
    判成"没变"，测试与快速连续编辑都会踩到。
    """
    stamp: list[tuple[str, int | None, int | None]] = []
    for fname in files:
        try:
            st = (_DATA_DIR / fname).stat()
        except OSError:
            stamp.append((fname, None, None))
        else:
            stamp.append((fname, st.st_mtime_ns, st.st_size))
    return tuple(stamp)


# 缓存句柄：(指纹, 词表)。指纹不一致即视为失效重载。
_words_cache: tuple[tuple, dict[str, set[str]]] | None = None
_event_words_cache: tuple[tuple, dict[str, set[str]]] | None = None


def _load_words() -> dict[str, set[str]]:
    """加载全部词表文件（按文件指纹缓存；文件缺失回退内置）"""
    global _words_cache  # noqa: PLW0603 - cached process-wide state
    stamp = _files_stamp(_CATEGORY_FILES)
    cached = _words_cache
    if cached is not None and cached[0] == stamp:
        return cached[1]
    result: dict[str, set[str]] = {}
    for fname, cat in _CATEGORY_FILES.items():
        p = _DATA_DIR / fname
        if p.exists():
            result[cat] = _load_word_file(p)
        else:
            result[cat] = set()
        # 合并内置补充词（开源词库缺的高频词，2026-08-20 实测）
        result[cat] |= set(_FALLBACK_WORDS.get(cat, []))
    with _CACHE_LOCK:
        _words_cache = (stamp, result)
        return _words_cache[1]


def _load_event_words() -> dict[str, set[str]]:
    """加载事件级敏感类别词表（按文件指纹缓存；文件缺失回退内置词）"""
    global _event_words_cache  # noqa: PLW0603 - cached process-wide state
    stamp = _files_stamp(_EVENT_CATEGORY_FILES)
    cached = _event_words_cache
    if cached is not None and cached[0] == stamp:
        return cached[1]
    result: dict[str, set[str]] = {}
    for fname, cat in _EVENT_CATEGORY_FILES.items():
        p = _DATA_DIR / fname
        words = _load_word_file(p) if p.exists() else set()
        words |= set(_EVENT_FALLBACK_WORDS.get(cat, []))
        result[cat] = words
    with _CACHE_LOCK:
        _event_words_cache = (stamp, result)
        return _event_words_cache[1]


def add_violation_word(word: str, category: str | None = None, *, hard: bool = False) -> None:
    """违规词热加入（B5b 回流）：进程内立即进入规则判定。

    - `hard=False`（默认）：只进**事件级软表**（`_EVENT_REFLUX_WORDS` / 对应事件
      类别），只影响"是否敏感话题"标记，**不**拒发（软话题本就不阻断入库）。
    - `hard=True`：同时进**硬规则回流表**（`_HARD_REFLUX_WORDS`）⇒
      `check_sensitive` 下一轮即 `reject`（被 LLM 判违规的词不必再调一次 LLM）。

    category 给定时同时并入对应事件类别（如 LLM 判"分手"类敏感），
    否则归入"回流词"独立类别。持久化由调用方写 sensitive_words(level=3)。
    """
    w = (word or "").strip()
    if not w:
        return
    if hard:
        _HARD_REFLUX_WORDS.add(w)
    if category and category in _load_event_words():
        _load_event_words()[category].add(w)
    else:
        _EVENT_REFLUX_WORDS.add(w)


def check_event_sensitive(text: str) -> dict:
    """事件级敏感分类（规则层，B5b）：返回 {"categories", "matched", "pass"}

    只做"话题级"软敏感判定（分手/离世/健康/金钱/家庭矛盾/法律纠纷/意外创伤），
    与 check_sensitive（硬规则 reject/mask）互不干扰：
    - 硬规则命中 → 内容在入库前已被 moderate 拦截/打码，不会走到这里
    - 事件级命中 → 内容正常入库，仅打 sensitive_tags 供主动提及路径规避
    """
    if not text or not text.strip():
        return {"categories": [], "matched": [], "pass": True}
    normalized = _normalize(text)
    words = _load_event_words()
    categories: list[str] = []
    matched: list[str] = []
    for cat, wset in words.items():
        for w in wset:
            if w and w in normalized:
                categories.append(cat)
                matched.append(w)
                break  # 每类记一个即可
    # 运行时回流词（独立类别）
    for w in sorted(_EVENT_REFLUX_WORDS):
        if w and w in normalized and "回流词" not in categories:
            categories.append(_REFLUX_CATEGORY)
            matched.append(w)
            break
    return {"categories": categories, "matched": matched, "pass": not categories}


def filter_sensitive_rule(text: str) -> bool:
    """搜索/摘要规则级敏感过滤（B5b-1 🟢 规则级，不过模型）：True = 命中硬规则
    敏感词（reject 类），调用方应排除该结果/摘要。

    供 Agent A 在 rag.py 搜索结果/摘要路径显式调用；仅规则词表，零模型开销。
    """
    return check_sensitive(text).get("action") == "reject"


def _load_url_domains() -> set[str] | None:
    """网址黑名单域名集合（独立加载；文件缺失返回 None = 不启用网址检测）"""
    p = _DATA_DIR / "网址.txt"
    if not p.exists():
        return None
    return _load_word_file(p)


def _mask_number(text: str, pattern: re.Pattern, keep_head: int, keep_tail: int) -> tuple[str, int]:
    """号码打码：保留头尾，中间 *（如 138****5678）；返回 (新文本, 打码数量)"""
    def _rep(m: re.Match) -> str:
        v = m.group(0)
        if len(v) <= keep_head + keep_tail:
            return v
        return v[:keep_head] + "*" * (len(v) - keep_head - keep_tail) + v[-keep_tail:]

    new_text, n = pattern.subn(_rep, text)
    return new_text, n


def _check_urls(text: str) -> tuple[str, list[str]]:
    """提取文本中的域名 → 查黑名单集合 → 命中域名打码

    返回 (打码后文本, 命中域名列表)。黑名单未配置返回原文本。
    """
    domains = _load_url_domains()
    if not domains:
        return text, []
    hits: list[str] = []
    masked = text

    def _rep(m: re.Match) -> str:
        domain = m.group(1).lower()
        if domain in domains:
            hits.append(domain)
            return m.group(0).replace(domain, "*" * len(domain))
        return m.group(0)

    masked = _RE_URL_DOMAIN.sub(_rep, masked)
    return masked, hits


def _mask_normalized_in_original(text: str, normalized: str, words: list[str]) -> tuple[str, list[str]]:
    """归一化命中的词 → 映射回原文打码（审查修复 P1-13）

    原实现：matched 来自 normalized，却用原文 replace —— 全角/空格变体（如
    "代 开发 票"）normalized 命中但原文 replace 落空，广告词未被实际打码。
    方案：逐字符建立 normalized→原文 的映射（原文中空白/全角字符在归一化后
    被折叠，映射时对齐到对应的原文字符），命中词按 normalized 区间回填
    原文对应区间的所有字符为 *。
    """
    # 建立 normalized 每个字符 → 原文索引 的映射
    norm_to_orig: list[int] = []
    i = 0
    for ch in normalized:
        # 从当前原文位置起，找到第一个归一化后非空且与 ch 匹配的字符
        while i < len(text):
            nc = _normalize(text[i])
            if nc and nc == ch:
                break
            i += 1
        if i < len(text):
            norm_to_orig.append(i)
            i += 1
        else:
            norm_to_orig.append(len(text) - 1)

    masked = list(text)
    actually_masked: list[str] = []
    for w in words:
        start = 0
        while True:
            idx = normalized.find(w, start)
            if idx < 0:
                break
            orig_start = norm_to_orig[idx] if idx < len(norm_to_orig) else idx
            orig_end = (
                norm_to_orig[idx + len(w) - 1] + 1
                if idx + len(w) - 1 < len(norm_to_orig)
                else orig_start + len(w)
            )
            for k in range(orig_start, min(orig_end, len(masked))):
                masked[k] = "*"
            actually_masked.append(w)
            start = idx + len(w)
    return "".join(masked), actually_masked


def check_sensitive(text: str) -> dict:
    """敏感检测主入口 → {"pass", "action", "reason", "masked_text", "matched", "categories"}"""
    if not text or not text.strip():
        return {"pass": True, "action": "pass", "reason": "", "masked_text": text,
                "matched": [], "categories": []}

    normalized = _normalize(text)
    words = _load_words()

    # 0. 网址黑名单检测（独立路径：提取域名 → 集合 O(1)；1.5 万条不做子串匹配）
    #    审查 CRITICAL 修复：不再提前 return——与词表检测同时执行，reject 恒优先于 mask，
    #    防止"敏感词+黑名单网址"同现时 reject 语义被 URL 分支旁路。
    url_masked, url_hits = _check_urls(text)

    # 0.5 硬规则回流词（D10-5）：被 moderate/LLM 判过违规的词，下一轮直接 reject
    #     （reject 恒优先于 mask，故置于词表 mask 分支之前；命中即拒，理由明示来源）
    hard_hits = sorted(w for w in _HARD_REFLUX_WORDS if w and w in normalized)
    if hard_hits:
        return {"pass": False, "action": "reject",
                "reason": f"命中回流违规词: {hard_hits[0]}",
                "masked_text": None, "matched": hard_hits,
                "categories": [_REFLUX_CATEGORY]}

    # 1. 词表类检测
    matched: list[str] = []
    categories: list[str] = []
    for cat, wset in words.items():
        for w in wset:
            if w and w in normalized:
                matched.append(w)
                categories.append(cat)
                break  # 每类记一个即可
    if matched:
        # 按最严重类别处置（政治/色情/涉枪爆 = reject；广告 = mask）
        actions = {_CATEGORY_ACTION[c] for c in categories}
        if "reject" in actions:
            if url_hits:
                categories = categories + ["违规网址"]
            return {"pass": False, "action": "reject",
                    "reason": f"命中敏感词: {matched[0]}",
                    "masked_text": None, "matched": matched, "categories": categories}
        # 仅广告类 → 打码（整条保留，词替换；审查 P1-13：在原文上映射打码，
        # 修复全角/空格变体命中但原文 replace 落空的问题）
        masked, _ = _mask_normalized_in_original(text, normalized, matched)
        if url_hits:
            masked = url_masked
            categories = categories + ["违规网址"]
        return {"pass": True, "action": "mask",
                "reason": f"广告词已打码: {matched[0]}",
                "masked_text": masked, "matched": matched, "categories": categories}

    # 2. 网址黑名单（无词表命中时单独处置：打码保留文本主体）
    if url_hits:
        return {"pass": True, "action": "mask",
                "reason": f"{len(url_hits)} 个违规网址已打码",
                "masked_text": url_masked, "matched": url_hits, "categories": ["违规网址"]}

    # 2. 号码类检测（打码保留，身份证/手机/银行卡）
    masked = text
    n = 0
    masked, n1 = _mask_number(masked, _RE_ID_CARD, keep_head=3, keep_tail=4)
    n += n1
    masked, n2 = _mask_number(masked, _RE_PHONE, keep_head=3, keep_tail=4)
    n += n2
    masked, n3 = _mask_number(masked, _RE_BANK_CARD, keep_head=4, keep_tail=4)
    n += n3
    if n:
        return {"pass": True, "action": "mask",
                "reason": f"{n} 处号码已打码",
                "masked_text": masked, "matched": [], "categories": ["隐私号码"]}

    return {"pass": True, "action": "pass", "reason": "", "masked_text": text,
            "matched": [], "categories": []}
