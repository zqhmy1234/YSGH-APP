# 第 6 项：情绪关怀追问 · Agent 驱动设计稿 v2（待审核）

> 2026-11-26 v2　性质：**设计稿，未改代码、未实施**。用户明确"第 6 项还没经过设计、没通过同意"，本稿供审核。
> v1 经独立 Agent 敌意审查判定**不可实施**（核心机制建立在两个不存在的函数能力上），审判报告见 `第6项_设计稿_敌意审判报告_20261126.md`。本 v2 逐条修正了审判列出的 12 个必答问题，并把不存在的 API 换成核实过的真实路径。
> 设计真源：用户"外部信号 + 定期触发 + Agent 驱动"方向；社会学/工程调研；代码逐签名核实。

---

## 〇、先说清 v1 错在哪、v2 改了什么（审判回应）

| v1 的致命错误 | v2 的修正 |
|---|---|
| "取消 0.7"是文字游戏——旧链路 `maybe_send_emotion_care` 的 0.7 闸门仍在跑，会双发 | **旧链路触发点下线**（`consume_emotion` 不再调它），`CARE_TEMPLATES` 退役；`care_followup` 消息类型保留（端侧路由不动） |
| "专属 prompt"做不到——`build_agent_no_tools` 写死主聊天 SP，`ctx` 是死参数 | **放弃复用**，改为独立 `create_agent(system_prompt=care_prompt, checkpointer=None, response_format=CareDecision)` |
| 结构化输出协议不存在 | 同上，`response_format=CareDecision` 强制 JSON |
| 危机扫描在信号层拿不到文本（`scan(text)` 要 text） | **写信号时同步跑一次 `app.api.rules.crisis.scan(content.text)`，`crisis_level` 落表**，worker 只读不重扫 |
| `check_empathy` 默认 fail-OPEN、关怀无 user_text | 传脱敏内容摘要作 user_text，显式 `private_without_citation=True` 开 fail-closed；fail-closed 只返回 pass/reject，无 needs_rewrite 分支；**调用侧固定为 backend 落库前** |
| checkpointer 会把用户内容写进 DB、contextvar 会带画像 | 关怀实例 `checkpointer=None` 且不加 `inject_turn_context` middleware |
| 信号表无 text_ref/decision/skip_reason/retry_count | 补齐字段 + 状态机 NEW→CLAIMED→SENT/SKIPPED/FAILED + 幂等键 |
| 跨服务边界完全没写 | 补 agent 侧 HTTP 路由 + backend client 方法 + 超时/鉴权/重试 |
| 30 分钟无调度载体 | 明确部署层 crontab 每 30 分钟调一次（本项目无进程内定时器） |

## 一、用户四个追问的正面回答（v2 核实版）

**Q1 情绪检测器怎么做？**
现有检测器是**本地 SenseVoice**：`pipeline_audio.py::enrich_content_emotion`（低优先级 RQ 任务）对语音音频调 `infer_local_emotion()`，产出 `{emotion, confidence, source:"sensevoice_local"}`。文字消息**目前没有**独立情绪检测。0.7 阈值有两处：`pipeline_audio.py:131` 算 `actionable`、`notify.py:332` 用它卡关怀。**v2 的处理**：`actionable` 字段不再作为关怀触发条件（旧链路下线）；新信号层读原始 label/confidence，不看 actionable。

**Q2 定时 job 隔多久？**
**每 30 分钟**，由**部署层 crontab** 调用（本项目 `workers/maintenance.py` 是 CLI，没有任何进程内定时器，RQ 只消费）。**当前既无 care job 分支也无 crontab 配置文件——这两项是本期的实现交付物，不是已存在能力**（job 名 `care-scan`、入口 `app.workers.maintenance::care_scan`、配置 `deploy/crontab.care`）。理由：对齐工业界 heartbeat 默认 30m；低于 30 分钟像贴太紧，超过 1 小时关怀时效差。此数值已定死为 `*/30 * * * *` +08:00。

