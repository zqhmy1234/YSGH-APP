"""AI 对话域契约（AG5）—— **逐字段对齐客户端既有 mock 契约**（不自创）。

契约原文（`client/components/TabAi/TabAi.uvue:6-8`，09-01 峰宝拍板）：
    POST /api/v1/chat/messages   { conversation_id?, content, attachments?[] } → { reply }
    GET  /api/v1/chat/replies/:id
    reply.kind ∈ bubble | plain+chips | cards | confirm | typing
客户端据此实现渲染分支；故本文件字段名与枚举**不得偏离**（偏离即客户端白屏/走错分支）。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# 契约枚举（客户端 TabAi 的渲染分支依据）
ReplyKind = Literal["bubble", "plain", "cards", "confirm", "typing", "plain+chips"]


class ChatAttachmentIn(BaseModel):
    """附件（契约里的 attachments[]）。MVP 仅记录，不解析内容。"""

    kind: Literal["image", "voice", "link", "file"]
    ref: str = Field(..., max_length=512, description="内容/对象引用（如 content_id 或 URL）")


class ChatMessageIn(BaseModel):
    """用户一条消息。

    `conversation_id` 可省略：一个用户只有一段会话，服务端永远落到它上面。
    传了也仍然校验归属（他人 id → 404），但落点不变。
    """

    conversation_id: str | None = Field(
        None, max_length=64,
        description="会话 ID。**可省略**——单会话模型下服务端永远落到该用户唯一那段会话",
    )
    content: str = Field(..., min_length=1, max_length=8000, description="用户输入")
    attachments: list[ChatAttachmentIn] = Field(default_factory=list)
    # 第 6 项 T01（大修 #6）：四个字段必须**显式声明**——pydantic 默认 extra='ignore'，
    # 不声明就会静默丢弃内部代发链路传来的标记（hidden 无法落库、t1 危机无法 fail-closed）。
    hidden: bool = Field(False, description="系统代发消息：用户页不可见，仅 agent 上下文保留")
    care_observation: bool = Field(False, description="系统转述的情绪观察（非用户亲口）")
    crisis_level: str | None = Field(None, description="内部信号已判定的危机级别（t1/t2/t3）")
    cadence_tier: str | None = Field(None, description="递减档位：normal/light/companion")


class ChatReplyOut(BaseModel):
    """一条回复（POST 内联返回，亦可由 GET /replies/:id 取回）。"""

    id: str
    kind: ReplyKind = "bubble"
    text: str
    chips: list[str] = Field(default_factory=list, description="plain+chips 形态的快捷问题")
    cards: list[dict[str, Any]] = Field(default_factory=list, description="cards 形态的卡组")
    created_at: str


class ChatStatePointerOut(BaseModel):
    """C-12 会话状态指针：当前话题 / 情绪基调 / 尚未回应的事项（缺依据时保留 null/空）。"""

    conversation_id: str | None = Field(None, description="所属会话 ID；无会话时为 null")
    current_topic: str | None = Field(None, description="当前话题；缺依据时为 null（未知）")
    emotional_tone: str | None = Field(None, description="情绪基调；无明确用户证据时为 null（不推定）")
    unanswered_items: list[str] = Field(default_factory=list, description="尚未回应的事项列表")
    source: Literal["conversation", "empty"] = Field(
        "empty", description="conversation=已有有效对话更新；empty=新账号或旧账号尚无状态"
    )
    version: int = Field(0, description="状态指针单调版本号")
    last_turn_seq: int = Field(0, description="最后一次生效轮次序号（并发防回退水位）")
    last_turn_at: str | None = Field(None, description="最后一次生效对话时间（ISO-8601）")
    updated_at: str | None = Field(None, description="状态指针更新时间（ISO-8601）")


class ChatMessageOut(BaseModel):
    """POST /chat/messages 响应。"""

    conversation_id: str
    reply: ChatReplyOut
    latency_ms: int = Field(..., description="本后端观测到的端到端耗时（含 agent 单轮）")
    state_pointer: ChatStatePointerOut | None = Field(
        None, description="本轮完成后最新的会话状态指针（C-12）"
    )


class ChatHistoryItemOut(BaseModel):
    """历史条目：**必须带 role** —— 历史里既有用户消息也有回复。

    为什么不复用 ChatReplyOut：后者的 `kind` 是**回复形态族**（bubble/plain/cards/…），
    而用户消息没有"回复形态"；把 `user` 塞进 ReplyKind 会让语义混淆
    （实测踩到：history 端点用 ChatReplyOut 序列化用户消息 → pydantic literal_error）。
    """

    id: str
    role: Literal["user", "assistant"]
    kind: str = Field(..., description="assistant 侧为契约形态族；user 侧为 'user'")
    text: str
    created_at: str
    # 结构化附加（2026-10-09）：历史回填也要带上 chips/cards —— 否则"重启 App 后卡片变纯文本"，
    # 同一条回复在不同时间点长得不一样（用户会以为数据坏了）。用户行恒为空。
    chips: list[str] = Field(default_factory=list)
    cards: list[dict[str, Any]] = Field(default_factory=list)


class ChatHistoryOut(BaseModel):
    """会话历史（供客户端进入会话时回填；**messages 恒按时间正序**）。

    2026-10-30（P2 D-11）分页字段：
      · 不传 `limit`/`cursor` → 全量（改造前行为，老客户端不受影响）；
      · 传了 → 返回**最近 `limit` 条**，`has_more` = 还有更早的消息，
        `cursor` = 本页最早那条的位置，回传即取更早一页（**向前翻**，聊天的使用方向）。
    """

    conversation_id: str
    messages: list[ChatHistoryItemOut]
    cursor: str | None = Field(
        None, description="取更早一页的游标（本页最早一条的位置）；无更早消息时 null"
    )
    limit: int | None = Field(None, description="本次生效的页长；null = 全量模式")
    has_more: bool = Field(False, description="true = 本次窗口之外还有更早的消息")
    state_pointer: ChatStatePointerOut | None = Field(
        None, description="本会话当前状态指针（C-12；缺状态时返回 source=empty）"
    )


class ChatConversationOut(BaseModel):
    """一个会话的摘要（供客户端"接着上次说"选会话）。

    为什么不复用 `ChatHistoryOut`：那个是按会话取消息，需要先知道 id；
    这里是**先让用户看到有哪些会话**，所以只要 id + 时间 + 条数 + 一句预览。
    """

    conversation_id: str
    last_message_at: datetime
    message_count: int
    preview: str = Field("", description="该会话第一条用户消息的前 40 字")
    state_pointer: ChatStatePointerOut | None = Field(
        None, description="本会话当前状态指针（C-12）"
    )


class ChatConversationListOut(BaseModel):
    conversations: list[ChatConversationOut]


class UnfinishedHookOut(BaseModel):
    """C-10 未完成钩子账单条视图（公开读取，含归属、日期、对象与证据摘要）。"""

    id: str
    kind: Literal["user_todo", "assistant_followup", "pending_outcome"]
    owner: Literal["user", "assistant", "shared"]
    status: Literal["open", "completed", "cancelled"]
    summary: str
    target: str | None = None
    due_date: str | None = Field(None, description="已落定的本地日期 YYYY-MM-DD；无明确日期时为 null")
    evidence_source: Literal["user", "assistant", "both"]
    evidence_text: str
    mention_count: int = 1
    user_edited: bool = False
    version: int = 1
    close_reason: str | None = None
    closed_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class UnfinishedHookListOut(BaseModel):
    """C-10 未完成钩子账列表响应（旧账号无记录时诚实返回 source=empty、items=[]）。"""

    source: Literal["ledger", "empty"] = "empty"
    total_open: int = 0
    injected_count: int = 0
    items: list[UnfinishedHookOut] = Field(default_factory=list)


class UnfinishedHookCloseIn(BaseModel):
    """手动关闭未完成钩子（完成或取消）。"""

    status: Literal["completed", "cancelled"] = "completed"
    reason: str | None = Field(None, max_length=120, description="可选关闭说明")


class CommitmentBudgetOut(BaseModel):
    """C-09 与 C-10 出站预算及实际投影统计。"""

    commitment_max_chars: int = 400
    commitment_rendered_chars: int = 0
    commitment_injected_agreements: int = 0
    hooks_max_chars: int = 300
    hooks_injected_count: int = 0


class CommitmentStateOut(BaseModel):
    """C-09 约定状态层统一视图（双方约过什么 / 谁答应做什么 / 还有什么悬着）。"""

    source: Literal["user", "derived", "empty"] = "empty"
    agreements: list[str] = Field(default_factory=list, description="用户确认的双方现行约定（C-09 自持）")
    standing_promises: list[str] = Field(
        default_factory=list, description="引用自不变量表（C-11）的长期承诺（只读引用，出站不重复注入）"
    )
    status_note: str | None = Field(None, description="用户确认的当前约定状态说明")
    user_todos: list[UnfinishedHookOut] = Field(
        default_factory=list, description="用户答应/要做的未完成事项（引用 C-10 真源）"
    )
    assistant_followups: list[UnfinishedHookOut] = Field(
        default_factory=list, description="助手答应跟进/提醒的未完成事项（引用 C-10 真源）"
    )
    pending_outcomes: list[UnfinishedHookOut] = Field(
        default_factory=list, description="悬着未决的事项（引用 C-10 真源）"
    )
    closed_items: list[UnfinishedHookOut] = Field(
        default_factory=list, description="已关闭事项（仅 include_closed=true 时返回，不进模型未完成注入）"
    )
    version: int = 0
    updated_at: str | None = None
    budget: CommitmentBudgetOut = Field(default_factory=CommitmentBudgetOut)


CommitmentAgreementStr = Annotated[str, StringConstraints(max_length=80)]


class CommitmentStateUpdateIn(BaseModel):
    """整体保存用户的双方约定与当前状态说明（PUT）。"""

    model_config = ConfigDict(extra="forbid")

    agreements: list[CommitmentAgreementStr] = Field(default_factory=list, max_length=12)
    status_note: str | None = Field(None, max_length=120)


class CommitmentStatePatchIn(BaseModel):
    """局部更正用户的双方约定或状态说明（PATCH）。"""

    model_config = ConfigDict(extra="forbid")

    agreements: list[CommitmentAgreementStr] | None = Field(default=None, max_length=12)
    status_note: str | None = Field(default=None, max_length=120)


class CommitmentItemCreateIn(BaseModel):
    """用户主动新增一条待办/跟进/悬决约定（直接写入 C-10 真源并标记 user_edited=true）。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["user_todo", "assistant_followup", "pending_outcome"] = "user_todo"
    summary: str = Field(..., min_length=1, max_length=64)
    target: str | None = Field(None, max_length=40)
    due_date: date | None = None


class CommitmentItemPatchIn(BaseModel):
    """用户更正单条约定事项的内容、归属、日期或状态（优先级高于自动抽取）。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["user_todo", "assistant_followup", "pending_outcome"] | None = None
    summary: str | None = Field(None, min_length=1, max_length=64)
    target: str | None = Field(None, max_length=40)
    due_date: date | None = None
    status: Literal["open", "completed", "cancelled"] | None = None
    close_reason: str | None = Field(None, max_length=120)
