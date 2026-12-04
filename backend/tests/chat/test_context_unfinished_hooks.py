"""C-10 未完成钩子账后端验收与回归测试。

覆盖全部核心验收红线：
  1. 三类事项（用户待办 / 助手答应跟进 / 悬着未决）凭证据入账、归属正确；重复输入不新增；
     有明确完成或取消证据时关闭，后续轮次撤出注入（否定未完成不得误关）；
  2. 固定测试时间与时区，用「下周三提醒你陪阿姨复查」入账；隔天重开后保留原定日期、阿姨与复查事项；
  3. 注入预算每轮完整块 <= 300 字，按完整条目投影，多条超预算时绝不截断单条；
  4. 同步（POST /messages）与流式（POST /messages/stream）一致；两用户交错隔离与越权 404；
  5. 旧账号无记录诚实返回空并正常聊天；账号注销 purge 清理 chat_unfinished_hooks；
     护栏拦截 / Agent 失败 / hidden / care_observation 不污染用户可见钩子账。
"""

from __future__ import annotations

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.domain.chat.unfinished_hooks import (
    MAX_UNFINISHED_HOOKS_CHARS,
    UNFINISHED_HOOKS_HEADER,
    HookTurnInput,
    UnfinishedHookItem,
    extract_turn_hook_plan,
    format_hook_prompt_line,
    project_unfinished_hooks,
    render_unfinished_hooks_block,
    resolve_chinese_due_date,
)
from app.services.external.agent import AgentChatResult, AgentServiceError


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    for frame in raw.split("\n\n"):
        lines = [ln for ln in frame.splitlines() if ln.strip()]
        if not lines or lines[0].startswith(":"):
            continue
        ev, data = "", ""
        for ln in lines:
            if ln.startswith("event: "):
                ev = ln[len("event: ") :]
            elif ln.startswith("data: "):
                data = ln[len("data: ") :]
        out.append((ev, json.loads(data) if data else {}))
    return out


# ── 1. L1 Domain 纯规则单测（零 DB 依赖）──────────────────────────────────────


def test_domain_three_hook_kinds_evidence_ownership_and_non_hook_rejection():
    ref = date(2026, 12, 4)  # Friday

    # 1) 用户说要做的事 -> user_todo / owner=user
    p_todo = extract_turn_hook_plan(
        [],
        HookTurnInput(
            user_text="明天我要给老爸寄降压药。",
            reply_text="好的，注意核对地址。",
            reference_date=ref,
        ),
    )
    assert len(p_todo.candidates) == 1
    c_todo = p_todo.candidates[0]
    assert c_todo.kind == "user_todo"
    assert c_todo.owner == "user"
    assert c_todo.target == "老爸"
    assert c_todo.due_date == date(2026, 12, 5)
    assert "降压药" in c_todo.summary

    # 2) 助手已答应跟进的事 -> assistant_followup / owner=assistant
    p_follow = extract_turn_hook_plan(
        [],
        HookTurnInput(
            user_text="怕下周太忙忘了复查。",
            reply_text="好，下周三提醒你陪阿姨复查。",
            reference_date=ref,
        ),
    )
    assert len(p_follow.candidates) == 1
    c_follow = p_follow.candidates[0]
    assert c_follow.kind == "assistant_followup"
    assert c_follow.owner == "assistant"
    assert c_follow.target == "阿姨"
    assert c_follow.due_date == date(2026, 12, 9)
    assert "阿姨" in c_follow.summary and "复查" in c_follow.summary

    # 3) 尚未有结果、悬着的事 -> pending_outcome / owner=shared
    p_pending = extract_turn_hook_plan(
        [],
        HookTurnInput(
            user_text="上周的面试还在等结果，心里一直悬着。",
            reply_text="等消息确实挺熬人的。",
            reference_date=ref,
        ),
    )
    assert len(p_pending.candidates) == 1
    c_pending = p_pending.candidates[0]
    assert c_pending.kind == "pending_outcome"
    assert c_pending.owner == "shared"
    assert "面试" in c_pending.summary

    # 非钩子内容（寒暄 / C-12 纯收悉 / 已完成陈述 / 助手明确拒绝）不得误入账
    for u_txt, r_txt in (
        ("你好呀", "你好，今天过得怎么样？"),
        ("请帮我查一下火车票还有没有？", "火车票这件事我记下了。"),
        ("昨天已经去医院复查完了。", "复查完就踏实多了。"),
        ("下周三提醒我陪阿姨复查。", "抱歉，目前暂不支持提醒功能。"),
    ):
        plan = extract_turn_hook_plan(
            [],
            HookTurnInput(user_text=u_txt, reply_text=r_txt, reference_date=ref),
        )
        assert plan.candidates == (), f"不应入账: ({u_txt}, {r_txt}) -> {plan.candidates}"


def test_domain_fixed_time_timezone_next_wednesday_aunt_checkup():
    sh_tz = ZoneInfo("Asia/Shanghai")
    # 2026-12-04 10:00 Asia/Shanghai (Friday) -> 下周三 = 2026-12-09
    assert resolve_chinese_due_date("下周三提醒你陪阿姨复查", date(2026, 12, 4)) == date(2026, 12, 9)
    # UTC 2026-12-04 18:00 == Asia/Shanghai 2026-12-05 (Saturday) -> 下周三仍为 2026-12-09
    utc_late = datetime(2026, 12, 4, 18, 0, tzinfo=UTC)
    assert utc_late.astimezone(sh_tz).date() == date(2026, 12, 5)
    assert resolve_chinese_due_date("下周三提醒你陪阿姨复查", utc_late.astimezone(sh_tz).date()) == date(2026, 12, 9)
    # 跨周到周一 2026-12-07 时，「下周三」对应 2026-12-16（证明必须落定绝对日期，不能存相对词）
    assert resolve_chinese_due_date("下周三提醒你陪阿姨复查", date(2026, 12, 7)) == date(2026, 12, 16)

    # 同一轮用户与助手同时提到「下周三陪阿姨复查」必须去重合并为 1 条
    plan_both = extract_turn_hook_plan(
        [],
        HookTurnInput(
            user_text="下周三我要陪阿姨复查，别让我忘了。",
            reply_text="好的，下周三提醒你陪阿姨复查。",
            reference_date=date(2026, 12, 4),
        ),
    )
    assert len(plan_both.candidates) == 1
    c = plan_both.candidates[0]
    assert c.kind == "assistant_followup"
    assert c.evidence_source == "both"
    assert c.due_date == date(2026, 12, 9)
    assert c.target == "阿姨"
    assert "复查" in c.summary


