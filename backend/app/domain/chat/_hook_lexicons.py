"""Lexicons and compiled patterns for C-10 unfinished hooks ledger (L1 pure data)."""

from __future__ import annotations

import re

SENTENCE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
CLAUSE_SPLIT_RE = re.compile(r"[，,、]+")
TRAILING_PUNCT_RE = re.compile(r"[。！？!?；;，,、\s]+$")
TRAILING_PARTICLE_RE = re.compile(r"(?:吧|啊|呀|呢|哦|哈|啦|哟|嘛)+$")
CJK_OR_WORD_RE = re.compile(r"[\u4e00-\u9fff]|[a-zA-Z0-9]{2,}")

WEEKDAY_MAP: dict[str, int] = {
    "一": 0,
    "二": 1,
    "三": 2,
    "四": 3,
    "五": 4,
    "六": 5,
    "日": 6,
    "天": 6,
}

CN_NUM_MAP: dict[str, int] = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}

# Explicit and relative Chinese date patterns (ordered most-specific first).
ISO_DATE_RE = re.compile(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})[日号]?")
MONTH_DAY_RE = re.compile(r"(?<!\d)(\d{1,2})月(\d{1,2})[日号]")
NEXT_MONTH_DAY_RE = re.compile(r"下(?:个)?月(\d{1,2})[日号]")
NEXT_WEEKDAY_RE = re.compile(r"下(?:个)?(?:周|星期|礼拜)([一二三四五六日天])")
THIS_WEEKDAY_RE = re.compile(r"(?:这|本)(?:个)?(?:周|星期|礼拜)([一二三四五六日天])")
BARE_WEEKDAY_RE = re.compile(r"(?<![上下这本个])(?:周|星期|礼拜)([一二三四五六日天])")
NEXT_WEEKEND_RE = re.compile(r"下(?:个)?周末")
THIS_WEEKEND_RE = re.compile(r"(?:这|本)?周末")
DAYS_LATER_RE = re.compile(r"(?:过)?(\d{1,2}|[一二两三四五六七八九十])天(?:后|之后|再)")
DAY_AFTER_TOMORROW_RE = re.compile(r"大后天|后天")
TOMORROW_RE = re.compile(r"明天|明早|明晚|明日")
TODAY_RE = re.compile(r"今天|今晚|今早|今日")

# Time prefix stripping when distilling concise hook summary.
DATE_WRAPPER_RE = re.compile(
    r"(?:20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}[日号]?|"
    r"\d{1,2}月\d{1,2}[日号]|下(?:个)?月\d{1,2}[日号]|"
    r"(?:下|这|本)?(?:个)?(?:周|星期|礼拜)[一二三四五六日天]|"
    r"(?:下|这|本)?(?:个)?周末|"
    r"(?:过)?(?:\d{1,2}|[一二两三四五六七八九十])天(?:后|之后|再)|"
    r"大后天|后天|明天|明早|明晚|今天|今晚|今早|到时候|到时|回头|过几天|下次)[，,、\s]*"
)

# Kinship / social / named target extraction (longest compound first).
TARGET_EXACT_WORDS: tuple[str, ...] = (
    "外甥女", "外甥", "侄女", "侄子", "表哥", "表姐", "表弟", "表妹",
    "阿姨", "叔叔", "伯伯", "舅舅", "舅妈", "姑姑", "姑父",
    "妈妈", "老妈", "母亲", "爸爸", "老爸", "父亲",
    "爷爷", "奶奶", "外公", "外婆", "姥爷", "姥姥", "婆婆", "公公", "岳父", "岳母",
    "哥哥", "姐姐", "弟弟", "妹妹", "老公", "老婆", "对象", "男朋友", "女朋友",
    "儿子", "女儿", "孩子", "宝宝", "闺蜜", "朋友", "同事", "同学", "室友", "老师",
    "医生", "大夫", "领导", "老板", "客户", "邻居", "房东", "家人",
)
TARGET_NAMED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"((?![陪带给找见约和跟同替帮叫问对向让把被看望想念去来我你他她这那个位的了])"
        r"[\u4e00-\u9fff](?:阿姨|叔叔|伯伯|老师|医生|大夫|先生|女士|总|哥|姐|师傅|经理|主任))"
    ),
    re.compile(
        r"(?:陪|带|给|找|见|约|和|跟|同|替|帮)([小老大阿][\u4e00-\u9fff]"
        r"(?:(?![去来在的了要会能再也还就都寄买拿取送问说看听办做打吃喝])[\u4e00-\u9fff])?)"
    ),
)

