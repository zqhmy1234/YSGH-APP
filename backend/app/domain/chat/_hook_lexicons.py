"""Lexicons and compiled patterns for C-10 unfinished hooks ledger (L1 pure data)."""

from __future__ import annotations

import re

SENTENCE_RE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]*")
CLAUSE_SPLIT_RE = re.compile(r"[，,、]+")
TRAILING_PUNCT_RE = re.compile(r"[。！？!?；;，,、\s]+$")
TRAILING_PARTICLE_RE = re.compile(r"(?:吧|啊|呀|呢|哦|哈|啦|哟|嘛|吗|么)+$")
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
YESTERDAY_RE = re.compile(r"昨天|昨晚|昨早|昨日")
CLOSURE_DATE_RE = re.compile(
    rf"{ISO_DATE_RE.pattern}|{MONTH_DAY_RE.pattern}|{NEXT_MONTH_DAY_RE.pattern}|"
    rf"{NEXT_WEEKDAY_RE.pattern}|{THIS_WEEKDAY_RE.pattern}|{BARE_WEEKDAY_RE.pattern}|"
    rf"{TODAY_RE.pattern}|{YESTERDAY_RE.pattern}"
)
SCHEDULE_PREFIX_RE = re.compile(r"(?:原定(?:在|的)?|原本约(?:在)?|预约(?:在|的)?|约(?:在|的))\s*$")
SCHEDULE_SUFFIX_RE = re.compile(r"^\s*(?:约的|预约的|排的|那(?:条|次|场|件|个)|这(?:条|次|场|件|个))")
CLOSURE_EVENT_SUFFIX_RE = re.compile(r"^\s*(?:我|咱们|我们)?(?:已经|已|刚刚|刚才|刚|终于|才)")
QUESTION_CUE_RE = re.compile(r"(?:[?？]|[吗么]\s*$|是不是|是否|能否|可否|能不能|可不可以|行不行|要不要|该不该)")
HYPOTHETICAL_PREFIX_RE = re.compile(r"^(?:若|只要|一旦|除非)")
NEGATED_RESCHEDULE_RE = re.compile(r"(?:不用|不必|不要|不需要|无需|别)(?:再|把|将)?")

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
    "妈妈", "老妈", "母亲", "我妈", "爸爸", "老爸", "父亲", "我爸",
    "爷爷", "奶奶", "外公", "外婆", "姥爷", "姥姥", "婆婆", "公公", "岳父", "岳母",
    "哥哥", "姐姐", "弟弟", "妹妹", "老公", "老婆", "对象", "男朋友", "女朋友",
    "儿子", "女儿", "孩子", "宝宝", "闺蜜", "朋友", "同事", "同学", "室友", "老师",
    "医生", "大夫", "领导", "老板", "客户", "邻居", "房东", "家人",
)
TARGET_CANONICAL_ALIASES: dict[str, str] = {
    "老妈": "妈妈",
    "母亲": "妈妈",
    "我妈": "妈妈",
    "我妈妈": "妈妈",
    "老爸": "爸爸",
    "父亲": "爸爸",
    "我爸": "爸爸",
    "我爸爸": "爸爸",
}
TARGET_NAMED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"((?![陪带给找见约和跟同替帮叫问对向让把被看望想念去来我你他她这那个位的了])"
        r"[\u4e00-\u9fff](?:阿姨|叔叔|伯伯|老师|医生|大夫|先生|女士|总|哥|姐|师傅|经理|主任))"
    ),
    re.compile(
        r"(?:陪|带|给|找|见|约|和|跟|同|替|帮)([小老大阿][\u4e00-\u9fff]"
        r"(?:(?![去来在的了要会能再也还就都寄买拿取送问说看听办做打吃喝])[\u4e00-\u9fff])?)"
    ),
    re.compile(
        r"(?:^|[，,、\s])([小老大阿][\u4e00-\u9fff]"
        r"(?:(?![去来在的了要会能再也还就都寄买拿取送问说看听办做打吃喝])[\u4e00-\u9fff])?)(?=的)"
    ),
)

