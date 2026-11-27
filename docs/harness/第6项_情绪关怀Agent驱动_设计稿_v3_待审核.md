# 第 6 项：情绪关怀追问 · 设计稿 v3（待审核）

> 2026-11-26 v3　性质：**设计稿，未改代码、未实施**。
> **v3 相对 v2 的根本改变（用户 2026-11-26 19:53 拍板）**：
> 用户原话——"发出关怀的 Agent 就得和常与用户对话的 Agent 是一个 Agent，即使不是，那也应该具有同样的上下文！主聊天历史就应该进入上下文。"
> v2 的"全新独立 Agent + 3 条截断摘要 + 不带历史"**作废**。v3 改为：**同一个 Agent、同一个 thread_id、完整主聊天历史进上下文**。
> v1 审判报告、v2 七轮审查轨迹见 `第6项_设计稿_敌意审判报告_20261126.md`；v2 稿保留作决策痕迹。

---

## 〇、为什么改、改了什么

| 维度 | v2（作废） | v3（用户拍板） |
|---|---|---|
| Agent | 全新独立实例、专属 prompt、无 checkpointer | **同一个主聊天 Agent**（同一 model、同一 sp、同一人格） |
| 上下文 | 4 块精简包 + 3 条截断摘要 | **完整主聊天历史**（checkpointer 按 thread_id 恢复）+ 信号提示 + 风格锚点 tone |
| thread_id | 一次性 `care:<uuid>`（防历史） | **复用主会话 `care` 走同一 `{user_id}:{conversation_id}`**（要历史） |
| 入口 | 新增 agent 路由 + 新 backend client 方法 | **复用 `call_agent_chat`**（同一 `/v1/chat`），只加"关怀轮"标记与工具闸 |
| 调用方式 | 新 HTTP 契约 | 同 HTTP 契约，`message` 传关怀提示词、同一 thread_id |

**用户理由（我认可）**：关怀要"真懂我"，必须看到这个人最近在说什么、情绪怎么变化。3 条截断摘要做不到；两个人设不一致的 Agent 会让用户觉得割裂。工业界依据：OpenClaw heartbeat 默认在 main session 跑（带完整上下文），`isolatedSession` 才无历史——用户选的是默认那端。

## 一、核实过的落地事实（代码定位）

| 事实 | 代码 | 含义 |
|---|---|---|
| 主聊天 thread_id = `f"{user_id}:{conversation_id}"` | `backend/app/services/external/agent.py:75` | 关怀用同一串 ⇒ checkpointer 恢复同一段历史 |
| agent 有 thread_id 归属校验 | `agent/src/yishu/security.py::validate_thread_id` | 必须是 user_id 或以 `{user_id}:` 开头 ⇒ 用派生串天然合格，且 A 读不到 B 的历史 |
| checkpointer 按 thread_id 持久化 | `agent/src/storage/memory/memory_saver.py:302` | 关怀轮会把自己的消息也写进同一 thread ⇒ 主聊天历史里会多一条关怀问答（**需接受**） |
| 主 Agent 带 12/14 工具 | `agent/src/agents/agent.py::_TOOL_LIST()` | **关怀轮必须禁工具**，否则可能写库/搜索产生副作用 |
| 主 sp 注入 persona/digest | `agent/src/chat_service.py:200-252` `_chat_context` | 关怀轮沿用同一注入链路 ⇒ consent 闸自动生效（未授权不带画像） |
| 现有 `call_agent_chat` | `external/agent.py:58` | 已含鉴权/超时/错误归一化，复用不重造 |

## 二、完整主体与流程（8 个主体，v3 版）