def test_domain_closure_negation_guard_reschedule_and_isolation():
    ref = date(2026, 12, 5)
    h_aunt = UnfinishedHookItem(
        id="h1",
        user_id="u1",
        kind="assistant_followup",
        owner="assistant",
        status="open",
        summary="陪阿姨复查",
        target="阿姨",
        due_date=date(2026, 12, 9),
        dedupe_key="阿姨|复查阿姨陪|2026-12-09",
        evidence_source="both",
        evidence_text="下周三提醒你陪阿姨复查",
    )
    h_interview = UnfinishedHookItem(
        id="h2",
        user_id="u1",
        kind="pending_outcome",
        owner="shared",
        status="open",
        summary="面试还在等结果",
        target=None,
        due_date=None,
        dedupe_key="|在果结等试面|none",
        evidence_source="user",
        evidence_text="面试还在等结果",
    )

    # 1) 否定未完成/切换话题不得关闭任何钩子
    for text in ("陪阿姨复查还没做完呢。", "面试结果还没出来。", "换个话题，今天中午吃了面条。"):
        p = extract_turn_hook_plan(
            [h_aunt, h_interview],
            HookTurnInput(user_text=text, reply_text="好的，我知道了。", reference_date=ref),
        )
        assert p.closures == (), f"不应关闭钩子: {text} -> {p.closures}"

    # 2) 完成陪阿姨复查：只关闭 h1，保留 h2
    p_done = extract_turn_hook_plan(
        [h_aunt, h_interview],
        HookTurnInput(
            user_text="陪阿姨复查已经做完了，医生说恢复得不错。",
            reply_text="太好了，辛苦你了。",
            reference_date=ref,
        ),
    )
    assert len(p_done.closures) == 1
    assert p_done.closures[0].hook_id == "h1"
    assert p_done.closures[0].status == "completed"
    assert p_done.candidates == ()

    # 3) 取消陪阿姨复查：只关闭 h1 为 cancelled，保留 h2
    p_cancel = extract_turn_hook_plan(
        [h_aunt, h_interview],
        HookTurnInput(
            user_text="陪阿姨复查取消了，不用提醒了。",
            reply_text="好的，那这件事我就不提醒你了。",
            reference_date=ref,
        ),
    )
    assert len(p_cancel.closures) == 1
    assert p_cancel.closures[0].hook_id == "h1"
    assert p_cancel.closures[0].status == "cancelled"

    # 4) 改期：生成 reschedule 而非重复新增或误关
    p_resched = extract_turn_hook_plan(
        [h_aunt, h_interview],
        HookTurnInput(
            user_text="陪阿姨复查改到下周五了。",
            reply_text="好的，我把时间更新到下周五。",
            reference_date=date(2026, 12, 4),
        ),
    )
    assert p_resched.closures == ()
    assert len(p_resched.reschedules) == 1
    assert p_resched.reschedules[0].hook_id == "h1"
    assert p_resched.reschedules[0].due_date == date(2026, 12, 11)


def test_domain_300_char_whole_item_budget_projection():
    base_ts = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    many_hooks = [
        UnfinishedHookItem(
            id=f"h-{i}",
            user_id="u1",
            kind="assistant_followup" if i % 3 == 0 else ("user_todo" if i % 3 == 1 else "pending_outcome"),
            owner="assistant" if i % 3 == 0 else ("user" if i % 3 == 1 else "shared"),
            status="open",
            summary=f"第{i}项跨天待跟进事项：确认医院复查预约与检查资料准备齐全",
            target="阿姨",
            due_date=date(2026, 12, 5) + timedelta(days=i),
            dedupe_key=f"k-{i}",
            evidence_source="user",
            evidence_text=f"证据 {i}",
            updated_at=base_ts + timedelta(minutes=i),
        )
        for i in range(1, 11)
    ]

    projected = project_unfinished_hooks(many_hooks)
    assert 1 <= len(projected) < len(many_hooks), "超预算时应按完整条目裁掉尾部"
    block = render_unfinished_hooks_block(many_hooks)
    assert block.startswith(UNFINISHED_HOOKS_HEADER)
    assert len(block) <= MAX_UNFINISHED_HOOKS_CHARS, f"注入块超 300 字上限: {len(block)}"
    rendered_lines = block.split("\n\n", 1)[1].splitlines()
    assert len(rendered_lines) == len(projected)
    for item, line in zip(projected, rendered_lines, strict=True):
        assert line == format_hook_prompt_line(item), "必须按完整条目投影，不得在条目中间截断"
        assert not line.endswith("…")

    # 全部关闭后渲染为空字符串（撤出上下文）
    assert render_unfinished_hooks_block([]) == ""
    closed_only = [many_hooks[0].model_copy(update={"status": "completed"})]
    assert render_unfinished_hooks_block(closed_only) == ""


def test_domain_closure_and_reschedule_require_target_matter_and_orig_date():
    ref = date(2026, 12, 4)  # Friday
    h_mom_checkup = UnfinishedHookItem(
        id="h-mom-checkup",
        user_id="u1",
        kind="user_todo",
        owner="user",
        status="open",
        summary="陪妈妈复查",
        target="妈妈",
        due_date=date(2026, 12, 9),
        dedupe_key="妈妈|复查陪|2026-12-09",
        evidence_source="user",
        evidence_text="下周三陪妈妈复查",
    )
    h_zhang_checkup = UnfinishedHookItem(
        id="h-zhang-checkup",
        user_id="u1",
        kind="user_todo",
        owner="user",
        status="open",
        summary="陪张阿姨复查",
        target="张阿姨",
        due_date=date(2026, 12, 9),
        dedupe_key="张阿姨|复查陪|2026-12-09",
        evidence_source="user",
        evidence_text="下周三陪张阿姨复查",
    )
    h_mom_meds = UnfinishedHookItem(
        id="h-mom-meds",
        user_id="u1",
        kind="user_todo",
        owner="user",
        status="open",
        summary="给妈妈买药",
        target="妈妈",
        due_date=date(2026, 12, 9),
        dedupe_key="妈妈|买药|2026-12-09",
        evidence_source="user",
        evidence_text="下周三给妈妈买药",
    )

    # 1) 「妈妈的复查已经完成了」只关闭妈妈的复查，不误关张阿姨的复查或妈妈的买药
    p_mom = extract_turn_hook_plan(
        [h_mom_checkup, h_zhang_checkup, h_mom_meds],
        HookTurnInput(user_text="妈妈的复查已经完成了。", reply_text="太好了。", reference_date=ref),
    )
    assert [c.hook_id for c in p_mom.closures] == ["h-mom-checkup"]

    # 2) 未指明对象且存在多个同类复查时，无法确定 -> 保留原记录不关闭任何一条
    p_ambig = extract_turn_hook_plan(
        [h_mom_checkup, h_zhang_checkup],
        HookTurnInput(user_text="复查已经完成了。", reply_text="好的。", reference_date=ref),
    )
    assert p_ambig.closures == ()

    # 3) 同句分别关闭和改期不同对象
    p_split = extract_turn_hook_plan(
        [h_mom_checkup, h_zhang_checkup],
        HookTurnInput(
            user_text="妈妈的复查已经完成了，张阿姨的复查改到下周五。",
            reply_text="好的。",
            reference_date=ref,
        ),
    )
    assert [c.hook_id for c in p_split.closures] == ["h-mom-checkup"]
    assert [(r.hook_id, r.due_date) for r in p_split.reschedules] == [("h-zhang-checkup", date(2026, 12, 11))]

    # 4) 同对象不同日期的两条复查：只改周三那条必须仅命中 2026-12-09
    h_aunt_wed = UnfinishedHookItem(
        id="h-aunt-wed",
        user_id="u1",
        kind="assistant_followup",
        owner="assistant",
        status="open",
        summary="陪阿姨复查",
        target="阿姨",
        due_date=date(2026, 12, 9),  # Wednesday
        dedupe_key="阿姨|复查陪|2026-12-09",
        evidence_source="both",
        evidence_text="下周三陪阿姨复查",
    )
    h_aunt_fri = UnfinishedHookItem(
        id="h-aunt-fri",
        user_id="u1",
        kind="assistant_followup",
        owner="assistant",
        status="open",
        summary="陪阿姨复查",
        target="阿姨",
        due_date=date(2026, 12, 11),  # Friday
        dedupe_key="阿姨|复查陪|2026-12-11",
        evidence_source="both",
        evidence_text="下周五陪阿姨复查",
    )

    p_wed_resched = extract_turn_hook_plan(
        [h_aunt_wed, h_aunt_fri],
        HookTurnInput(user_text="把周三陪阿姨复查改到下周六。", reply_text="好的。", reference_date=ref),
    )
    assert [(r.hook_id, r.due_date) for r in p_wed_resched.reschedules] == [("h-aunt-wed", date(2026, 12, 12))]

    p_wed_anaphora = extract_turn_hook_plan(
        [h_aunt_wed, h_aunt_fri],
        HookTurnInput(user_text="周三那条改到下周六。", reply_text="好的。", reference_date=ref),
    )
    assert [(r.hook_id, r.due_date) for r in p_wed_anaphora.reschedules] == [("h-aunt-wed", date(2026, 12, 12))]

    # 未给原日期时无法区分两条同对象复查 -> 保留原记录
    p_ambig_resched = extract_turn_hook_plan(
        [h_aunt_wed, h_aunt_fri],
        HookTurnInput(user_text="陪阿姨复查改到下周六。", reply_text="好的。", reference_date=ref),
    )
    assert p_ambig_resched.reschedules == ()

    p_ambig_close = extract_turn_hook_plan(
        [h_aunt_wed, h_aunt_fri],
        HookTurnInput(user_text="陪阿姨复查已经完成了。", reply_text="好的。", reference_date=ref),
    )
    assert p_ambig_close.closures == ()

    p_wed_close = extract_turn_hook_plan(
        [h_aunt_wed, h_aunt_fri],
        HookTurnInput(user_text="周三陪阿姨复查已经完成了。", reply_text="好的。", reference_date=ref),
    )
    assert [c.hook_id for c in p_wed_close.closures] == ["h-aunt-wed"]