# 1) Assistant follow-up promise cues (explicit assistant commitments only; never user-tool suggestions).
ASSISTANT_FOLLOWUP_REPLY_RE = re.compile(
    r"(?:(?:我会|我来|我一定|我到时候|我到时|我明天|我后天|我大后天|"
    r"我下(?:个)?(?:周|星期|礼拜)[一二三四五六日天]|我这(?:个)?(?:周|星期|礼拜)[一二三四五六日天]|"
    r"我回头|我下次|我过(?:几|两|三)天)(?:再|先|准时|按时)?(?:提醒你|叫你|喊你|问(?:问)?你|帮你查|帮你看|帮你跟进|跟进)|"
    r"(?:到时候|到时|明天|明早|明晚|后天|大后天|"
    r"下(?:个)?(?:周|星期|礼拜)[一二三四五六日天]|这(?:个)?(?:周|星期|礼拜)[一二三四五六日天]|"
    r"\d{1,2}月\d{1,2}[日号]|过(?:几|两|三)天|回头|下次)"
    r"(?:我)?(?:再|会|来|一定|准时|按时)?(?:提醒你|叫你|喊你|问(?:问)?你|帮你查|帮你看|帮你跟进|跟进你?)|"
    r"我来跟进|继续帮你跟进|我帮你跟进|答应(?:你|帮你)|一定提醒你|保证提醒你)"
)
ASSISTANT_ACCEPT_REMINDER_RE = re.compile(
    r"^(?:好的|好呀|好滴|好|放心|没问题|行|可以|一定|答应你|包在我身上)"
    r"(?:[，,！!。]|$|.*(?:记着|记下|记住|答应|一定|没问题))"
)
ASSISTANT_SUGGESTION_RE = re.compile(
    r"(?:日历|闹钟|备忘录|提醒事项|日程提醒|系统提醒|待办软件|待办清单|便签|记事本|手机提醒|"
    r"设个提醒|设置(?:一个)?提醒|定个闹钟|加个日程|记在日历|写进日历|自己记一下|"
    r"建议(?:你|设置|设个|加个|定个|用|在)|你可以(?:自己|在|设|定|用|加|把|让)|"
    r"不妨(?:自己|在|设|定|用|加|让)|最好(?:自己|在|设|定|用)|"
    r"让(?:手机|日历|闹钟|家人|朋友|别人)[^，,。！？!?\n]{0,6}提醒)"
)
ASSISTANT_CONDITIONAL_RE = re.compile(
    r"(?:如果|要是|假如|若)(?:你)?(?:需要|想|希望|愿意|方便|怕忘)|"
    r"(?:需要我|要不要我|要我)[^。！？!?\n]{0,12}(?:提醒|跟进|叫|问)"
)
USER_REMINDER_REQUEST_RE = re.compile(
    r"(?:提醒(?:我|你)|叫(?:我|你)一下|别让我忘|帮我记着(?:到时候|到时|明天|后天|下(?:个)?(?:周|星期|礼拜)|这(?:个)?(?:周|星期|礼拜)|\d{1,2}月))"
)
ASSISTANT_REFUSAL_RE = re.compile(
    r"(?:无法|不能|做不到|没办法|没法|不会|暂不支持|不支持|没权限|不具备)"
    r"(?:主动|自动|定时|按时|准时|直接|帮你|替你|给你){0,2}"
    r"(?:提醒|发送提醒|推送|叫你|喊你|跟进)"
)