| 主体 | 性质 | 职责 |
|---|---|---|
| ① 情绪检测器 | 现有 | SenseVoice 对语音产出情绪标签+分数 |
| ② 信号写入点 | **新增** | 落信号 + 当场 `app.api.rules.crisis.scan(原文)` 落危机级别 |
| ③ 信号表 | **新增** | 存信号、状态机、冷却时间戳、原文锚点 |
| ④ 最近活跃会话查找 | **新增** | 由 user_id 找到最近聊的 conversation_id ⇒ 拼出 thread_id |
| ⑤ 定时 job | **新增**（crontab 30m） | 机械收敛（去重/静默/上限/递减），产出候选，不写文案 |
| ⑥ 关怀轮调用器 | **新增** backend services | 复用 `call_agent_chat`，传同一 thread_id + 关怀提示词 + **工具闸标记** |
| ⑦ 主聊天 Agent | **现有** | 带完整历史、同一人格、同一 sp，生成关怀话术 |
| ⑧ 消息落库+端侧 | 现有 | 落 `care_followup`，点击带 thread_id 进 AI 页接着聊 |

**数据流**：①→②→③→⑤→（④找 thread_id）→⑥→⑦→⑧。危机 t2/t3 在 ②/③ 处旁路，⑦ 不参与。

## 三、第一层：信号（沿用 v2，少改动）

- 表：`care_signals(id, user_id, content_id, text_ref, detected_label, confidence, observed_at, source, crisis_level, status, decision, skip_reason, retry_count, rollback_count, fallback_sent, claimed_at, terminal_at)`
- 用户级冷却表：`care_fallback_cooldown(user_id PK, last_fallback_at)`
- `confidence` 照记、**不卡 0.7**；旧链路 `maybe_send_emotion_care` 下线（真取消），同步改 `tests/test_emotion_consume.py:129`
- 危机扫描在写信号时同步做（`app.api.rules.crisis.scan(text_ref)`），级别 `none/t1/t2/t3` 落表

## 四、第二层：worker 收敛（沿用 v2）

30 分钟 crontab、静默 22:00–08:00、每日上限 1、近 3 天递减 0→正常/1→轻问候/≥2→陪伴；`FOR UPDATE SKIP LOCKED` 防并发；CLAIMED 10 分钟回滚最多 3 次；每候选必终态（SENT/SKIPPED/FAILED+reason）。

## 五、第三层（v3 重写）：同一 Agent + 完整历史

### 5.1 怎么拿到历史
1. ④ 由 user_id 查**最近活跃会话** `conversation_id`（优先 `conversations.updated_at` 最大的一条；无会话则用 `user_id` 单独作为 thread_id——与主聊天缺省口径一致）
2. thread_id = `f"{user_id}:{conversation_id}"`
3. ⑥ 调 `call_agent_chat(user_id, message=关怀提示词, conversation_id=<查到的>)` —— 内部派生同一 thread_id
4. agent 侧 checkpointer 按该 thread_id **自动恢复完整主聊天历史**；`_chat_context` 自动注入 persona/digest（过 consent）

**这就是用户要的"同一个 Agent、同样的上下文、主聊天历史进上下文"。**

### 5.2 关怀提示词（message 里传什么）
不是把上下文包塞进去——历史由 checkpointer 自动带。message 只传**触发说明**：
```
【系统触发·非用户发言】刚才检测到你有一条语音带着"难过"的情绪（内容锚点：<content_id>）。请结合我们的对话，判断是否此刻适合问候；若适合，写一条温和克制的关怀话（短句、不追问原因、不提禁区、不带愧疚感）；若不适合，只回 SKIP。不要调用任何工具。
```
18 条文案的 **tone 特征**写进这条提示词（温和克制/句子短/给退出/不追问），不喂原句防照抄。

### 5.3 工具闸（v3 新增的关键机制）
主 Agent 带 12/14 工具，关怀轮是系统触发，**绝不能让 LLM 自己决定调工具**（会写库/搜索/发消息）。
- **新增请求字段** `care_mode: bool`（`ChatRequest` 与后端 payload 同步）
- agent 侧 `/v1/chat` 收到 `care_mode=true` → 用 `build_agent_no_tools` 同款配置（tools=[]）**但同一 sp、同一 checkpointer、同一 thread_id**
- 这是"同一个 Agent"的准确实现：**同一人格、同一历史、同一模型，只是一个不带工具的轮次**（像同一个人在不同场合说话，不是换了个人）
- 注：`build_agent_no_tools` 现有实现写死 sp 但**正是我们要的同一 sp**；它挂 checkpointer（v2 曾视为缺陷，v3 恰恰需要它带历史）——但需给它加 `care_mode` 分支以复用同一实例、同一 thread_id