def test_domain_subject_negation_and_assistant_commitment_verification():
    ref = date(2026, 12, 4)

    # 1) 否定意图与第三人称主体不得登记为用户待办
    for user_text in (
        "我不打算明天去体检。",
        "我明天不打算去体检。",
        "我决定明天不去体检了。",
        "我没准备下周去复查。",
        "我同事准备明天去体检。",
        "我的同事准备明天去体检。",
        "张阿姨明天要去复查。",
        "小王打算明天去面试。",
        "同事说「我明天要去体检」。",
        "明天医院体检通知发下来了。",
    ):
        plan = extract_turn_hook_plan(
            [],
            HookTurnInput(user_text=user_text, reply_text="好的，我知道了。", reference_date=ref),
        )
        assert plan.candidates == (), f"不应入账: {user_text} -> {plan.candidates}"

    # 2) 助手仅建议用户设置日历/闹钟或条件式提议，不得登记为助手承诺
    for user_text, reply_text in (
        ("下周三提醒我陪阿姨复查。", "建议你在手机日历里设个提醒，下周三提醒你陪阿姨复查。"),
        ("怕下周太忙忘了复查。", "你可以在日历里加个日程，到时候提醒你陪阿姨复查。"),
        ("下周三提醒我陪阿姨复查。", "建议你在日历里设个提醒。"),
        ("下周三提醒我陪阿姨复查。", "抱歉，我没法自动提醒你，你可以定个闹钟。"),
        ("下周三提醒我陪阿姨复查。", "如果你需要的话，下周三我可以提醒你。"),
    ):
        plan = extract_turn_hook_plan(
            [],
            HookTurnInput(user_text=user_text, reply_text=reply_text, reference_date=ref),
        )
        assert plan.candidates == (), f"非助手承诺不应入账: ({user_text}, {reply_text}) -> {plan.candidates}"

    # 3) 转折后本人明确意图与共同参与仍应准确入账
    p_contrast = extract_turn_hook_plan(
        [],
        HookTurnInput(
            user_text="我本来不打算明天去体检，但现在决定明天去体检。",
            reply_text="好的，记得空腹。",
            reference_date=ref,
        ),
    )
    assert len(p_contrast.candidates) == 1
    assert p_contrast.candidates[0].kind == "user_todo"
    assert p_contrast.candidates[0].due_date == date(2026, 12, 5)

    p_coactor = extract_turn_hook_plan(
        [],
        HookTurnInput(
            user_text="我和同事打算明天一起去体检。",
            reply_text="好的。",
            reference_date=ref,
        ),
    )
    assert len(p_coactor.candidates) == 1
    assert p_coactor.candidates[0].kind == "user_todo"
    assert p_coactor.candidates[0].due_date == date(2026, 12, 5)


def test_domain_multiple_independent_items_in_one_sentence():
    ref = date(2026, 12, 4)  # Friday -> 明天=12-05, 后天=12-06
    plan = extract_turn_hook_plan(
        [],
        HookTurnInput(
            user_text="我明天要陪阿姨复查，后天要给老爸寄材料。",
            reply_text="好的，这两件事我都记着。",
            reference_date=ref,
        ),
    )
    assert len(plan.candidates) == 2
    by_target = {c.target: c for c in plan.candidates}
    assert set(by_target.keys()) == {"阿姨", "老爸"}
    assert by_target["阿姨"].kind == "user_todo"
    assert by_target["阿姨"].due_date == date(2026, 12, 5)
    assert "复查" in by_target["阿姨"].summary and "老爸" not in by_target["阿姨"].summary
    assert by_target["老爸"].kind == "user_todo"
    assert by_target["老爸"].due_date == date(2026, 12, 6)
    assert "寄材料" in by_target["老爸"].summary and "阿姨" not in by_target["老爸"].summary

    # 同句混合第三人称与本人事项：只入账本人事项
    plan_mixed = extract_turn_hook_plan(
        [],
        HookTurnInput(
            user_text="我同事准备明天去体检，我后天要给老爸寄材料。",
            reply_text="好的。",
            reference_date=ref,
        ),
    )
    assert len(plan_mixed.candidates) == 1
    assert plan_mixed.candidates[0].target == "老爸"
    assert plan_mixed.candidates[0].due_date == date(2026, 12, 6)


