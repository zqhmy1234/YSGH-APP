"""C-09 约定状态层 Agent 侧 prompt 装配与去重/预算回归测试。"""

from __future__ import annotations

from agents.prompt_layers import (
    COMMITMENT_STATE_HEADER,
    MAX_COMMITMENT_STATE_CHARS,
    MAX_UNFINISHED_HOOKS_CHARS,
    UNFINISHED_HOOKS_HEADER,
    PromptAssembler,
    render_commitment_state_block,
    render_unfinished_hooks_block,
)

BASE = "静态基座：测试用固定底稿。"


def test_commitment_state_prompt_block_budget_dedup_and_no_leak() -> None:
    assert render_commitment_state_block(None) == ""

    invariants = {
        "address_user": "林女士",
        "address_people": [],
        "promises": ["不催我做决定"],
        "taboos": [],
        "relationship_years": "三年",
    }
    commitment_state = {
        "agreements": ["不催我做决定", "每周日晚上一起复盘这一周", "讨论 role_id 命名规范也不误拦"],
        "status_note": "稳步跟进复查和面试",
        "user_todo_count": 1,
        "assistant_followup_count": 1,
        "pending_outcome_count": 0,
    }
    unfinished_hooks = {
        "items": [
            {
                "kind": "assistant_followup",
                "owner": "assistant",
                "summary": "陪张阿姨复查",
                "target": "张阿姨",
                "due_date": "2026-12-10",
            },
            {
                "kind": "user_todo",
                "owner": "user",
                "summary": "给老爸寄降压药",
                "target": "老爸",
                "due_date": "2026-12-05",
            },
        ]
    }

    prompt = PromptAssembler().assemble(
        BASE,
        invariants=invariants,
        commitment_state=commitment_state,
        unfinished_hooks=unfinished_hooks,
    )
    assert COMMITMENT_STATE_HEADER in prompt
    assert UNFINISHED_HOOKS_HEADER in prompt

    # C-11 长期承诺「不催我做决定」只出现一次（在【不变量表】，不重复进【约定状态】）
    assert prompt.count("不催我做决定") == 1
    # C-10 明细只在【未完成钩子】，不在【约定状态】重复展开
    assert prompt.count("陪张阿姨复查") == 1
    assert prompt.count("给老爸寄降压药") == 1

    # C-09 与 C-10 块预算各自严格满足上限
    c09_block = render_commitment_state_block(commitment_state, invariants=invariants)
    assert len(c09_block) <= MAX_COMMITMENT_STATE_CHARS
    c10_block = render_unfinished_hooks_block(unfinished_hooks)
    assert len(c10_block) <= MAX_UNFINISHED_HOOKS_CHARS

    # 超预算时按完整条目投影，绝不截断单条
    overflow = {
        "agreements": [f"第{i}条双方约定：每周固定核对一次家里长辈的复查预约与备药清单" for i in range(1, 13)],
        "status_note": "当前状态备注",
        "user_todo_count": 2,
        "assistant_followup_count": 1,
        "pending_outcome_count": 1,
    }
    overflow_block = render_commitment_state_block(overflow)
    assert len(overflow_block) <= MAX_COMMITMENT_STATE_CHARS
    assert "…（已截断）" not in overflow_block
    assert "待办与悬决：用户待办 2 项 / 助手答应跟进 1 项 / 悬着未决 1 项" in overflow_block

    # 全部关闭后，未完成钩子撤出，约定状态不再展示未完成事项
    closed_prompt = PromptAssembler().assemble(
        BASE,
        commitment_state={
            "agreements": ["每周日晚上一起复盘这一周"],
            "status_note": None,
            "user_todo_count": 0,
            "assistant_followup_count": 0,
            "pending_outcome_count": 0,
        },
        unfinished_hooks={"items": []},
    )
    assert UNFINISHED_HOOKS_HEADER not in closed_prompt
    assert "当前无未完成事项" in closed_prompt