**Q3 关怀 Agent 与主聊天 Agent 复用还是新建？**
**完全新建独立实例**，不复用 `build_agent_no_tools`/`run_agent`。原因（审判核实）：前者的 SP 写死、ctx 无效、挂 checkpointer，无法满足"专属 prompt + 无历史 + 结构化输出"三个硬要求。新实例：`create_agent(model=build_model(), system_prompt=care_prompt, tools=[], checkpointer=None, response_format=CareDecision)`。复用同一个 model 出口（省 key 配置），仅此而已。

**Q4 发过去的上下文包括什么？会包括主 Agent 全部历史消息吗？**
**绝不包括**。只发四块（详见 §四）：① 触发信号 ② 18 条锚点的**tone 特征**（非原句）③ 近期上下文（最近 3 条用户自己产出的内容、确定性截断、脱敏）④ 用户边界。checkpointer=None + 新实例不加 `inject_turn_context` middleware + 一次性 thread_id 三重保险，确保不带、不存主会话历史。

## 二、整体主体与职责（8 个主体，含跨服务边界）

| 主体 | 在哪 | 职责 | 绝不做 |
|---|---|---|---|
| ① 情绪检测器 | 现有 `pipeline_audio.py` | 产出情绪标签+置信度 | 不判关怀、不写文案 |
| ② 信号写入点 | **新增** backend domain 纯逻辑 | 落一条不可变观察信号，**同时跑危机扫描** | 不设阈值、不下"该不该关怀"结论 |
| ③ 信号表 `care_signals` | **新增** | 存信号+终态+危机级别 | 不存文案 |
| ④ 定时 job | **新增**，部署层 crontab 30m | 机械收敛，产出候选、领用状态 | 不写文案、不做语义判断 |
| ⑤ 上下文组装器 | **新增** backend services | 拼四项上下文包，过 consent/脱敏 | 不带全量历史、不写画像 |
| ⑥ 关怀 Agent | **新增** agent 服务独立实例 | 看包→决定发不发→结构化输出话术 | 不查 DB、不带历史、不复用主 SP |
| ⑦ 后端→Agent HTTP 契约 | **新增** agent 路由 + backend client 方法 | 传包、收决策、超时/降级 | 不裸调、不无超时 |
| ⑧ 消息落库+端侧 | 现有 `create_message` + messages 页 | 落关怀消息、点击带锚点进 AI 页 | 不复用主 thread_id |

**数据流**：①→②→③→④→⑤→（HTTP ⑦）→⑥→⑧。危机信号在 ②/③ 处即标记，④ 直接旁路到固定话术，不进 ⑥。

## 三、第一层：谁记、怎么记

### 3.1 由谁记、在哪记
`pipeline_audio.py::enrich_content_emotion` 产出情绪后（它中途多次 commit，不存在"同一个事务"），调一个**独立的** `record_care_signal(db, content, emotion_result)` 写入——在**该函数自己的事务**里，允许 RQ 重试时按 `content_id + source` 幂等去重。

### 3.2 信号表字段（补齐审判指出的缺口）
`care_signals(id, user_id, content_id, text_ref, detected_label, confidence, observed_at, source, crisis_level, status, decision, skip_reason, retry_count, rollback_count, fallback_sent, claimed_at, terminal_at)`

**用户级冷却表** `care_fallback_cooldown(user_id PK, last_fallback_at)` —— 真正的防骚扰闸门（signal 级标记挡不住持续产生的新 FAILED）