def test_questions_and_hypotheses_do_not_mutate_hooks():
    ref = date(2026, 12, 10)
    appointment = UnfinishedHookItem(
        id="mother-checkup", user_id="user", kind="user_todo", owner="user",
        summary="陪妈妈复查", target="妈妈", due_date=date(2026, 12, 9),
        dedupe_key="mother-checkup", evidence_source="user", evidence_text="周三陪妈妈复查",
    )
    for statement in (
        "妈妈的复查已经完成了吗？",
        "如果妈妈的复查已经完成了，就不用去了。",
        "若妈妈的复查已经完成了，就不用去了。",
        "妈妈的复查改到明天可以吗？",
        "妈妈的复查要不要改到明天",
        "妈妈的复查已经完成了，还是要改到明天？",
        "不用把妈妈的复查改到明天。",
        "我准备明天去体检？",
    ):
        plan = extract_turn_hook_plan([appointment], HookTurnInput(
            user_text=statement, reply_text="我在听。", reference_date=ref
        ))
        assert not (plan.candidates or plan.closures or plan.reschedules), statement

    # Execution today can complete an appointment originally due yesterday.
    for statement in ("今天已经陪妈妈去复查了。", "今天已经完成了周三那条陪妈妈复查。"):
        done = extract_turn_hook_plan([appointment], HookTurnInput(
            user_text=statement, reply_text="知道了。", reference_date=ref
        ))
        assert [(c.hook_id, c.status) for c in done.closures] == [(appointment.id, "completed")]

    moved = extract_turn_hook_plan([appointment], HookTurnInput(
        user_text="请把周三那条陪妈妈复查改到明天。", reply_text="好的。", reference_date=ref
    ))
    assert [(r.hook_id, r.due_date) for r in moved.reschedules] == [(appointment.id, date(2026, 12, 11))]


def test_assistant_acceptance_is_matched_to_each_reminder_request():
    ref = date(2026, 12, 4)
    for separator in ("。", "，"):
        plan = extract_turn_hook_plan([], HookTurnInput(
            user_text="明天提醒我陪阿姨复查，后天提醒我给老爸寄材料。",
            reply_text=f"我会提醒你陪阿姨复查{separator}寄材料我不会帮你提醒。",
            reference_date=ref,
        ))
        assert [(c.target, c.due_date, c.evidence_source) for c in plan.candidates] == [
            ("阿姨", date(2026, 12, 5), "both")
        ]
    single = extract_turn_hook_plan([], HookTurnInput(
        user_text="明天提醒我陪阿姨复查。", reply_text="好的。", reference_date=ref
    ))
    assert [(c.target, c.due_date) for c in single.candidates] == [("阿姨", date(2026, 12, 5))]
    generic_question = extract_turn_hook_plan([], HookTurnInput(
        user_text="你会提醒我吗？", reply_text="好的。", reference_date=ref
    ))
    assert generic_question.candidates == ()


# ── 2. 鉴权 / 旧账号兼容 ──────────────────────────────────────────────────────


def test_hooks_endpoints_require_auth_and_legacy_account_honest_empty(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.models import ChatMessage
    from app.db.session import SessionLocal

    assert client.get("/api/v1/chat/hooks").status_code == 401
    assert client.post(f"/api/v1/chat/hooks/{uuid.uuid4()}/close", json={"status": "completed"}).status_code == 401

    uid, headers = auth_headers("c10_legacy")

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        return AgentChatResult(text="你好，我在听。", latency_ms=20, raw={"reply": "你好，我在听。"})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

    db = SessionLocal()
    try:
        # 新账号无记录 -> 诚实返回 empty
        r0 = client.get("/api/v1/chat/hooks", headers=headers)
        assert r0.status_code == 200, r0.text
        assert r0.json()["data"] == {"source": "empty", "total_open": 0, "injected_count": 0, "items": []}

        # 旧账号：已有历史 chat_messages 但无 chat_unfinished_hooks 行 -> 仍正常读取并聊天
        legacy_conv = str(uuid.uuid4())
        db.add(
            ChatMessage(
                user_id=uid,
                conversation_id=legacy_conv,
                role="user",
                content="旧版本留下的一句历史消息",
                kind="user",
            )
        )
        db.commit()

        r1 = client.get("/api/v1/chat/hooks", headers=headers)
        assert r1.status_code == 200, r1.text
        assert r1.json()["data"]["source"] == "empty"

        r_chat = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": legacy_conv, "content": "你好呀"},
            headers=headers,
        )
        assert r_chat.status_code == 200, r_chat.text
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


# ── 3. 跨天固定时间/时区「下周三提醒你陪阿姨复查」+ 去重 + 关闭撤出 + 失败隔离 ───