### 5.4 输出与把关
- 提示词要求：要发就只输出话术正文，不发只输出 `SKIP`（纯文本协议，因复用现有 `/v1/chat` 不新增 response_format）
- **照抄检测**：3-gram 字符级 Jaccard>0.8 → 重生成 1 次 → 仍照抄 SKIPPED
- **SKIP 解析**：回复恰为 `SKIP`（或 `SKIP`+简短理由）→ 终态 SKIPPED+reason，不落消息
- **共情检查**：backend 落库前 `check_empathy(user_text=脱敏 content 原文, reply_text=生成话术, private_without_citation=True)`（fail-closed）；不过 → SKIPPED+reason
- **危机旁路**：t2/t3 不进 agent，0 次 LLM

### 5.5 三个必须接受的代价（用户已知情）
1. **关怀轮会写进主会话历史**：checkpointer 按 thread_id 存，用户下次聊天会看到"系统问候+他自己的回应"。这是"同一上下文"的自然结果，不是 bug。
2. **历史里的旧情绪可能影响生成**：Agent 看到三个月前的难过，可能生成不合时宜的关怀。缓解：提示词明确"以刚才这条信号为准，历史只作背景"。
3. **成本/延迟**：完整历史 = 更多 token；用户已明确接受 LLM 成本。

## 六、安全红线（沿用 v2 并适配 v3）

1. 危机 t2/t3 旁路、0 次 LLM；t1 或近 3 天 FAILED≥2 用固定陪伴话术兜底，`care_fallback_cooldown` 用户级时间戳 3 天冷却，过静默/开关门禁
2. 用户随时停（后端开关+API本期，端侧入口另排期）
3. 不制造愧疚、不主动提禁区（`care_copy.json::tone_policy.禁止主动提及`）
4. 可追溯：payload 带 `signal_ids + trigger_reason + content_id + thread_id`
5. 合规（待用户拍板）：第二十二条安全评估、第十三条危机话术冲突、12356 真人拨通前置门（决策台账 §29.7）

## 七、验证方案

- 历史真进上下文：构造 thread_id 先聊 3 轮，再触发关怀，断言 agent 收到的 messages 含那 3 轮（用 mock transport 抓 payload / 断言 checkpointer 恢复）
- 工具闸：care_mode=true 时断言 tools=[]（无工具调用事件）
- 同一人格：断言 sp 与正常聊天一致、persona/digest 注入一致
- 照抄/共情/SKIP/危机 0 LLM/用户级冷却：同 v2 测试方案
- 归属校验：A 用户传 B 的 thread_id → 403

## 八、需要用户拍板（v3）

| # | 问题 | 我的建议 |
|---|---|---|
| 1 | 关怀轮写进主会话历史（用户下次聊天能看见）——接受吗？ | 接受（同一上下文的必然结果） |
| 2 | `care_mode=true` 时**同一 Agent 但 tools=[]**（同一人格/历史，只关工具）——认可吗？ | 认可（否则系统触发轮会乱调工具） |
| 3 | 最近活跃会话由 `conversations.updated_at` 取——认可吗？ | 认可 |
| 4 | 旧链路下线、真取消 0.7（同 v2）——认可吗？ | 认可 |
| 5 | 合规三项（同 v2 §六.5）——怎么定？ | 需你决定 |

> 证据边界：v3 的"同一 Agent + 完整历史"来自用户明确拍板；thread_id/校验/工具闸/历史写回均有代码定位（§一）。其余参数是设计判断，送敌意审查后再交付。