- `text_ref`：内容原文引用（语音取 ASR 文本）——**危机扫描和可追溯性都靠它**
- `detected_label` / `confidence`：**照记**，confidence **不参与触发判定**
- `crisis_level`：**写信号时同步跑 `app.api.rules.crisis.scan(text_ref)` 的结果**（真实取值 `none/t1/t2/t3`，无 t0）
- `status`：NEW → CLAIMED → SENT / SKIPPED / FAILED（状态机）
- `decision` / `skip_reason` / `claimed_at` / `terminal_at`：终态与审计
- `retry_count`：单条信号内"照抄重生成"次数（上限 1）；`rollback_count`：CLAIMED 回滚次数（上限 3）——**两计数器独立**
- `fallback_sent`：布尔，该条信号是否已用于兜底（默认 false）
- **连续失败兜底（用户级，真冷却）**：care-scan 同一次运行内扫"近 3 天该用户 FAILED≥2 条 且 fallback_sent=false"，**且** `care_fallback_cooldown.last_fallback_at` 为空或距今 ≥3 天 → 发**一条**固定陪伴话术；发后：该批 FAILED 置 `fallback_sent=true`，并把 `last_fallback_at` 更新为现在。**每用户 3 天内最多一条**，由 `last_fallback_at` 时间戳保证（signal 级标记挡不住持续新 FAILED，必须用户级时间戳）。兜底同样过静默时段与关怀开关门禁。不依赖同 content 新信号（唯一索引会堵死）
- `source`：本期只有 `voice`（文字无检测器，删掉幻觉的 text 值）

### 3.3 三条纪律
1. 不记"该不该关怀"、不记场景分类（用户明确"不做场景映射"）
2. 不因信号改写画像（倾诉不当然授权画像）
3. **旧链路 `maybe_send_emotion_care` 的触发点下线**（从 `consume_emotion` 摘掉），`CARE_TEMPLATES` 退役为历史常量——这是"取消 0.7"的真实含义。同步改 `tests/test_emotion_consume.py:129`（当前断言产出 care_followup，摘掉后必挂）

## 四、第二层：worker 的边界

### 4.1 只做机械收敛
| 收敛 | 规则 |
|---|---|
| 去重 | 同 `content_id` 只产一次候选；status≠NEW 跳过 |
| 静默 | **本地 +08:00 22:00–08:00** 不产出（统一口径，不搞两套） |
| 每日上限 | 每天最多 1 条候选（数当天 SENT 的 signal，不数 messages） |
| 近 3 天递减 | 数近 3 天 SENT 数：0→正常档、1→轻问候档、≥2→只陪伴档（作为 `cadence_tier` 传给 Agent，不写死文案） |

### 4.2 并发与事务
- 扫描用 `SELECT ... FOR UPDATE SKIP LOCKED` 领取 NEW→CLAIMED，防两个 job 重叠双发
- `create_message` 不 commit（现有契约），worker 自己 `db.commit()` 落消息 + signal 终态，同一事务
- 幂等键**定为** `care_signals(content_id, source)` 唯一索引（不再二选一；messages 侧不做表达式索引）

### 4.3 终态与静默可见
每条候选必须有终态：SENT / SKIPPED(带 reason) / FAILED(带 reason)。**崩溃后 CLAIMED 超 10 分钟无终态的自动回滚为 NEW 重试**（最多 3 次，之后 FAILED）。每 30 分钟跑完输出计数摘要（候选/发出/跳过/失败），让静默可见。

### 4.4 不做
不写文案、不做"这个人现在想不想被关怀"的语义判断（没上下文，判断不了）、不直接调 Agent（经 ⑤⑥）。

## 五、第三层：上下文与 Agent

### 5.1 给什么（四项，缺一不可）
| 块 | 内容 | 来源 |
|---|---|---|
| A 信号 | label/confidence/锚点/crisis_level/max cadence_tier | ③ |
| B 风格锚点 | 18 条文案**只抽 tone 特征**（温和克制/句子短/不追问原因/给退出）+ 禁区清单 | `care_copy.json`，**不喂原句**防照抄 |
| C 近期上下文 | **最近 3 条 `contents` 表用户自己产出的文本**，确定性截断到 80 字，脱敏（手机号/地址/人名遮蔽） | contents 表，**不取 messages 表**（混入 AI 回复=变相带历史） |
| D 用户边界 | 静默时段、关怀开关、consent 状态 | preference/consent |

**没有摘要生成这一环**——不做二次 LLM 调取，用确定性截断，成本锁死。N=3 已定死。