def test_cross_day_aunt_checkup_fixed_tz_reopen_dedup_and_close_withdrawal(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.core.config import settings
    from app.db.session import SessionLocal
    from app.main import app
    from fastapi.testclient import TestClient

    uid, headers = auth_headers("c10_aunt")
    sh_tz = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(settings, "app_local_tz", "Asia/Shanghai")

    # 固定入账时刻：2026-12-04 10:00 Asia/Shanghai（周五）-> 下周三必为 2026-12-09
    clock = {"now": datetime(2026, 12, 4, 10, 0, tzinfo=sh_tz)}
    monkeypatch.setattr("app.core.timeutil.local_now", lambda: clock["now"])
    seq_counter = {"n": 0}

    def _fixed_ingress(_db, _port, _uid, _cid):
        seq_counter["n"] += 1
        return seq_counter["n"], clock["now"]

    monkeypatch.setattr("app.api.chat.allocate_turn_ingress", _fixed_ingress)

    injected_hooks_log: list[dict | None] = []
    replies = iter(
        [
            "好，下周三提醒你陪阿姨复查。",
            "放心，下周三提醒你陪阿姨复查，我记着呢。",
            "午饭吃面条挺暖胃的。",
            "这条回复将被护栏拦截。",
            "系统转述观察，不应污染钩子账。",
            "早安，记得下周三陪阿姨复查哦。",
            "太好了，陪阿姨复查顺利做完就放心了。",
            "好的，今天天气不错。",
        ]
    )

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        injected_hooks_log.append(kw.get("unfinished_hooks"))
        txt = next(replies)
        return AgentChatResult(text=txt, latency_ms=30, raw={"reply": txt})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

    db = SessionLocal()
    try:
        # Turn 1: 入账「下周三提醒你陪阿姨复查」
        r1 = client.post(
            "/api/v1/chat/messages",
            json={"content": "下周三提醒你陪阿姨复查"},
            headers=headers,
        )
        assert r1.status_code == 200, r1.text
        conv_id = r1.json()["data"]["conversation_id"]

        h1 = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]
        assert h1["source"] == "ledger"
        assert h1["total_open"] == 1
        assert h1["injected_count"] == 1
        item = h1["items"][0]
        assert item["kind"] == "assistant_followup"
        assert item["owner"] == "assistant"
        assert item["due_date"] == "2026-12-09"
        assert item["target"] == "阿姨"
        assert "阿姨" in item["summary"] and "复查" in item["summary"]

        # Turn 2: 重复输入不新增重复事项（mention_count 递增）
        r2 = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "下周三提醒你陪阿姨复查"},
            headers=headers,
        )
        assert r2.status_code == 200, r2.text
        assert injected_hooks_log[-1] == {
            "items": [
                {
                    "kind": "assistant_followup",
                    "owner": "assistant",
                    "summary": item["summary"],
                    "target": "阿姨",
                    "due_date": "2026-12-09",
                }
            ]
        }
        h2 = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]
        assert h2["total_open"] == 1
        assert h2["items"][0]["mention_count"] == 2

        # Turn 3: 切换话题不丢失跨天钩子（与 C-12 状态指针切话题互不干扰）
        r3 = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "换个话题，今天中午吃了牛肉面。"},
            headers=headers,
        )
        assert r3.status_code == 200, r3.text
        assert client.get("/api/v1/chat/hooks", headers=headers).json()["data"]["total_open"] == 1

        # Turn 3.5: Agent 失败与护栏拦截不得污染钩子账
        def _fake_fail(*_a, **_kw):
            raise AgentServiceError("agent down", "unavailable", 502)

        monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_fail)
        assert (
            client.post(
                "/api/v1/chat/messages",
                json={"conversation_id": conv_id, "content": "明天我要买一箱苹果。"},
                headers=headers,
            ).status_code
            == 502
        )
        monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

        monkeypatch.setattr(
            "app.api.chat.screen_generated",
            lambda _text, deep=True: {"pass": False, "detector": "rule"},
        )
        assert (
            client.post(
                "/api/v1/chat/messages",
                json={"conversation_id": conv_id, "content": "明天我要买一箱橘子。"},
                headers=headers,
            ).status_code
            == 422
        )
        monkeypatch.setattr(
            "app.api.chat.screen_generated",
            lambda _text, deep=True: {"pass": True, "detector": "rule"},
        )
        # 内部 hidden 观察不写入钩子账（模拟 care 调度不走普通接口权限时直接调 helper）
        from app.api.chat_dynamic import record_turn_hooks_safe
        from app.infra.unfinished_hooks import DbUnfinishedHookAdapter

        record_turn_hooks_safe(
            DbUnfinishedHookAdapter(db),
            user_id=uid,
            conversation_id=conv_id,
            user_message_id=str(uuid.uuid4()),
            reply_message_id=str(uuid.uuid4()),
            user_text="明天我要去银行办卡。",
            reply_text=next(replies),
            hidden=True,
        )
        assert client.get("/api/v1/chat/hooks", headers=headers).json()["data"]["total_open"] == 1

        # 隔天跨周重开：时间推进到下周一 2026-12-07 09:00 Asia/Shanghai + 全新 TestClient
        clock["now"] = datetime(2026, 12, 7, 9, 0, tzinfo=sh_tz)
        fresh_client = TestClient(app)

        r_reopen = fresh_client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "早安"},
            headers=headers,
        )
        assert r_reopen.status_code == 200, r_reopen.text
        reopen_injected = injected_hooks_log[-1]
        assert reopen_injected is not None and len(reopen_injected["items"]) == 1
        assert reopen_injected["items"][0]["due_date"] == "2026-12-09", "隔天跨周后原定日期不得漂移"
        assert reopen_injected["items"][0]["target"] == "阿姨"
        assert "复查" in reopen_injected["items"][0]["summary"]

        # Turn 5: 明确完成证据关闭钩子
        r_done = fresh_client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "陪阿姨复查已经做完了，医生说一切正常。"},
            headers=headers,
        )
        assert r_done.status_code == 200, r_done.text
        h_after = fresh_client.get("/api/v1/chat/hooks", headers=headers).json()["data"]
        assert h_after["total_open"] == 0
        assert h_after["items"] == []
        h_all = fresh_client.get("/api/v1/chat/hooks?status=all", headers=headers).json()["data"]
        assert len(h_all["items"]) == 1 and h_all["items"][0]["status"] == "completed"

        # Turn 6: 后续轮次注入中彻底撤出已关闭钩子
        r_next = fresh_client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "今天天气真好"},
            headers=headers,
        )
        assert r_next.status_code == 200, r_next.text
        assert injected_hooks_log[-1] == {"items": []}
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


# ── 4. 同步与流式完全一致 + 多条超预算 300 字整条投影 ─────────────────────────


def test_sync_and_stream_paths_share_identical_hook_ledger_and_budget_cap(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.core.config import settings
    from app.db.models import ChatUnfinishedHook
    from app.db.session import SessionLocal

    uid_sync, h_sync = auth_headers("c10_sync")
    uid_stream, h_stream = auth_headers("c10_stream")
    sh_tz = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(settings, "app_local_tz", "Asia/Shanghai")
    fixed_dt = datetime(2026, 12, 4, 10, 0, tzinfo=sh_tz)
    monkeypatch.setattr("app.core.timeutil.local_now", lambda: fixed_dt)
    seq_counter = {"n": 0}

    def _fixed_ingress(_db, _port, _uid, _cid):
        seq_counter["n"] += 1
        return seq_counter["n"], fixed_dt + timedelta(seconds=seq_counter["n"])

    monkeypatch.setattr("app.api.chat.allocate_turn_ingress", _fixed_ingress)

    sync_injected: list[dict | None] = []
    stream_injected: list[dict | None] = []

    turns = [
        ("明天我要给老爸寄降压药。", "好的，明天给老爸寄降压药记得核对快递单号。"),
        ("下周三提醒你陪阿姨复查", "放心，下周三提醒你陪阿姨复查。"),
        ("上周五的面试还在等结果，心里悬着。", "等面试结果确实让人惦记，我陪你一起等消息。"),
        ("下周三提醒你陪阿姨复查", "好，下周三提醒你陪阿姨复查。"),
        ("给老爸寄降压药已经寄出了。", "给老爸寄出降压药就踏实多了。"),
        ("陪阿姨复查取消了，不用提醒了。", "好的，陪阿姨复查这件事已经不再提醒。"),
        ("嗯好的", "我在。"),
    ]
    sync_replies = iter(r for _, r in turns)
    stream_replies = iter(r for _, r in turns)

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        sync_injected.append(kw.get("unfinished_hooks"))
        txt = next(sync_replies)
        return AgentChatResult(text=txt, latency_ms=20, raw={"reply": txt})

    def _fake_stream(user_id: str, message: str, conversation_id: str, **kw):
        stream_injected.append(kw.get("unfinished_hooks"))
        txt = next(stream_replies)
        yield ("status", {"stage": "accepted"})
        yield ("delta", txt)
        yield ("done", {"reply": txt, "latency_ms": 20})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)
    monkeypatch.setattr("app.api.chat.stream_agent_chat", _fake_stream)

    db = SessionLocal()
    try:
        conv_sync = None
        conv_stream = None
        for user_msg, _ in turns:
            bs = {"content": user_msg}
            if conv_sync:
                bs["conversation_id"] = conv_sync
            rs = client.post("/api/v1/chat/messages", json=bs, headers=h_sync)
            assert rs.status_code == 200, rs.text
            conv_sync = rs.json()["data"]["conversation_id"]

            bt = {"content": user_msg}
            if conv_stream:
                bt["conversation_id"] = conv_stream
            rt = client.post("/api/v1/chat/messages/stream", json=bt, headers=h_stream)
            assert rt.status_code == 200, rt.text
            done = [p for ev, p in _parse_sse(rt.text) if ev == "done"][0]
            conv_stream = done["conversation_id"]

        assert sync_injected == stream_injected
        # 末轮只剩 pending_outcome（面试等结果），已完成与已取消的两条已撤出
        assert len(sync_injected[-1]["items"]) == 1
        assert sync_injected[-1]["items"][0]["kind"] == "pending_outcome"
        assert "面试" in sync_injected[-1]["items"][0]["summary"]

        # 验证写入 10 条长钩子后，实际注入与公开投影均严格 <= 300 字、整条不截断
        for i in range(1, 11):
            db.add(
                ChatUnfinishedHook(
                    user_id=uid_sync,
                    kind="user_todo",
                    owner="user",
                    status="open",
                    summary=f"第{i}项跨天核对：陪阿姨去医院复查并带好医保卡与检查单",
                    target="阿姨",
                    due_date=date(2026, 12, 5) + timedelta(days=i),
                    dedupe_key=f"budget-test-{i}",
                    evidence_source="user",
                    evidence_text=f"预算压测条目 {i}",
                )
            )
        db.commit()

        from app.api.chat_dynamic import unfinished_hooks_payload
        from app.infra.unfinished_hooks import DbUnfinishedHookAdapter

        open_rows = DbUnfinishedHookAdapter(db).list_hooks(uid_sync, include_closed=False)
        payload = unfinished_hooks_payload(open_rows)
        rendered = render_unfinished_hooks_block(open_rows)
        assert len(rendered) <= MAX_UNFINISHED_HOOKS_CHARS
        assert len(payload["items"]) < len(open_rows)
        pub_injected = client.get("/api/v1/chat/hooks", headers=h_sync).json()["data"]["injected_count"]
        assert len(payload["items"]) == pub_injected
    finally:
        db.rollback()
        cleanup_user(db, uid_sync)
        cleanup_user(db, uid_stream)
        db.commit()
        db.close()