# 2) User commitment / to-do cues (must have explicit, non-negated first-person intent).
USER_TODO_RE = re.compile(
    r"(?:打算|准备|计划|决定|答应|约了|预约了|报名了|得去|要去|要陪|要带|要给|要买|要交|要办|要拿|要取|要寄|要还|要联系|要整理|要参加|要做|记得去|别忘了去)"
)
USER_TODO_FUTURE_ACTION_RE = re.compile(
    r"(?:陪|带|去医院|去复查|去体检|去面试|复查|体检|面试|取报告|拿报告|交房租|办手续|寄|买|见|看牙|打疫苗|续签|换证|年检|维修|搬家)"
)
USER_TODO_NEGATION_BEFORE_RE = re.compile(
    r"(?:并不|暂时不|暂不|先不|不再|没有|还没|尚未|没|不|别|不要|不用|不必|没必要|放弃|取消|算了不)\s*$"
)
USER_TODO_NEGATION_AFTER_RE = re.compile(
    r"(?:不|没|别|不要|不再|不用)(?:去|陪|带|给|买|交|办|拿|取|寄|还|联系|整理|参加|做|见|复查|体检|面试)"
)
USER_TODO_UNDECIDED_RE = re.compile(
    r"(?:要不要|去不去|做不做|买不买|寄不寄|陪不陪|带不带|办不办|"
    r"(?:还没|没|尚未)(?:决定|想好|确定|定下来)|不知道[^，,。！？!?\n]{0,6}(?:要不要|去不去|该不该)|"
    r"(?:纠结|犹豫|在想)[^，,。！？!?\n]{0,6}(?:要不要|去不去|该不该))"
)
USER_TODO_PASSIVE_NOUN_AFTER_RE = re.compile(
    r"^(?:通知|安排|表|单|项目|规定|价格|费用|时间|消息|报道|新闻|结果|报告|记录|人数|流程)"
)
USER_TODO_CLAUSE_NEGATION_RE = re.compile(
    r"(?:并不打算|不打算|没打算|并不准备|不准备|没准备|不计划|没计划|不想去|不想|没想|"
    r"决定不|打算不|准备不|不会去|不去|不要去|不用去|没必要去|暂不去|先不去|去不了|"
    r"不陪|不带|不买|不寄|不办|不交|不见|不做|不参加|不联系|放弃|取消|算了不)"
)
CO_ACTOR_FIRST_PERSON_RE = re.compile(
    r"(?:^|[，,、\s]|今天|明天|后天|大后天|下(?:个)?(?:周|星期|礼拜)[一二三四五六日天]|这(?:个)?(?:周|星期|礼拜)[一二三四五六日天])"
    r"(?:我|咱们|我们)(?:和|跟|与)"
)
UNQUOTED_REPORT_RE = re.compile(
    r"(?:听说|据说|发(?:来|了)?(?:消息|短信|微信)说|转述|告诉我|回复说|转告我|提到|表示|写道|说(?=[，,：:\s]|我|他|她|自己))"
)
SELF_POSSESSIVE_RE = re.compile(
    r"(?:^|[，,、\s])(?:我自己的|我的)"
    r"(?![父母爸妈哥姐弟妹爷奶叔姨姑舅公婆岳儿女孩子朋友同事领导老板同学老师室友闺蜜邻居房东客户对象老公老婆])"
)
PRODROP_FILLER_RE = re.compile(
    r"(?:^|[\s，,、])(?:另外|顺便|还有|而且|并且|然后|接着|于是|但是|可是|不过|然而|但|却|"
    r"其实|对了|那|嗯|好|好的|再|还|也|就|都|先|一定|记得|别忘了|千万|到时候|到时|回头|"
    r"现在|目前|还是|终于|临时|上午|下午|晚上|早上|中午|傍晚|清晨|早点|晚点|一早|一会|今天|明天|后天|大后天|最近|这几天)+"
)
CLAUSE_OPENER_ONLY_RE = re.compile(
    r"^(?:好|好的|好呀|好滴|行|嗯|嗯嗯|放心|明白|没问题|对了|另外|顺便|还有|其实|就是|那|换个话题|"
    r"20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}[日号]?|\d{1,2}月\d{1,2}[日号]|"
    r"(?:下|这|本)?(?:个)?(?:周|星期|礼拜)[一二三四五六日天]|(?:下|这|本)?(?:个)?周末|"
    r"大后天|后天|明天|明早|明晚|今天|今晚|今早|到时候|到时|回头|下次)(?:上午|下午|晚上|早上)?$"
)
TRAILING_DEPENDENT_CLAUSE_RE = re.compile(
    r"^(?:别让我忘了?|别忘了?|免得忘了?|怕忘了?|我记着呢?|我记下了?|记着呢?|放心吧?|谢谢(?:你)?|"
    r"心里(?:一直)?悬着|一直悬着|悬着呢?|不用(?:再)?提醒了?|不需要(?:再)?提醒了?|别(?:再)?提醒了?|"
    r"不用管了?|不用(?:再)?跟进了?)$"
)
MATCH_BOILERPLATE_RE = re.compile(
    r"(?:已经|完成了?|做完了?|办好了?|办完了?|办妥了?|搞定了?|结束了?|取消了?|取消掉|作废了?|放弃了?|"
    r"不用再?提醒了?|不需要提醒了?|别提醒了?|不用管了?|不用再?跟进了?|不去了?|不做了?|不办了?|不买了?|"
    r"改期到|改期为|改到|改成|推迟到|延期到|挪到|调到|把|原本|本来|原来|之前说的?|之前|那条|这条|那个|这个|那次|这次|那件|这件|事情|事)"
)
ANAPHORIC_REF_RE = re.compile(r"(?:那条|这条|那个|这个|那次|这次|那件|这件)")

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
NEGATED_CLOSER_RE = re.compile(r"(?:还没来得及|还没能|还没|尚未|未|没有|没|不|别|不要|不用|不必|不需要|无需)\s*$")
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
    r"^(?:(?:好的|好|放心|明白|嗯|行|没问题|那|对了|另外|顺便|还有|而且|然后|接着|其实|就是|请|麻烦|帮我|替我|记住|记着|别忘了|一定|记得|到时|到时候|我会|我来|我先|我再|我要|我想|我打算|我准备|我计划|打算|准备|计划|决定|提醒(?:我|你)|叫(?:我|你)一下|再问(?:问)?你|问(?:问)?你|来问你|帮你跟进|跟进|(?:还要|也要|得|要)(?=[陪带给找见买交办拿取寄还去看看听做参加联系整理]))[，,、\s]*)+"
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