### 5.2 谁给、怎么组装
后端 ⑤ 组装成 `CareContext` dataclass，经 ⑦ HTTP 传给 agent。**过 consent**：personalization 未授权 → C 块只留本条信号相关内容、不取画像/人物。**用完不落库**（Agent checkpointer=None）。

### 5.3 关怀 Agent（新建，不复用）
```
create_agent(
    model=build_model(),              # 复用 model 出口
    system_prompt=CARE_PROMPT,        # 专属，不是主 sp
    tools=[],
    checkpointer=None,                # 不持久化用户内容
    response_format=CareDecision,     # {decision, reason?, title?, body?}
)
```
新实例**不加 `inject_turn_context` middleware**——这样画像根本不会注入，比"清空 contextvar"更可靠（`set_context(None)` 需 reset token，易错）。`thread_id` 用一次性 `care:<uuid>`，因 checkpointer=None 纯粹是防误挂。

### 5.4 输出把关
- `CareDecision` 强制结构化 JSON
- `decision=send` 时：
  1. **照抄检测**：生成 body 与 18 条任一原句做 **3-gram Jaccard 相似度**（字符级），> 0.8 判"照抄"，重试 1 次；仍照抄 → SKIPPED
  2. **共情检查**：`check_empathy(user_text=脱敏内容摘要, reply_text=body, private_without_citation=True)` 开 fail-closed；fail-closed 下该函数只返回 pass/reject（needs_rewrite 分支不可达），异常或 reject → SKIPPED+reason
  3. **禁区词扫描**：命中 tone_policy 禁区 → SKIPPED
- `decision=skip` 直接终态 SKIPPED+reason

## 六、安全红线

1. **危机旁路**：`crisis_level ∈ {t2,t3}` 在 ② 已落表 → ④ 直接发 `crisis.py` 的固定话术+热线，**0 次 LLM**。危机判定在写信号时做，不在 Agent 里做。
2. **T1 兜底**：`t1` 或"近 3 天该用户 FAILED≥2 条 且该批 fallback_sent=false" → 固定陪伴话术兜底；发后该批置 `fallback_sent=true` 且 `care_fallback_cooldown.last_fallback_at=now`，**每用户 3 天最多一条**（时间戳保证，非 signal 标记）。兜底也过静默/开关门禁。**话术来源**：新增 `care_copy.json` 的 `tone_policy` 同级 `fallback_companion` 一条（因为 `crisis.py` 只有 t2/t3_reply，无 t1_reply）；不放热线（t1 非极端情境）。
3. **用户随时停**：关怀开关独立于消息开关，用户说"停"立即生效；客户端不纳入本轮，本期先做后端开关 + API（端侧入口另排期，此处如实标注）。
4. **不制造愧疚**：无回复时递减频率，不升级情感语言（设计原则，不冒称法条）。
5. **可追溯**：消息 payload 带 `signal_ids + trigger_reason + content_id`。
6. **上线前置门**：决策台账 §29.7 要求 12356 真人拨通验证——本功能上线前必须确认该门已过，未过不得发含热线话术。
7. **合规（待你决策，见 §十）**：《人工智能拟人化互动服务管理暂行办法》2026-07-15 施行——第二十二条新增功能需安全评估、第十三条极端情境联络紧急联系人（与现行 T3 话术"不能替你联系任何人"冲突）、第十六条敏感数据单独同意。这些不是我能替你拍的。

## 七、跨服务契约（审判指出的最大空洞）

- **agent 侧**：新增 `POST /v1/care/check-in`（内部端口，不对外），入参 `CareContext`，出参 `CareDecision`，用现有 `X-Agent-Token` 鉴权
- **backend 侧**：`services/external/agent.py` 新增 `call_care_check_in(payload, timeout=settings.agent_service_timeout_s)`——**不再写死 30s**，复用现有配置（v2 早稿两处写法矛盾，此处定死）
- 失败/超时 → signal 标 FAILED+reason，HTTP 不重试；**兜底在 care-scan 同一次运行内**扫"近 3 天 FAILED≥2 且 fallback_sent=false"→ 检查 `care_fallback_cooldown.last_fallback_at` 距今 ≥3 天才发一条固定话术；发后整批置 fallback_sent=true 并更新 last_fallback_at——用户级时间戳冷却，防持续新 FAILED 导致每半小时重发