# ── 5. 两用户交错隔离 + 越权关闭 404 + 手动关闭撤出 + 注销 purge ──────────────


def test_two_users_interleaved_hook_isolation_idor_and_purge(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.core.config import settings
    from app.db.session import SessionLocal
    from app.domain.memory.purge import purge_memory_layers

    uid_a, h_a = auth_headers("c10_ua")
    uid_b, h_b = auth_headers("c10_ub")
    sh_tz = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(settings, "app_local_tz", "Asia/Shanghai")
    fixed_dt = datetime(2026, 12, 4, 10, 0, tzinfo=sh_tz)
    monkeypatch.setattr("app.core.timeutil.local_now", lambda: fixed_dt)
    seq_counter = {"n": 0}

    def _fixed_ingress(_db, _port, _uid, _cid):
        seq_counter["n"] += 1
        return seq_counter["n"], fixed_dt + timedelta(seconds=seq_counter["n"])

    monkeypatch.setattr("app.api.chat.allocate_turn_ingress", _fixed_ingress)

    seen_by_user: dict[str, list[dict | None]] = {uid_a: [], uid_b: []}

    def _fake_sync(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        seen_by_user[user_id].append(kw.get("unfinished_hooks"))
        if "阿姨" in message:
            txt = "好，下周三提醒你陪阿姨复查。"
        elif "合同" in message:
            txt = "好的，记得周末核对租房合同。"
        else:
            txt = "收到，我在。"
        return AgentChatResult(text=txt, latency_ms=20, raw={"reply": txt})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _fake_sync)

    db = SessionLocal()
    try:
        ra1 = client.post("/api/v1/chat/messages", json={"content": "下周三提醒你陪阿姨复查"}, headers=h_a)
        rb1 = client.post("/api/v1/chat/messages", json={"content": "这周六我要去整理租房合同。"}, headers=h_b)
        assert ra1.status_code == 200 and rb1.status_code == 200
        conv_a = ra1.json()["data"]["conversation_id"]
        conv_b = rb1.json()["data"]["conversation_id"]

        hooks_a = client.get("/api/v1/chat/hooks", headers=h_a).json()["data"]["items"]
        hooks_b = client.get("/api/v1/chat/hooks", headers=h_b).json()["data"]["items"]
        assert len(hooks_a) == 1 and "复查" in hooks_a[0]["summary"]
        assert len(hooks_b) == 1 and "合同" in hooks_b[0]["summary"]

        # IDOR：用户 A 不能关闭用户 B 的钩子（返回 404 且 B 的钩子不受影响）
        assert (
            client.post(
                f"/api/v1/chat/hooks/{hooks_b[0]['id']}/close",
                json={"status": "cancelled"},
                headers=h_a,
            ).status_code
            == 404
        )
        assert client.get("/api/v1/chat/hooks", headers=h_b).json()["data"]["total_open"] == 1

        # 交错二轮对话：两用户各自只收到本人的钩子注入，且不含任何内部 ID
        ra2 = client.post("/api/v1/chat/messages", json={"conversation_id": conv_a, "content": "嗯"}, headers=h_a)
        rb2 = client.post("/api/v1/chat/messages", json={"conversation_id": conv_b, "content": "嗯"}, headers=h_b)
        assert ra2.status_code == 200 and rb2.status_code == 200

        inj_a = seen_by_user[uid_a][-1]["items"]
        inj_b = seen_by_user[uid_b][-1]["items"]
        assert len(inj_a) == 1 and "复查" in inj_a[0]["summary"] and "合同" not in inj_a[0]["summary"]
        assert len(inj_b) == 1 and "合同" in inj_b[0]["summary"] and "复查" not in inj_b[0]["summary"]
        for forbidden in ("id", "user_id", "conversation_id", "dedupe_key"):
            assert forbidden not in inj_a[0]
            assert forbidden not in inj_b[0]

        # 手动 API 关闭用户 B 的钩子后立即撤出下一轮注入
        r_close_b = client.post(
            f"/api/v1/chat/hooks/{hooks_b[0]['id']}/close",
            json={"status": "completed", "reason": "已整理完毕"},
            headers=h_b,
        )
        assert r_close_b.status_code == 200, r_close_b.text
        assert r_close_b.json()["data"]["status"] == "completed"
        rb3 = client.post("/api/v1/chat/messages", json={"conversation_id": conv_b, "content": "继续聊"}, headers=h_b)
        assert rb3.status_code == 200
        assert seen_by_user[uid_b][-1] == {"items": []}

        # 账号注销 purge 清理用户 A 的 chat_unfinished_hooks，不碰用户 B
        counts = purge_memory_layers(db, uid_a)
        db.commit()
        assert counts["chat_unfinished_hooks"] == 1
        assert client.get("/api/v1/chat/hooks?status=all", headers=h_a).json()["data"]["items"] == []
        assert len(client.get("/api/v1/chat/hooks?status=all", headers=h_b).json()["data"]["items"]) == 1
    finally:
        db.rollback()
        cleanup_user(db, uid_a)
        cleanup_user(db, uid_b)
        db.commit()
        db.close()


# ── 6. C-10 复审专项回归：错关/改期唯一键冲突、旧回复复活、跨午夜入站时间 ───────


def test_api_disambiguated_closure_and_same_target_reschedule_no_unique_conflict(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.core.config import settings
    from app.db.session import SessionLocal

    uid, headers = auth_headers("c10_disambig")
    sh_tz = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(settings, "app_local_tz", "Asia/Shanghai")
    fixed_dt = datetime(2026, 12, 4, 10, 0, tzinfo=sh_tz)  # Friday
    monkeypatch.setattr("app.core.timeutil.local_now", lambda: fixed_dt)
    seq = {"n": 0}

    def _fixed_ingress(_db, _port, _uid, _cid):
        seq["n"] += 1
        return seq["n"], fixed_dt + timedelta(seconds=seq["n"])

    monkeypatch.setattr("app.api.chat.allocate_turn_ingress", _fixed_ingress)
    monkeypatch.setattr(
        "app.api.chat.call_agent_chat",
        lambda *_a, **_kw: AgentChatResult(text="好的，我记住了。", latency_ms=10, raw={"reply": "好的，我记住了。"}),
    )

    db = SessionLocal()
    try:
        r1 = client.post("/api/v1/chat/messages", json={"content": "下周三我要陪妈妈复查。"}, headers=headers)
        assert r1.status_code == 200, r1.text
        conv_id = r1.json()["data"]["conversation_id"]
        r2 = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "下周三我要陪张阿姨复查。"},
            headers=headers,
        )
        assert r2.status_code == 200, r2.text

        # 「妈妈的复查已经完成了」只关闭妈妈，不误关张阿姨
        r3 = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "妈妈的复查已经完成了。"},
            headers=headers,
        )
        assert r3.status_code == 200, r3.text
        open_items = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]["items"]
        assert len(open_items) == 1
        assert open_items[0]["target"] == "张阿姨"

        # 新增第二条同对象不同日期的复查（下周五 2026-12-11）
        r4 = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "下周五我要陪张阿姨复查。"},
            headers=headers,
        )
        assert r4.status_code == 200, r4.text
        open_items = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]["items"]
        assert sorted(item["due_date"] for item in open_items) == ["2026-12-09", "2026-12-11"]

        # 只改周三那条到下周六：仅改 12-09 -> 12-12，保留 12-11，绝不触发唯一键冲突回滚
        r5 = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "把周三陪张阿姨复查改到下周六。"},
            headers=headers,
        )
        assert r5.status_code == 200, r5.text
        open_items = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]["items"]
        assert sorted(item["due_date"] for item in open_items) == ["2026-12-11", "2026-12-12"]

        # 若明确把 12-12 改期到已有相同事项的 12-11：干净合并，不撞唯一约束回滚
        r6 = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "把12月12日陪张阿姨复查改到12月11日。"},
            headers=headers,
        )
        assert r6.status_code == 200, r6.text
        open_items = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]["items"]
        assert [item["due_date"] for item in open_items] == ["2026-12-11"]
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