# 1) Assistant follow-up promise cues (from assistant reply or explicit user reminder request).
ASSISTANT_FOLLOWUP_REPLY_RE = re.compile(
    r"(?:提醒你|叫你|喊你|到时候问你|到时问你|过(?:几|两|三)天(?:再)?问(?:问)?你|"
    r"明天(?:再)?问(?:问)?你|下(?:个)?(?:周|星期|礼拜)[一二三四五六日天](?:再)?(?:提醒|问|跟进)你|"
    r"回头(?:再)?(?:问你|帮你查|帮你看|跟进)|下次(?:再)?问(?:问)?你|"
    r"我来跟进|继续帮你跟进|答应(?:你|帮你)|一定提醒你)"
)
USER_REMINDER_REQUEST_RE = re.compile(
    r"(?:提醒(?:我|你)|叫(?:我|你)一下|别让我忘|帮我记着(?:到时候|到时|明天|后天|下(?:个)?(?:周|星期|礼拜)|这(?:个)?(?:周|星期|礼拜)|\d{1,2}月))"
)
ASSISTANT_REFUSAL_RE = re.compile(
    r"(?:无法提醒|不能提醒|做不到提醒|没办法提醒|没法帮你提醒|提醒不了|暂不支持提醒)"
)

# 2) User commitment / to-do cues (from user text).
USER_TODO_RE = re.compile(
    r"(?:(?:我|自己)?(?:打算|准备|计划|决定|答应|约了|预约了|报名了|得去|要去|要陪|要带|要给|要买|要交|要办|要拿|要取|要寄|要还|要联系|要整理|要参加|要做|记得去|别忘了去))"
)
USER_TODO_FUTURE_ACTION_RE = re.compile(
    r"(?:陪|带|去医院|复查|体检|面试|取报告|拿报告|交房租|办手续|寄|买|见|看牙|打疫苗|续签|换证|年检|维修|搬家)"
)

# 3) Pending / unresolved outcome cues (from user text).
PENDING_OUTCOME_RE = re.compile(
    r"(?:还没出结果|没出结果|还没出来|没出来|还没消息|没消息|还没通知|没通知|"
    r"还没回复|没回复|还在等(?:结果|通知|消息|回复|审批|体检|复查|offer|录用)|"
    r"等(?:结果|通知|消息|复查结果|体检结果|体检报告|面试结果)|"
    r"还没定下来|没定下来|还没批下来|还没下来|悬着|一直悬着|"
    r"闹(?:了)?矛盾|吵架了还没和好|冷战(?:中|着)?|还没说开|还没解决|没谈拢)"
)

# Guard against recording already-past/completed/negated/question-only statements as new open hooks.
ALREADY_CLOSED_RE = re.compile(
    r"(?:已经(?:做完|完成|搞定|办好|办完|办妥|复查完|体检完|面试完|结束|取消|解决|和好|拿到|出结果|出来了|去了|交完|买好|寄出)|"
    r"(?:复查|体检|面试|这事|这件事|那件事)(?:已经)?(?:完了|结束了|通过了|取消了|搞定了|解决了)|"
    r"结果(?:已经)?出来了|拿到(?:结果|报告|offer)了|已经和好了|取消了|不去了|不用提醒了|别提醒了|不用管了)"
)
NEGATED_CLOSER_RE = re.compile(r"(?:还没来得及|还没能|还没|尚未|未|没有|没|不|别|不要)\s*$")
COMPLETION_CUE_RE = re.compile(
    r"(?:已经(?:做完|完成|搞定|办好|办完|办妥|复查完|体检完|面试完|去复查|去过|交完|买好|寄出|拿到|结束|解决|和好)|"
    r"做完了|完成了|搞定了|办好了|办完了|办妥了|复查完了|去复查了|体检完了|面试完了|"
    r"结果出来了|出结果了|拿到结果了|拿到报告了|拿到offer了|通过了|录用了|和好了|说开了|解决了|交完了|买好了|寄出了|取回来了|拿回来了|去过了)"
)
CANCELLATION_CUE_RE = re.compile(
    r"(?:取消了|取消掉|不去了|不做了|不办了|不买了|不陪[^，,。！？!?\n]{0,6}去了|"
    r"不用提醒了|别提醒了|不需要提醒了|不用再提醒|不用管了|不用再跟进了|不用跟进了|不用查了|作废了|放弃了|算了不)"
)
RESCHEDULE_CUE_RE = re.compile(r"(?:改到|改成|改期到|改期为|推迟到|延期到|挪到|调到)")

# Summary cleanup prefixes (stripped cleanly to yield concise whole-item text).
SUMMARY_PREFIX_RE = re.compile(
    r"^(?:(?:好的|好|放心|明白|嗯|行|没问题|那|对了|另外|顺便|还有|而且|其实|就是|请|麻烦|帮我|替我|记住|记着|别忘了|一定|记得|到时|到时候|我会|我来|我先|我再|我要|我想|我打算|我准备|我计划|打算|准备|计划|决定|提醒(?:我|你)|叫(?:我|你)一下|再问(?:问)?你|问(?:问)?你|来问你|帮你跟进|跟进)[，,、\s]*)+"
)

STOP_CHARS: frozenset[str] = frozenset(
    "的了在是我你他她它这那有就都也很还吗呢吧啊么和与跟把被给对从到说个不没要会能可先再才又今昨明早晚点分秒周年月日请帮问聊想事一下什么怎么去来"
)

KIND_LABELS: dict[str, str] = {
    "user_todo": "用户待办",
    "assistant_followup": "答应跟进",
    "pending_outcome": "悬着未决",
}

KIND_OWNERS: dict[str, str] = {
    "user_todo": "user",
    "assistant_followup": "assistant",
    "pending_outcome": "shared",
}