## 八、本期不做

- `copy_library.py` 加载器（历史上从未存在）——18 条作为 tone 特征来源直接读 JSON。**"改 JSON 是否应生效"作为待拍板项单独问**（不再替用户答）
- 多轮关怀对话、剧情化追问——本期只一条问候 + 点击进 AI 页

## 九、验证方案（补上审判指出的不可测项）

- 纯规则：收敛（去重/静默/上限/递减）无 DB 单测
- 历史隔离：断言发给 agent 的 payload 不含任何主会话消息 id；断言 checkpointer 实例为 None
- 照抄：定义 **3-gram 字符级 Jaccard>0.8**，mock 一个照抄输出断言被拒+重生成 1 次
- 危机 0 次 LLM：直接构造 `crisis_level=t2` 的 signal，断言走固定话术分支且 HTTP mock 零调用
- 终态：mock worker 崩溃在 CLAIMED，断言 10 分钟后回滚重试
- 并发：两个 worker 同时扫描，断言 `FOR UPDATE SKIP LOCKED` 不双发
- 共情：mock `check_empathy` 异常，断言 SKIPPED+reason（fail-closed 真生效）
- consent：未授权时断言 C 块不含画像/人物字段

## 十、需要用户拍板（6 项）+ 实现前定死参数（12 项）

| # | 问题 | 我的建议 |
|---|---|---|
| 1 | 旧链路 `maybe_send_emotion_care` **下线**（真取消 0.7），`CARE_TEMPLATES` 退役——认可吗？ | 认可（否则双发） |
| 2 | 关怀 Agent **完全新建独立实例**（不复用 build_agent_no_tools）——认可吗？ | 认可（专属 prompt/结构化/无历史三者只有新建能满足） |
| 3 | Agent 生成失败/照抄/共情不过 → **不发+记原因**；T1 或"近 3 天 FAILED≥2 条"用固定话术兜底（`care_fallback_cooldown` 用户级时间戳，每用户 3 天最多一条，过静默/开关）——可以吗？ | 可以 |
| 4 | 关怀开关本期只做后端+API（客户端不纳入本轮），端侧入口另排期——接受吗？ | 接受（符合你此前边界） |
| 5 | 18 条 JSON **只读作 tone 来源**，改 JSON 不自动生效（加载器从未存在）——要补加载器吗？ | 本期不补，但这是独立决定，请你拍 |
| 6 | **合规**：第二十二条安全评估是否要做？第十三条"联络紧急联系人"与现行 T3 话术冲突怎么解？12356 真人拨通前置门是否已过？ | 需你决定；我不替你承诺合规 |
| 7 | **实现前定死的参数**（12 项）：① tick `*/30 * * * *` +08:00；② 静默 22:00–08:00；③ 每日上限 1 条；④ 递减 近3天SENT 0→正常/1→轻问候/≥2→陪伴；⑤ N=3+80字确定性截断；⑥ 超时 `settings.agent_service_timeout_s`；⑦ HTTP 失败 0 重试、照抄重生成 1 次；⑧ CLAIMED 10 分钟回滚、`rollback_count` 上限 3（与 `retry_count` 独立）；⑨ 3-gram 字符级 Jaccard>0.8；⑩ 幂等唯一索引 `care_signals(content_id, source)`；⑪ crisis level `none/t1/t2/t3`，旁路 `{t2,t3}` 0 次 LLM；⑫ `check_empathy(user_text=脱敏摘要, private_without_citation=True)` 在 backend 落库前调用 | 全部定死，无留空 |

> 证据边界：三层方向、18 条文案、危机红线来自用户意图；OpenClaw/主动陪伴 timing/法规为外部调研；本稿具体机制（字段、API、阈值、状态机、decision 规则）均为**我的设计判断，待用户拍板**。v1 的错误已由独立审查逐条指出并落盘，本稿不隐瞒。