def test_stale_paused_duplicate_reply_cannot_resurrect_cancelled_hook(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.session import SessionLocal
    from app.main import app
    from fastapi.testclient import TestClient

    uid, headers = auth_headers("c10_no_resurrect")

    entered_pause = threading.Event()
    release_pause = threading.Event()
    call_count = {"n": 0}
    lock = threading.Lock()

    def _controlled_agent(user_id: str, message: str, conversation_id: str, **kw) -> AgentChatResult:
        with lock:
            call_count["n"] += 1
            idx = call_count["n"]
        # 第 2 次与第 4 次请求（较早进入的重复请求）在 agent 调用处暂停，等待手动取消后再放行
        if idx in (2, 4):
            entered_pause.set()
            assert release_pause.wait(timeout=10), "timed out waiting for release_pause"
        txt = "好，下周三提醒你陪阿姨复查。"
        return AgentChatResult(text=txt, latency_ms=20, raw={"reply": txt})

    monkeypatch.setattr("app.api.chat.call_agent_chat", _controlled_agent)

    db = SessionLocal()
    try:
        # 场景 A：已有 open 事项 -> 暂停较早进入的重复请求 -> 手动取消 -> 放行旧回复，绝不复活
        r1 = client.post("/api/v1/chat/messages", json={"content": "下周三提醒你陪阿姨复查"}, headers=headers)
        assert r1.status_code == 200, r1.text
        conv_id = r1.json()["data"]["conversation_id"]
        hooks = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]["items"]
        assert len(hooks) == 1
        hook_id = hooks[0]["id"]

        def _send_dup() -> int:
            with TestClient(app) as tc:
                resp = tc.post(
                    "/api/v1/chat/messages",
                    json={"conversation_id": conv_id, "content": "下周三提醒你陪阿姨复查"},
                    headers=headers,
                )
                return resp.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_old = pool.submit(_send_dup)
            assert entered_pause.wait(timeout=10), "duplicate request did not pause in agent"

            r_cancel = client.post(
                f"/api/v1/chat/hooks/{hook_id}/close",
                json={"status": "cancelled", "reason": "手动取消"},
                headers=headers,
            )
            assert r_cancel.status_code == 200, r_cancel.text
            assert r_cancel.json()["data"]["status"] == "cancelled"

            release_pause.set()
            assert fut_old.result(timeout=10) == 200

        after_a = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]
        assert after_a["total_open"] == 0, f"旧回复不得复活已取消事项: {after_a}"
        assert after_a["items"] == []

        # 场景 B：取消之后重新发起的新请求仍可合法创建，再复现「较早请求暂停 + 较新请求建档并取消 + 放行旧请求」
        entered_pause.clear()
        release_pause.clear()

        # call #3: 新请求正常重新入账
        r_new = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "content": "下周三提醒你陪阿姨复查"},
            headers=headers,
        )
        assert r_new.status_code == 200, r_new.text
        hooks_b = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]["items"]
        assert len(hooks_b) == 1
        # 先取消掉，让场景 B 从 0 条 open 开始
        assert (
            client.post(
                f"/api/v1/chat/hooks/{hooks_b[0]['id']}/close",
                json={"status": "cancelled"},
                headers=headers,
            ).status_code
            == 200
        )

        with ThreadPoolExecutor(max_workers=2) as pool:
            # call #4 (较早入站) 暂停在 agent
            fut_older = pool.submit(_send_dup)
            assert entered_pause.wait(timeout=10), "older request did not pause in agent"

            # call #5 (较晚入站) 先完成并创建 open 事项
            r_newer = client.post(
                "/api/v1/chat/messages",
                json={"conversation_id": conv_id, "content": "下周三提醒你陪阿姨复查"},
                headers=headers,
            )
            assert r_newer.status_code == 200, r_newer.text
            open_b = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]["items"]
            assert len(open_b) == 1

            # 手动取消较晚请求创建的事项
            assert (
                client.post(
                    f"/api/v1/chat/hooks/{open_b[0]['id']}/close",
                    json={"status": "cancelled", "reason": "手动取消"},
                    headers=headers,
                ).status_code
                == 200
            )

            # 放行更早入站的 call #4
            release_pause.set()
            assert fut_older.result(timeout=10) == 200

        after_b = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]
        assert after_b["total_open"] == 0, f"较早入站的旧回复不得复活已取消事项: {after_b}"
        assert after_b["items"] == []
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


def test_late_reply_preserves_independent_open_hook(client, auth_headers, cleanup_user, monkeypatch):
    from app.db.session import SessionLocal

    uid, headers = auth_headers("c10_late_independent")
    old_content = "我明天要陪阿姨复查。"
    new_content = "我后天要给老爸寄材料。"
    entered = threading.Event()
    release = threading.Event()

    def reply(user_id: str, message: str, conversation_id: str, **kwargs) -> AgentChatResult:
        if message == old_content:
            entered.set()
            assert release.wait(10)
        return AgentChatResult(text="收到，我在听。", latency_ms=20, raw={})

    monkeypatch.setattr("app.api.chat.call_agent_chat", reply)
    db = SessionLocal()
    try:
        seed = client.post("/api/v1/chat/messages", json={"content": "你好。"}, headers=headers)
        assert seed.status_code == 200
        conversation_id = seed.json()["data"]["conversation_id"]

        def send(msg: str) -> int:
            response = client.post("/api/v1/chat/messages", headers=headers,
                                   json={"content": msg, "conversation_id": conversation_id})
            return response.status_code

        with ThreadPoolExecutor(max_workers=1) as executor:
            old = executor.submit(send, old_content)
            try:
                assert entered.wait(10)
                assert send(new_content) == 200
            finally:
                release.set()
            assert old.result(timeout=10) == 200

        items = client.get("/api/v1/chat/hooks", headers=headers).json()["data"]["items"]
        assert [(item["target"], item["status"]) for item in items] == [("阿姨", "open"), ("老爸", "open")]
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


def test_late_same_hook_mutations_respect_persisted_order(auth_headers, cleanup_user):
    from app.db.session import SessionLocal
    from app.infra.unfinished_hooks import DbUnfinishedHookAdapter

    uid, _ = auth_headers("c10_late_same_hook")
    ref = date(2026, 12, 4)
    db = SessionLocal()
    try:
        def apply(seq: int, message: str) -> list[UnfinishedHookItem]:
            return DbUnfinishedHookAdapter(db).apply_turn(uid, None, HookTurnInput(
                user_text=message, reply_text="好的。", reference_date=ref,
                turn_seq=seq, turn_at=datetime(2026, 12, 4, 12, seq, tzinfo=UTC),
            ))

        before = apply(2, "我下周三要陪阿姨复查。")
        assert len(before) == 1
        original_id = before[0].id
        moved = apply(6, "把周三那条陪阿姨复查改到下周五。")
        assert [(h.id, h.due_date) for h in moved] == [(original_id, date(2026, 12, 11))]

        for seq, text in (
            (3, "陪阿姨复查取消了。"),
            (4, "陪阿姨复查改到下周六。"),
            (5, "我下周三要陪阿姨复查。"),
        ):
            rows = apply(seq, text)
            assert [(h.id, h.due_date, h.mention_count) for h in rows] == [
                (original_id, date(2026, 12, 11), 2)
            ]

        recreated = apply(7, "我下周三要陪阿姨复查。")
        assert [h.due_date for h in recreated] == [date(2026, 12, 9), date(2026, 12, 11)]
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


def test_close_before_first_hook_reply_stays_private_and_blocks_only_old_creation(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.db.session import SessionLocal

    uid, headers = auth_headers("c10_close_before_create")
    create = "下周三提醒我陪阿姨复查。"
    cancel = "下周三陪阿姨复查不用提醒了。"
    entered = threading.Event()
    release = threading.Event()

    def reply(user_id: str, message: str, conversation_id: str, **kwargs) -> AgentChatResult:
        if message == create and not release.is_set():
            entered.set()
            assert release.wait(10)
        text = "下周三我会提醒你陪阿姨复查。" if message == create else "收到，我在听。"
        return AgentChatResult(text=text, latency_ms=20, raw={})

    monkeypatch.setattr("app.api.chat.call_agent_chat", reply)
    db = SessionLocal()
    try:
        seed = client.post("/api/v1/chat/messages", json={"content": "我后天要给老爸寄材料。"}, headers=headers)
        assert seed.status_code == 200
        conversation_id = seed.json()["data"]["conversation_id"]

        def send(msg: str) -> int:
            response = client.post("/api/v1/chat/messages", headers=headers,
                                   json={"content": msg, "conversation_id": conversation_id})
            return response.status_code

        with ThreadPoolExecutor(max_workers=1) as executor:
            old = executor.submit(send, create)
            try:
                assert entered.wait(10)
                assert send(cancel) == 200
            finally:
                release.set()
            assert old.result(timeout=10) == 200

        def all_targets() -> set[str]:
            response = client.get("/api/v1/chat/hooks?status=all", headers=headers)
            assert response.status_code == 200, response.text
            return {item["target"] for item in response.json()["data"]["items"]}

        assert all_targets() == {"老爸"}
        assert send(create) == 200
        assert all_targets() == {"阿姨", "老爸"}
    finally:
        db.rollback()
        cleanup_user(db, uid)
        db.commit()
        db.close()


def test_ingress_turn_at_resolves_relative_date_across_midnight_sync_and_stream(
    client, auth_headers, cleanup_user, monkeypatch
):
    from app.core.config import settings
    from app.db.session import SessionLocal

    uid_sync, h_sync = auth_headers("c10_mid_sync")
    uid_stream, h_stream = auth_headers("c10_mid_stream")
    sh_tz = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(settings, "app_local_tz", "Asia/Shanghai")

    # 入站时刻：周日 2026-12-06 23:59 Asia/Shanghai（UTC 15:59）-> 下周三应为 2026-12-09
    sunday_2359_utc = datetime(2026, 12, 6, 15, 59, tzinfo=UTC)
    # 落库时刻：周一 2026-12-07 00:01 Asia/Shanghai -> 若误用落库时刻会被记到 2026-12-16
    monday_0001_sh = datetime(2026, 12, 7, 0, 1, tzinfo=sh_tz)

    monkeypatch.setattr("app.core.timeutil.local_now", lambda: monday_0001_sh)
    seq = {"n": 0}

    def _sunday_ingress(_db, _port, _uid, _cid):
        seq["n"] += 1
        return seq["n"], sunday_2359_utc

    monkeypatch.setattr("app.api.chat.allocate_turn_ingress", _sunday_ingress)

    reply_txt = "好，下周三提醒你陪阿姨复查。"
    monkeypatch.setattr(
        "app.api.chat.call_agent_chat",
        lambda *_a, **_kw: AgentChatResult(text=reply_txt, latency_ms=20, raw={"reply": reply_txt}),
    )

    def _fake_stream(*_a, **_kw):
        yield ("status", {"stage": "accepted"})
        yield ("delta", reply_txt)
        yield ("done", {"reply": reply_txt, "latency_ms": 20})

    monkeypatch.setattr("app.api.chat.stream_agent_chat", _fake_stream)

    db = SessionLocal()
    try:
        rs = client.post("/api/v1/chat/messages", json={"content": "下周三提醒你陪阿姨复查"}, headers=h_sync)
        assert rs.status_code == 200, rs.text
        sync_hooks = client.get("/api/v1/chat/hooks", headers=h_sync).json()["data"]["items"]
        assert len(sync_hooks) == 1
        assert sync_hooks[0]["due_date"] == "2026-12-09", f"同步路径跨午夜日期偏移: {sync_hooks}"

        rt = client.post("/api/v1/chat/messages/stream", json={"content": "下周三提醒你陪阿姨复查"}, headers=h_stream)
        assert rt.status_code == 200, rt.text
        stream_hooks = client.get("/api/v1/chat/hooks", headers=h_stream).json()["data"]["items"]
        assert len(stream_hooks) == 1
        assert stream_hooks[0]["due_date"] == "2026-12-09", f"流式路径跨午夜日期偏移: {stream_hooks}"
    finally:
        db.rollback()
        cleanup_user(db, uid_sync)
        cleanup_user(db, uid_stream)
        db.commit()
        db.close()
