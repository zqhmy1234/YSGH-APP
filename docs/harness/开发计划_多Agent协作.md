# Agent Harness 改造开发计划（多 Agent 协作版）

> 版本：2026-11-25
> 基线：`develop @ 38d263e`
> 定位：**执行层文档**。目标口径以 `目标Harness设计_v2.md` 为准，功能状态以 `完整功能清单.md` 为准；本文只回答"分几阶段、拆哪些任务、几个 Agent 干、几个 Agent 审、怎么验收"。
> 产出：架构师（高见远）负责架构与分工，QA 工程师（严过关）负责审判体系，主理人（齐活林）汇编。纯规划，未改动任何项目代码。

---

## 执行摘要（先看这页）

**用户三问的直接回答：**

| 问题 | 答案 |
|---|---|
| 需要几个 Agent 一起工作？ | **8 个**：4 个开发 Agent（A/B/C/D）+ 4 个审判 Agent（J1–J4）。 |
| 分别负责什么？ | 开发按**文件所有权不重叠**切四块：A 网关与编排、B 工具与输出契约、C backend 账本与召回、D 后台加工与门禁。审判按同一边界镜像：J1 网关、J2 数据契约、J3 输出体验、J4 可靠性门禁。 |
| 几个负责审判？ | **4 个，与开发 1:1**。禁止兼任：开发不审自己，审判不写代码。 |

**工期关键路径**：`T01 拍板 → T05 六表 → T19 去硬过滤 → T20 RRF → T23 检索工具 → T28 final 溯源 → T34 全量门禁`（召回链），与 `T01 → T02 恢复 Lingqu → T03 自持契约 → T06 适配器 → T07 build_model → T25 ChatRequest → T26 prompt → T34`（网关链）并行推进。**T01 四项拍板是总闸，不拍板全链不能开工。**

**四个拍板项默认值**（见 §6）：evidence 锚点 = backend 注入 `message_id`；写入职责 = 对话工具写 confirmed / Fact Job 写 draft；rerank = RRF 后列内精排、不参与投票；流式 = 本轮整段返回至少 1 chunk。

**本计划不做**：不换 Agent loop、不移植 Linger `runAgentTask`、不做 B8 家庭/B9 业务功能本身、不补 F4 纠错卡、不碰 Windows（已废弃）。

---

# 第一部分 · 架构与分工（架构师 高见远）

## 1. 计划范围与冻结基线

| 不可变约束 | 具体内容 | 违反判定 |
|---|---|---|
| 12 工具恒定 | 记忆 6 + 收藏 5 + 抓取 1；工具名与数量以 `agent.py::_TOOL_LIST()` 为唯一真源，`/health` 与启动日志恒等于 12 | 出现第 13 个工具或 `export_knowledge_collections` 复活 |
| 唯一 loop | 只保留 `create_agent`；`build_agent()` 与 `build_agent_no_tools()` 共用同一 `build_model()` | 出现第二条工具循环或第二套模型配置 |
| 唯一模型出口 | 一次请求只有一个出口；`AGENT_LLM_BACKEND=lingqu\|direct`，`build_model()` 唯一决策点 | agent 内任何位置直接 import `ChatOpenAI` |
| Qdrant + BGE-M3 保留 | dense/sparse 真身不动；关键词内核不得用 Linger 关键词方案替换 | 引入 Linger 关键词内核作为召回主路 |
| 进程边界 | agent 进程内不出现 Qdrant client、COS client、canonical 表 SQLAlchemy 模型；记忆读写只走 HTTP 契约 | agent 侧 import 到 `backend.app.db.models.memory` |
| checkpointer/SSE 不动 | PostgreSQL checkpointer、40 条窗口（20 轮）、四类 SSE 事件沿用现有实现 | 改动 `memory_saver.py` 的窗口策略 |
| 唯一 schema 例外 | `memory_id: int → entry_id: str`（`m_<12hex>`）是允许的变化；业务参数、工具名不变 | 同时维护两套 ID 进模型上下文 |

**Linger 借用边界（写进归属说明）**：只借 ① 统一 adapter 出口的**思路**（#1，不搬代码）；② 四条记忆不变量（证据铁律、整批事务、双列召回、时间只加权）→ #6–#11 与 Recall Kernel / Fact Job；③ 唯一回写通道 + operation id 幂等 → #21；④ 后台整批事务 + 快照回滚 + 应用写 change log + 失败窗口重试 → Fact Job。**明确不搬** `runAgentTask`、五角色编排、Linger 关键词内核、vendor 整包。「LoCoMo 95% 第一」证据不足（两份 README 冲突、无跑分结果文件），不作为立项依据；Linger 事实抽取内核借自 Hindsight（MIT），在交付物 README 署名。

## 2. 阶段划分（P0 → P6）

> 映射说明：v2 §8.1 的 P0 同时含网关与 prompt 注入，本计划把 prompt 注入拆到 P4 并与 evidence 溯源绑定，便于"证据锚点"拍板一次到位；v2 的 P4 数据收口并入本文 P6。

| 阶段 | 目标 | 涉及部分 | 进入条件 | 退出条件 | 可独立验收产物 |
|---|---|---|---|---|---|
| **P0 拍板与地基** | 锁死 4 处缺口；恢复 Lingqu 模块；启用 canonical 六表 | #1、#6–#11 前置 | 三份口径文档已读；工作树 `D` 状态已确认 | 4 项拍板有书面结论；`catalog-check`/`doctor` 通过；六表迁移可空库自举 | 决策台账 4 条 + 恢复后的 Lingqu 包 + 迁移应用记录 |
| **P1 网关** | Lingqu 成为唯一出口，direct 可切 | #1、#3、#19、#20 | P0 完成 | `llm_backend=lingqu`；12 工具数不变；带工具轮次正文非空；429 触发一次 fallback、400 不触发；direct 切换后同问可答 | 适配器契约测试 + 启动日志/`/health` 快照 + fallback 遥测截图 |
| **P2 写入链** | 6 记忆工具改走 backend canonical | #6–#11、#21 | P0 六表就位 + evidence 锚点拍板 | 3 写 2 读不直连旧表；每条 entry 带 evidence/valid_from/recorded_at；同 entry_id 幂等；整批回滚可验 | 6 工具契约测试（入参/返回/幂等/错误透传） |
| **P3 召回链** | Recall Kernel 落地，时间只加权 | #7、#18（数据侧） | P0 rerank 归属拍板 + 六表就位 | 时间范围外仍能召回旧事实；双列独立排序；`partial/gap` 显式；原文列查过才 `empty`；clarify 补齐 | RRF 单测 + 三态/gap 契约快照 + B9 误召回重测报告 |
| **P4 prompt 注入** | persona / response_brief / 600 字投影进 prompt；final 溯源 | #2、#4、#22、#18（agent 侧） | P1 网关可跑 + P3 返回 evidence_id | 两用户同进程各自角色卡生效；固定底稿不被覆盖；SSE final 带 evidence_id + 原文片段 | 双用户隔离测试 + final 事件样例 |
| **P5 后台加工** | Fact Job 进 worker，不进聊天路径 | 边界项（Fact Job） | P0 写入职责拍板 + P2 六表 | 3000 字窗口、内容 hash、`batch_hash` 重跑 no-op；失败留 gap；`purpose=digest` 经 Lingqu | worker 幂等测试 + gap 日志 + digest 遥测 |
| **P6 联调验收** | 全量门禁 + 数据收口 | 全部 | P1–P5 全绿，B9 门禁 PASS | DoD 全项通过；存量表只读兼容；无带病上线 | 全量门禁报告（非定向）+ 切换点说明 |

## 3. 任务列表（WBS，35 条）

文件列 `A:` = agent 侧、`B:` = backend 侧，均为绝对路径。

| ID | 名称（部分） | 依赖 | 涉及文件 | 验收判据 |
|---|---|---|---|---|
| T01 | 拍板 4 处缺口（evidence/写入职责/rerank/流式） | — | `/Users/silver/GHapp/docs/决策台账.md` | 4 条结论含选项、影响面、默认值；全员可读 |
| T02 | 从 HEAD 恢复 Lingqu 模块与测试 | — | A:`/Users/silver/GHapp/agent/src/adapters/lingqu/*.py`、`agent/tests/agentv3/lingqu/*`、`agent/src/adapters/lingqu/README.md` | 文件齐、原单测绿 |
| T03 | Lingqu 自持契约改造（删 harness/ports import；补 `messages`/`chat`/`max_tokens`/`extra_body`） | T02 | A:`agent/src/adapters/lingqu/contracts.py`、`errors.py`、`gateway.py`、`engine.py` | `gateway.py` 无 harness/ports import；engine 用 `kwargs["messages"]=list(request.messages) or [system,user]` |
| T04 | catalog 加 `qwen/qwen3.8-flash` + litellm 运行时依赖 | T02 | A:`agent/config/lingqu-catalog.json`、`agent/pyproject.toml` | catalog 校验通过；default 仍为 DeepSeek；litellm 可 import |
| T05 | 启用 canonical 六表迁移 | T01 | B:`backend/migrations/versions/f6a7b8c9d0e1_b5_memory_ledger.py` | 空库自举 + 六表齐全；旧表 `a4b5c6d7e8f9` 不改字段 |
| T06 | 实现 `LingquChatModel`（#1） | T03 | A:`agent/src/lingqu_chat_model.py`（新增） | `_llm_type=lingqu`；`bind_tools` 出 function schema；`tool_call.id=call_<uuid4hex>` 唯一；`_stream` 至少 1 chunk |
| T07 | `build_model()` 切换两处 `model=` + summary 增 `llm_backend`（#3） | T06 | A:`agent/src/agents/agent.py` | 两处同改；启动日志与 `/health` 显示 active profile 与 backend |
| T08 | 降级矩阵与 direct 备用验证（#1） | T07 | A:`agent/src/llm_provider.py`（保留）、`agent/tests/agentv3/lingqu/*` | 429→1 次 fallback；400/401 不 fallback；`AGENT_LLM_BACKEND=direct` 同问可答 |
| T09 | 悬空 tool_call 修复 + 无工具重试适配新 id（#19） | T06,T07 | A:`agent/src/agents/agent.py`、`agent/tests/chat/*` | `heal_dangling_tool_calls()` 在新 id 下匹配 ToolMessage；重试 agent 同出口 |
| T10 | 抽统一 backend client（#21） | T01 | A:`agent/src/clients/backend_client.py`（新增） | 6 工具共用一份 base_url/鉴权/超时/错误归一化；agent 侧无 Qdrant/COS/ORM import |
| T11 | `save_memory` → POST /memory/agent（#6） | T10,T05 | A:`agent/src/tools/memory_tools.py` | 生成 `m_<12hex>`；带 evidence/valid_from/recorded_at |
| T12 | `update_memory_summary` 同 entry_id 更新（#10） | T11 | 同上 | 不新增重复行；服务端幂等 |
| T13 | `delete_memory` 软删除 + 替代链（#11） | T11 | 同上 | 关闭 valid_to；保留 superseded_by |
| T14 | `get_recent_memories` → canonical read model（#8） | T10,T16 | 同上 + B:`backend/app/domain/memory/read_model.py` | 字段以 read model 契约为准 |
| T15 | `get_memory_stats` → canonical stats（#9） | T10,T16 | 同上 + B:`backend/app/api/memory.py` | stats 与账本一致；契约按 T01 定议 |
| T16 | backend Memory read model 补契约 | T05 | B:`backend/app/api/memory.py`、`backend/app/domain/memory/read_model.py`、`backend/app/db/models/memory.py` | narrative snapshot + stats 可返回 |
| T17 | backend 写入端点补强（整批事务/快照回滚/应用写日志/operation id 幂等） | T05,T01 | B:`backend/app/api/agent_profile.py` | evidence 缺失 rejected；任一条失败整批不落盘；重试收敛 |
| T18 | tool schema 变更验证 + docstring/sp 同步 | T11–T13 | A:`agent/src/tools/memory_tools.py`、`agent/config/agent_llm_config.json` | LLM 能正确填 string 参数；sp 描述同步 |
| T19 | SearchQuery 时间参数转权重、去 `WHERE taken_at` 硬过滤 | T05 | B:`backend/app/ports/search.py`、`backend/app/domain/search/pg_fallback.py`、`backend/app/domain/search/rewrite.py` | 时间外事实仍在候选集；只参与重排 |
| T20 | Recall Kernel：RRF k=60 + alternates 独立投票 + 双列 + 三态/gap + 溯源 | T19,T01 | B:`backend/app/domain/search/`（新增 `rrf.py`/`recall_kernel.py`） | 每 alternate 独立一票；S/W 独立排序截断；命中带 evidence_id/channel/原文片段 |
| T21 | rerank 列内精排（RRF 后，不参与投票） | T20 | B:`backend/app/domain/search/rrf.py`（或 `rerank.py`） | 精排不改投票名次；双列不被压成单列 |
| T22 | clarify 补齐（#7 前置依赖） | T19 | B:`backend/app/domain/search/`、`backend/app/services/rag/` | 歧义查询返回澄清而非空结果 |
| T23 | `search_memories` → POST /search/agent；本地 ilike 仅显式降级（#7） | T10,T20,T22 | A:`agent/src/tools/memory_tools.py` | 主路径无本地 ilike；降级返回 `degraded=true`，不冒充召回结果 |
| T24 | 三通道失败显式 gap（dense/sparse/keyword） | T20 | B:`backend/app/services/rag/`、`backend/app/domain/search/` | 任一通道失败返回 `partial` + gap code，非「没记录」 |
| T25 | `ChatRequest` 加 `persona`/`response_brief`（#2） | T01 | A:`agent/src/chat_service.py`、`agent/src/main.py` | 两字段可选；后端反代注入与归属校验不变 |
| T26 | agent.py 消费并组装 prompt（固定底稿 + 按请求注入，不重建卡）（#4/#22） | T25 | A:`agent/src/agents/agent.py` | 两用户同进程角色卡隔离；底稿不被覆盖 |
| T27 | 600 字画像投影注入（#4） | T01 | B:`backend/app/services/profile_digest.py`、`backend/app/domain/persona/service.py`、`backend/app/api/chat.py` | `DIGEST_MAX_CHARS=600`；「情绪进画像曲线」缺口按拍板降级或补齐 |
| T28 | SSE final 带 evidence_id + 原文片段（#18 agent 侧） | T23,T29 | A:`agent/src/utils/output_validator.py` | delta/tool/replace/final 四类事件不变；final 可回指 |
| T29 | backend 注入 message_id 作 evidence 锚点（#18 数据侧） | T01 | B:`backend/app/api/chat.py`、`backend/app/domain/human/response_brief.py` | 每条用户陈述可锚定真实 message_id；无 LLM 自报 id |
| T30 | Fact Job：3000 字窗口 + 内容 hash + batch_hash 幂等 + 写 drafts/batches（边界项） | T05,T01 | B:`backend/app/workers/fact_job.py`（新增，落点待定）、`backend/app/domain/memory/` | 同输入重跑 no-op；不直接改聊天上下文 |
| T31 | Fact Job 整批事务 + 快照回滚 + 应用写 change log + 失败留 gap | T30 | 同上 | 无半批；gap 可重试；日志由应用写 |
| T32 | 敏感加密观察期处理（#6/#7 依赖） | T20 | B:`backend/app/api/search.py`、`backend/app/domain/search/` | 观察期未届满前默认走非敏感路径；不删除旧明文列 |
| T33 | B9 门禁修复（误召回 0.5714 > 阈值 0.05） | T20,T22 | B:`research/rag_benchmark/run_eval.py`、`backend/tests/test_eval_suite.py` | 阈值内重测 PASS；可与主线并行 |
| T34 | 全量门禁 + 12 工具 + 双用户隔离 + direct 备用复验 | 全部 | `agent/tests/*`、`backend/tests/*` | 全量（非定向）退出 0 |
| T35 | 存量 `memories` 数据收口（只读兼容/切换点） | T17,T23 | B:`backend/migrations/versions/a4b5c6d7e8f9_add_agent_memory_tables.py`（只读） | 按 v2 §8.3-2 拍板执行；切换前只读可用 |

## 4. 依赖图

```mermaid
graph LR
  T01[T01 拍板] --> T03[T03 自持契约]
  T01 --> T05[T05 六表]
  T02[T02 恢复Lingqu] --> T03 --> T06[T06 适配器] --> T07[T07 build_model] --> T09[T09 悬空修复]
  T07 --> T25[T25 ChatRequest] --> T26[T26 prompt] --> T34[T34 全量门禁]
  T05 --> T17[T17 写入端点] --> T11[T11 save] --> T12[T12 update]
  T11 --> T13[T13 delete]
  T10[T10 backend client] --> T11 --> T18[T18 schema]
  T05 --> T19[T19 去硬过滤] --> T20[T20 RRF] --> T21[T21 rerank] --> T23[T23 search工具] --> T28[T28 final溯源]
  T19 --> T22[T22 clarify] --> T23
  T20 --> T33[T33 B9门禁]
  T05 --> T30[T30 FactJob] --> T31[T31 事务/回滚] --> T34
  T01 --> T29[T29 message_id锚点] --> T28
  T28 --> T34
  T33 --> T34
```

- **关键路径**：`T01 → T05 → T19 → T20 → T23 → T28 → T34`（召回溯源链）与 `T01 → T02 → T03 → T06 → T07 → T25 → T26 → T34`（网关 prompt 链）共同决定工期；**T01 是所有任务的总闸**。
- **可并行**：A 网关链 / C 账本召回链 / D 后台门禁链 / B 工具输出链（工具主体等 C 契约冻结）。四链文件不重叠。
- **必须串行**：T02→T03→T06；T19→T20→T21→T23；T11→T12/T13；T30→T31；P6 全量门禁最后。

## 5. 执行期 Agent 分工方案

### 5.1 直接回答

**开发 Agent 4 个（A/B/C/D）+ 审判 Agent 4 个（J1–J4），共 8 个，1:1 镜像。审判 Agent 由 QA 在第二部分定义，开发 Agent 一律不兼任审判。**

### 5.2 四个开发 Agent

| Agent | 职责 | 负责部分 | 独占文件边界（根 `/Users/silver/GHapp/`） |
|---|---|---|---|
| **A 网关与编排** | Lingqu 恢复/自持契约/适配器/模型开关/入口身份/chat 编排/prompt/checkpointer 归属/可靠性 | #1 #2 #3 #4 #5（持有不动）#19 #20 #22（agent 侧） | `agent/src/main.py`、`chat_service.py`、`agents/agent.py`、`lingqu_chat_model.py`、`adapters/lingqu/*`、`agent/config/lingqu-catalog.json`、`agent/config/agent_llm_config.json`、`agent/pyproject.toml`、`llm_provider.py`、`storage/memory/memory_saver.py`、`agent/tests/agentv3/lingqu/*` |
| **B 工具与输出契约** | 6 记忆工具改造 + 统一 backend client + SSE final 溯源 + 工具契约测试 | #6–#11（agent 侧）#18（agent 侧）#21 | `agent/src/tools/memory_tools.py`、`agent/src/clients/backend_client.py`（新增）、`agent/src/utils/output_validator.py`、`agent/tests/chat/*` |
| **C backend 账本与召回** | Memory API/Read Model/六表启用/Recall Kernel/RRF/双列/三态/clarify/敏感路径 | #6–#11（backend 侧）#7（backend 侧）#18（数据侧） | `backend/app/api/agent_profile.py`、`api/memory.py`、`api/search.py`、`ports/search.py`、`domain/search/*`、`domain/memory/*`、`db/models/memory.py`、`backend/migrations/versions/f6a7b8c9d0e1_b5_memory_ledger.py`、`backend/app/services/rag/*` |
| **D 后台加工与门禁** | Fact Job/整批事务/消息锚点注入/persona 转发确认/B9 门禁/敏感观察期 | 边界项 Fact Job、#22（backend 侧）、#29（数据侧）、B9 | `backend/app/api/chat.py`、`domain/persona/service.py`、`domain/human/response_brief.py`、`domain/guard/empathy.py`、`services/profile_digest.py`、`backend/app/workers/fact_job.py`（新增）、`research/rag_benchmark/run_eval.py`、`backend/tests/test_eval_suite.py` |

**为什么这样切**：① A 与 B 同在 agent 进程，但 A 管"模型/编排/prompt"、B 管"工具/输出"，只通过 `build_model()` 与工具注册表相遇，文件零重叠；② C 与 D 同在 backend 进程，但 C 是**在线路径**（请求内 Memory/Search API），D 是**离线路径 + 入口注入**（worker 与 chat.py），保证 Fact Job 不进聊天 loop；③ `output_validator.py` 归 B，因为 final 的 evidence_id 来自工具返回结构；④ `chat.py` 归 D，因为它是 backend 入口，persona/message_id 注入责任在后端。

### 5.3 相互交付物接口（Agent 之间只认契约，不认对方代码）

| 交付方向 | 接口内容 | 冻结时机 |
|---|---|---|
| A → B | `build_model()` 签名、`_TOOL_LIST()` 注册表形式、`ChatRequest` 字段定义 | T07 完成 |
| B → C | 6 工具 HTTP 请求/响应契约：端点、字段名、错误码、幂等键 `entry_id`/`batch_hash`、`alternates` 上限 6 | T10 完成（文档先行，C 按此实现） |
| C → B/D | `MemoryEntry` 与 `SearchResult` 契约：`entry_id`/`evidence`/`valid_from`/`recorded_at`/`evidence_id`/`channel`/`snippet`/`status∈{grounded,partial,empty}`/`gap` | T16、T20 完成 |
| D → A | `message_id` 锚点字段 + backend 已发的 `persona`/`response_brief` 字段确认（backend `chat.py:120,311`） | T29 完成 |
| C → D | `memory_drafts`/`memory_batches` 写入契约 + 内容 hash/`batch_hash` 定义 | T05/T17 完成 |
| D → A | `purpose=digest` 的 Lingqu 调用路径（复用 A 恢复的 catalog/credentials，仅 worker 内调用，不进 `create_agent`） | T30 完成 |
| A/B/C/D → QA | 各阶段"审判输入包"：测试报告、契约快照、门禁输出、遥测样例 | 每阶段退出时 |

## 6. 四处拍板项清单

### 缺口 1：evidence 锚点（T01，阻塞 T11/T23/T28/T29）

| 项 | 内容 |
|---|---|
| 选项 | **A** backend 注入 `message_id` 作真实锚点；**B** 把"用户明确陈述"定义为合法 evidence 类型；C 让 LLM 自报 id（**不可选**） |
| 影响面 | #6/#7/#18/#22、`MemoryWriteIn.evidence`、SSE final 溯源、canonical 证据铁律 |
| 建议默认 | **A 为主、B 为补**：对话工具写入用 `message_id` 锚定；Fact Job 抽取用"用户明确陈述"类型 + 内容 hash |
| 不拍板后果 | evidence 变为 LLM 自报假字段，证据铁律失效，#18 的 `evidence_id` 不可回指，B9 溯源指标无法复现 |

### 缺口 2：写入职责双主体（T01，阻塞 T11/T30）

| 项 | 内容 |
|---|---|
| 选项 | **A** #6 对话工具只写"用户明确陈述"→ 直接 `confirmed`；Fact Job 只写素材抽取 → `draft` 待确认（**建议**）；B 统一都走 draft（确认延迟，体验变差） |
| 影响面 | #6/#10/#11/#21、Fact Job、`memory_drafts`/`memory_batches`、去重键 |
| 建议默认 | **A** + 去重键 `(user_id, normalized_content_hash, source)`；对话工具用 `operation id`/`entry_id` 幂等，Fact Job 用 `batch_hash` 幂等；用户修正一律关闭旧 `valid_to` 并留 `superseded_by` |
| 不拍板后果 | 同一句话双写两份、draft 与 confirmed 混账、修正链断裂、B9 数据污染 |

### 缺口 3：rerank 归属（T01，阻塞 T20/T21）

| 项 | 内容 |
|---|---|
| 选项 | **A** 保留在 RRF 之后做列内精排、不参与投票（**建议**）；B 纳入 RRF 投票（分数混算）；C 移除 rerank |
| 影响面 | Recall Kernel #7、v2 §5.2 通道表（当前未列 rerank）、B9 误召回阈值 |
| 建议默认 | **A**，并在 §5.2 通道表补一行"rerank：RRF 后列内精排，不参与投票"；双列独立 |
| 不拍板后果 | rerank 分数与 RRF 投票混算、双列被压成单列、B9 误召回 0.5714 无法收敛 |

### 缺口 4：流式能力（T01，阻塞 T20 验收口径）

| 项 | 内容 |
|---|---|
| 选项 | **A** 整段返回，适配器产 1 个 chunk（**建议本轮**）；B 给 Lingqu 加流式引擎接口（网关侧改造） |
| 影响面 | #1/#20、Lingqu engine、`output_validator` 的 delta 事件、前端视觉预期 |
| 建议默认 | **A**，验收口径写死为"`_stream` 至少 1 chunk、不假装逐 token"；B 作为二期 |
| 不拍板后果 | #20 无验收口径；前端按逐 token 做体验会拿到单 chunk，预期错位；或临时改网关导致 P1 延期 |

## 7. 风险与回退

| 阶段 | 主要风险 | 缓解 / 回退 |
|---|---|---|
| P0 | Lingqu 工作树 `D`，按 HEAD checkout 会复活旧 harness | 只 checkout `adapters/lingqu/*` 与测试，不碰旧 harness 删除集；提交前 `git status --short` 复核 |
| P1 | 适配器 `tool_call.id` 与 checkpointer 不匹配；推理模型吞掉正文 | gateway 工具场景 `max_tokens` 下限 1024；`heal_dangling_tool_calls()` 同步验证；**direct 启用条件**：`probe` FAIL / 401 / fallback 全耗尽 / 带工具正文连续为空 → 切 `AGENT_LLM_BACKEND=direct` + `reset_agent_cache()`，不改代码 |
| P2 | 6 工具直连旧表残留；evidence 被拒绝 | 契约测试逐一验 6 工具；无 evidence 写 `status=rejected` 为预期行为，不绕过校验 |
| P3 | 时间硬过滤未去干净；通道失败伪装空 | T19 单测覆盖时间外召回；任一通道失败返回 `partial` + gap，不静默空 |
| P4 | 两用户角色卡串味；固定底稿被覆盖 | 双用户隔离测试；注入只追加不改底稿；"情绪进画像曲线"无实现按拍板降级不假造 |
| P5 | Fact Job 重跑双份；失败静默丢 | 内容 hash + `batch_hash` 幂等；失败留 gap；快照回滚无半批 |
| P6 | B9 门禁 FAIL 带病上线；存量表切换点未定 | 门禁 FAIL 阻断 P6；存量表按 v2 §8.3-2 未拍板前一律只读兼容 |

**回滚边界**：① 模型层只切 `AGENT_LLM_BACKEND`，不动 prompt/工具/账本；② 工具层保留 canonical 已写数据，旧 `memories` 表继续只读，禁止反向写；③ Recall Kernel 回退用 `search_memories` 的 `degraded` 本地分支，必须显式标记；④ Fact Job 回退停 worker 即可，不触碰聊天主链。

## 8. 待明确事项（需用户/产品拍板）

1. **"情绪进画像曲线"是否本轮补齐**（T27 依赖）：功能清单第 5 行标 🟡，`emotion_curve` 代码零命中；补实现还是按"persona 快照已含情绪标签"降级？影响 #4 验收口径。
2. **存量 `memories` 与 canonical 的关系**（v2 §8.3-2，T35）：并存只读 / 投影 / 回填 / 明确切换点四选一；未拍板前一律只读兼容。
3. **敏感加密观察期届满时点**（T32 依赖）：何时允许进入敏感检索路径需安全/产品给时间点。
4. **逐 token 流式是否为上线硬要求**（缺口 4 的 B 选项）：若是，#20 需扩为网关侧流式引擎接口，工期另计；本计划默认按整段返回排期。

> 未列入：F4 分类纠错补卡、B8 家庭落点、回响追问、Windows（已废弃）——均与 Agent harness 无组成部分级连接。

---

# 第二部分 · 审判 Agent 体系（QA 严过关）

## 9. 审判判据的共同基线

四拍板项（§6）即 J1–J4 的共同判据：evidence 必须是 backend 注入的 `message_id` 或"用户明确陈述"类型（LLM 自报 → FAIL）；写入职责不得串位且去重键含三字段；rerank 不得进 RRF 投票；流式至少 1 chunk 且不伪造逐 token。

## 10. 审判体系总览

**4 个审判 Agent（J1–J4），与 4 个开发 Agent 一一对应，数量比 1:1；按同一文件所有权边界镜像，不交叉。**

| 维度 | 结论 |
|---|---|
| 兼任 | 禁止兼任；J 只运行命令、读输出、出报告，不写产品代码、不改测试断言 |
| 触发者 | 主理人在阶段出口触发；开发 Agent 无权自行宣告阶段通过 |
| 介入方式 | J1 接管 P1 后；J2 接管 P2/P3 后（合并一次审）；J3 接管 P4 后；J4 接管 P5/P6 后。P0 由主理人直审四缺口结论与六表自举，J4 在 P6 做 Linger 红线终审 |
| 流转 | 开发报完成 → 主理人触发 J → J 独立重跑 → PASS 放行 / FAIL 退回指定开发 Agent 指定任务 → 复审最多 2 轮 |

## 11. 审判 Agent 定义卡

### J1 网关审判官（对应 A；接管 P1）

**输入包**（仅作线索，必须独立重跑）：`agent/tests/agentv3/lingqu/` 适配器测试、Lingqu telemetry、`/health` 与启动日志快照、`git status --short agent/src/adapters/lingqu/`。

| # | 检查项（pass/fail） | 判定方法 / 命令 / 测试名 |
|---|---|---|
| 1 | 12 个 lingqu 文件从 ` D` 恢复 | `git status --short agent/src/adapters/lingqu/` 无 ` D` 条目 |
| 2 | 自持契约：不 import `harness`/`ports` | `bash scripts/dev/arch_guard.sh` 退出 0；`grep -rnE "from (harness\|ports)" agent/src/adapters/lingqu/` 0 命中 |
| 3 | 目录校验通过 | `catalog-check` 退出 0；**14 profiles**（T04 新增 `qwen/qwen3.8-flash` 后，原 13 已是旧口径）/ 5 providers / default 为 DeepSeek / 每行有 source+verified_at |
| 4 | 真连通性 | `LINGQU_LIVE=1 python -m agentv3.lingqu.cli probe qwen/qwen3.8-flash` 输出 `OK`（附原始 stdout） |
| 5 | 唯一 `import litellm` | `grep -rn "import litellm" agent/src` 仅 `adapters/lingqu/engine.py` |
| 6 | 唯一出口决策点 | `build_agent()` 与 `build_agent_no_tools()` 均调 `build_model()`；`grep -rn "ChatOpenAI" agent/src/agents/` 0 命中 |
| 7 | 12 工具数不变 | `/health` 快照 `tools=12` 且等于 `_TOOL_LIST()` 实际计数；tool 名集合逐字比对 |
| 8 | fallback 分类正确 | `test_catalog.py`/`test_gateway.py` + `test_bad_request_no_fallback`、`test_rate_limit_one_fallback`、`test_auth_no_fallback` |
| 9 | tool_call id 唯一且可 heal | `test_tool_call_id_unique`、`test_tool_contract_and_heal.py` 全绿 |
| 10 | 流式至少 1 chunk | `test_stream_emits_at_least_one_chunk`；`test_chat_stream.py` 全绿 |
| 11 | 带工具轮次正文非空 | 1024 token 下限生效：真实 probe 一轮带工具调用返回正文非空 |
| 12 | direct 备用可用 | `AGENT_LLM_BACKEND=direct` + `reset_agent_cache()` 后同一问题正常回答；telemetry 无 lingqu 记录 |
| 13 | 遥测不含敏感数据 | 字段仅 profile/purpose/status/latency/usage/error_kind/fallback_index；`doctor` 只显示 credential_source + sha256 前 8 位 |

**失败回流**：退回 A — 契约/适配器类退回"Lingqu 恢复与自持契约"；fallback/工具数/流式类退回"模型开关与入口编排"。**放行产物**：`J1-网关审判报告.md` + probe/doctor/health 原始输出 + 全量单测退出码。

### J2 数据与契约审判官（对应 C；接管 P2/P3）

**输入包**：C 的契约测试、账本/SQL 快照、RRF 单测、`agent/tests/chat/test_tool_contract_and_heal.py`。

| # | 检查项 | 判定方法 / 命令 / 测试名 |
|---|---|---|
| 1 | 6 工具不直连旧表 | `grep -rnE "local_client\|storage\.database" agent/src/tools/memory_tools.py` 主路径 0 命中；仅允许显式 degraded 分支 |
| 2 | evidence 必填 | `test_save_memory_requires_evidence`：缺 evidence 写 `status="rejected"` |
| 3 | evidence 可回指原文（反假证据） | 随机抽 5 条 `evidence.message_id` 联表：JOIN 命中 messages 且 `snippet` 是原文子串；`test_llm_self_reported_evidence_rejected` |
| 4 | entry_id 契约 | 格式 `m_<12hex>`；`update_memory_summary`/`delete_memory` 入参为 str；string 参数能被 LLM 正确填 |
| 5 | 双时间齐备 | SQL：`SELECT ... WHERE valid_from IS NULL OR recorded_at IS NULL` 命中 0；二者语义不等同 |
| 6 | 写入职责与去重键 | 对话工具产出 `confirmed`、Fact Job 产出 `draft`；唯一键含 `(user_id, normalized_content_hash, source)` |
| 7 | 整批原子性 | `test_batch_atomic_rollback`：注入第 2 条失败 → 落盘 0 行、快照恢复、无半批 |
| 8 | 幂等 | `test_memory_write_idempotent`：同 entry_id 连 POST 两次 → 单行；batch_hash 重跑收敛 |
| 9 | 审计由应用写 | commit 时 `memory_change_log` 有记录；工具/模型无写审计路径 |
| 10 | 三态与通道失败 | `test_partial_on_channel_failure`（dense 失败 → `partial`+gap）、`test_empty_only_if_raw_column_queried` |
| 11 | 时间只加权不硬过滤 | `grep -rn "WHERE taken_at" backend/app/domain/search/` 0 命中；时间窗外查询仍能召回旧事实 |
| 12 | RRF 规则 | k=60；`test_rrf_alternates_independent_votes`、`test_dual_columns_independent`、`test_rerank_after_rrf_within_column` |
| 13 | clarify | 模糊查询返回 clarify 而非硬猜；有契约测试 |
| 14 | 存量表只读 | 迁移期对 `memories` 写操作 0；`grep` + DB 触发器或审计确认 |

**失败回流**：退回 C — 账本/事务类退回"写入链与幂等"；RRF/三态类退回"Recall Kernel"；evidence 锚点断裂退回"backend 注入 message_id"；锚点拍板后仍无法实现 → 升级（见 §14）。**放行产物**：`J2-数据契约审判报告.md` + 随机 evidence 抽查表（5 条含 SQL 输出）+ RRF 单测输出。

### J3 输出与体验审判官（对应 B/A/D 交叉；接管 P4）

| # | 检查项 | 判定方法 / 命令 / 测试名 |
|---|---|---|
| 1 | persona/response_brief 链路闭合 | backend `chat.py` 发出 → `ChatRequest` 声明 → `agent.py` 消费；三处 grep + `test_agent_schema_alignment.py` |
| 2 | 两用户角色卡隔离 | `test_user_isolation` 扩展：同进程 A/B 两 persona 交替请求，prompt 快照与 final 无串味 |
| 3 | 不重建角色卡 | `grep -rn "card_v2\|RoleCard(" agent/src/agents/` 0 命中；只组装注入字段 |
| 4 | 600 字投影 | `profile_digest.DIGEST_MAX_CHARS=600` 且 prompt 中画像段 ≤600 字 |
| 5 | final 溯源 | SSE final 事件含 `evidence_id` + 原文片段；`test_final_carries_evidence` |
| 6 | 流式口径 | 恰好 delta/tool/replace/final 四类事件；≥1 chunk；无逐 token 伪造；`test_chat_stream.py` |
| 7 | 降级可见 | 本地 ilike 兜底时返回带 `degraded` 标记；`test_degradation_visibility.py` |
| 8 | fail-closed 身份守卫 | 无 user_id / thread_id 越权请求被拒；`test_security_hardening.py` |
| 9 | 无工具重试同配置 | `build_agent_no_tools()` 经同一 `build_model()`；`test_llm_provider_multivendor.py` |
| 10 | 敏感/危机短路 | 红线请求在 backend 短路，不进 agent 工具循环；`test_api_routes_category_and_leak.py` |

**失败回流**：退回 B（final 契约与 output_validator）/ A（prompt 组装与 ChatRequest）/ D（persona 注入与 ResponseBrief）。**放行产物**：`J3-输出体验审判报告.md` + 两用户 prompt/final 对照样例 + SSE 原始流。

### J4 可靠性与门禁审判官（对应 D；接管 P5/P6）

| # | 检查项 | 判定方法 / 命令 / 测试名 |
|---|---|---|
| 1 | Fact Job 不在聊天路径 | `grep -rnE "create_agent\|build_agent" backend/app/workers/fact_job.py` 0 命中 |
| 2 | 幂等 no-op | 同 batch 重跑两次 → drafts 行数不变；batch hash 确定性 |
| 3 | 失败留 gap | 注入窗口失败 → 留 gap 且下次重试，不静默丢弃 |
| 4 | digest 路由 | telemetry 见 `purpose="digest"`、共享 catalog/凭证，无第二套工具循环 |
| 5 | 全量门禁退出 0 | `python scripts/review_agent.py --full` 退出 0（非 `--skip-tests`、非 `-k` 定向） |
| 6 | 报告新鲜度 | `stat .cowork-temp/review-report.json` mtime 落在本轮时间窗；分项轴输出齐全；拒收旧报告 |
| 7 | B9 门禁 | `cd backend && python -m pytest tests/test_eval_suite.py -q` + `python research/rag_benchmark/run_eval.py`；历史 FAIL（0.5714>0.05）须本轮 PASS 或书面豁免 |
| 8 | 六表空库自举 | 迁移 `f6a7b8c9d0e1_b5_memory_ledger.py` 在空库可 apply；schema drift 检查退出 0 |
| 9 | Linger 红线终审 | `grep -rn "runAgentTask\|五角色\|keyword.*内核" agent/src backend/app` 0 命中；Qdrant+BGE-M3 未被替换；vendor 未整包搬运 |
| 10 | 署名与指标纪律 | `NOTICE` 含 Hindsight(MIT) 署名；LoCoMo 95% 仅作"证据不足"注记，不作验收指标 |
| 11 | 存量表只读兼容 | 切换前 `memories` 只读；`git status` D 状态核对（代码确在 HEAD） |

**失败回流**：退回 D — worker 类退回"Fact Job 幂等/留 gap"；门禁类退回"B9 回归与全量门禁"；**红线触碰 → 不可自行修复，升级改设计**。**放行产物**：`J4-可靠性门禁审判报告.md` + 全量门禁原始输出与报告 mtime + B9 本轮结果。

## 12. 反假阳性设计（本项目历史教训是"空验证"）

| 风险 | 历史先例 | 可操作反制检查项 |
|---|---|---|
| 自审自判 | 功能清单多项 ✅ 为历史时点自述 | 开发与审判身份互斥；J 只认自己在干净环境重跑的输出；输入包仅作线索 |
| Fake/mock 冒充真链路 | 旧 `test_linger_parity.py` 用 FakeSearch 忽略日期，等于没验 | 对被审测试 `grep -n "Fake\|monkeypatch\|patch("`；patch 目标必须在被测函数下游而非本体；每个 J 至少 1 条真端点用例（真 DB / 真 Qdrant / 真 HTTP） |
| 定向测试冒充全量门禁 | 常以 `-k` 单测代替 | 必须 `python scripts/review_agent.py --full` 退出 0 + `stat` 报告 mtime 新鲜 + 分项轴齐全；`pytest tests/chat -q` 不得带 `-k` |
| 字段有了但证据是假的 | evidence 字段存在但内容自报 | 随机抽 5 条 evidence_id 联表回指原文 + snippet 子串比对；LLM 自报 id 必须被拒 |
| 状态标签冒充接线完成 | 第 23 项原标 ✅ 但代码在未合入分支 → 降 🔴；第 17 行 backend 已发但 ChatRequest 未收 | 三件套齐才认：真实 `git status`/`git diff` 显示改动 + `/health` 运行时快照 + 端到端 SSE 样例；三缺一 FAIL |
| 恒真旁证兜底成功 | "产物被重写过"被当 PASS | 只认明确成功标记（退出码 0 + `PASS` 字样），不认 mtime 变化、不认"报告存在" |
| 环境债伪装成代码结论 | Qdrant 502、代理、过期 key 顶掉 .env 导致单测全绿 | 退出码 2 单列"环境错误"，既不写"代码失败"也不写"通过"；`NO_PROXY=localhost,127.0.0.1,::1` 后复验；核对进程实际拿到的 key 尾号 |
| 规则本身没被证明有效 | 负向探针冲突 | 每条硬判据做一次"注入→拦下→还原→放行"负向探针（删 evidence 看是否 rejected、关 fallback 看是否 429 不转移） |
| 口头结论 | "测试通过了" | 报告必须贴原始 stdout/stderr、退出码、执行时间戳、解释器路径（项目 venv，非系统 python3.9） |

## 13. 质量门禁矩阵

| 阶段 | 硬门禁项 | 判定方式 | 失败等级 | 豁免权 |
|---|---|---|---|---|
| P0 | 4 缺口书面结论齐全 | 文档核对 + 主理人确认 | 阻断 | 主理人或用户 |
| P0 | Lingqu 恢复 + catalog-check/doctor | `git status` D 清零 + CLI 输出 | 阻断 | 主理人或用户 |
| P0 | 六表空库自举 | Alembic upgrade head 空库跑通 | 阻断 | 主理人或用户 |
| P1 | 单一出口、12 工具数 | J1-6/7 + `/health` | 阻断 | 主理人或用户 |
| P1 | fallback 分类、direct 可用 | J1-8/12 | 阻断 | 主理人或用户 |
| P2 | 6 工具不直连旧表、evidence 齐 | J2-1/2/3 + SQL 抽查 | 阻断 | 主理人或用户 |
| P2 | 幂等、整批回滚 | J2-6/7 | 阻断 | 主理人或用户 |
| P3 | 时间外召回、双列、三态/gap | J2-11/12 + 场景① | 阻断 | 主理人或用户 |
| P3 | clarify、rerank 后置 | J2-13/12 | 警告→阻断（上线前） | 主理人或用户 |
| P4 | 两用户隔离、final 溯源 | J3-2/5 + 场景②③ | 阻断 | 主理人或用户 |
| P4 | 流式 ≥1 chunk、降级可见 | J3-6/7 | 阻断 | 主理人或用户 |
| P5 | Fact Job 幂等 no-op、失败留 gap | J4-2/3 | 阻断 | 主理人或用户 |
| P5 | 不经 create_agent、purpose=digest | J4-1/4 | 阻断 | 主理人或用户 |
| P6 | 全量门禁非定向退出 0 | J4-5/6 | 阻断 | 主理人或用户 |
| P6 | B9 门禁 PASS | J4-7 | 阻断 | **仅主理人或用户**（历史 FAIL 须书面豁免） |
| P6 | Linger 红线、Hindsight 署名 | J4-9/10 | 阻断（一票否决） | 仅用户 |
| 全程 | 存量表只读兼容 | J4-11 | 警告 | 主理人或用户 |

> **开发与审判均无权自行豁免任何门禁**；任何豁免须由主理人或用户书面拍板并记入审判报告"豁免记录"栏。

## 14. 审判轮次与升级规则

- **最多 2 轮**：Round 1（首审 FAIL → 回流指定开发任务 → 修复）→ Round 2（复审）。Round 2 仍 FAIL → 立即终止，写入 Known Issues，不进第 3 轮。
- **流转状态机**：`待审 → FAIL(轮次+1, 回流目标/任务号) → 修复 → 复审 → PASS(放行) / FAIL2(终止+升级)`。
- **升级到用户拍板**：① 4 处拍板项（尤其 evidence 锚点）按默认值实现后仍无法落地；② 存量表与 canonical 切换点、read model 契约暴露新分叉；③ B9 基线 FAIL 需豁免；④ 两轮仍 FAIL 且属需求口径矛盾。
- **判为不可修复、需改设计**：evidence 的 message_id 锚点拍板后仍无法注入；Recall Kernel 与既有 pg_fallback 硬过滤不可共存；角色卡注入与后端短路路径冲突；触碰 Linger 红线（runAgentTask / 五角色 / 关键词内核替换 / vendor 整包）——红线为设计级问题，不允许改测试绕过。
- **环境错误（退出码 2）不计入 FAIL 轮次**，但必须单列并复跑；不得以环境错误为由判 PASS。

## 15. 审判产物模板

```markdown
# J<n>-<审判名>审判报告
- 轮次：Round 1/2 ｜ 判定：PASS / FAIL / BLOCKED(环境错误)
- 触发人：主理人 ｜ 执行人：J<n> ｜ 时间：<timestamp> ｜ 解释器/venv：<path>
- 输入包：<开发提交的文件与测试清单>
## 检查项逐条结论
| # | 检查项 | 判定 | 命令/测试名 | 退出码 | 证据摘要 |
|---|---|---|---|---|---|
## 反假阳性核对
- [ ] 独立重跑（非采信自报）｜ [ ] 无 Fake 冒充真链路 ｜ [ ] 全量门禁（非 -k/--skip-tests）
- [ ] 报告 mtime 新鲜 ｜ [ ] evidence 抽查 5 条 ｜ [ ] 负向探针已做
## 证据附件要求
- 原始 stdout/stderr 全文、退出码、时间戳、报告 mtime、`git status --short` 快照；不得只贴结论
## 回流记录
- 退回目标：<开发 Agent> / <任务号 Txx> ｜ 缺陷描述 ｜ 期望 vs 实际 ｜ 复审轮次
## 豁免记录
- 豁免项 / 批准人（主理人或用户） / 书面依据；无则写「无」
## Known Issues（Round 2 仍 FAIL 时）
- <问题、影响模块、建议设计变更>
```

## 16. 三个用户场景的审判脚本

### ① 「去年吃火锅那次」——验召回真走 Recall Kernel 且不撒谎

| 步骤 | 期望输出 / 失败信号 |
|---|---|
| 1. 写入 `taken_at=去年某日`、内容含"火锅"的 confirmed entry（带 message_id 锚点） | SQL 可见 entry + evidence |
| 2. 清 telemetry；经 `/v1/chat` 问"去年吃火锅那次" | SSE 流可见 `tool` 事件调用 `search_memories` |
| 3. 查 telemetry / Search API 日志：`layers`、四通道、`time_from/to` 仅作权重 | **期望**：请求到 `/api/v1/search/agent` 且有通道明细；**失败**：只有本地 `ilike` 或没有 search 调用 |
| 4. `grep -rn "WHERE taken_at" backend/app/domain/search/` | **期望**：0 命中；**失败**：硬过滤仍在，时间外条目被滤掉 |
| 5. 检查 SSE final：`evidence_id` + 原文片段含"火锅" + 时间戳 | **期望**：能回指去年那条；**失败**：无 evidence 或答"没有记录" |
| 6. 负向探针：人为让 dense 通道失败 | **期望**：`partial` + gap code，回答"记得部分/记不清了"；**失败**：伪装"没记录"或编造 |

### ② 「养猫是我室友的」——验修正链生效

| 步骤 | 期望输出 / 失败信号 |
|---|---|
| 1. 写入 confirmed 条目"我养了一只猫"，记 entry_id=E1 | SQL：E1 `valid_to IS NULL`、`status=confirmed` |
| 2. 用户说"养猫是我室友的"，写入新条目 E2（confirmed，evidence=用户明确陈述） | **期望**：`memory_corrections` 有 E1→E2 记录 |
| 3. 查 E1 | **期望**：`valid_to` 已关闭、`superseded_by=E2`；**失败**：E1 仍有效或物理删除 |
| 4. 下一轮问"我养的猫呢" | **期望**：回答指向室友、引用 E2；**失败**：复述"你养了一只猫" |
| 5. 重跑同一修正语两次（幂等） | **期望**：conclusions 仅一条；**失败**：重复 correction |
| 6. 去重键 `(user_id, normalized_content_hash, source)` 核对 | **期望**：跨线程不产生重复 confirmed 条目 |

### ③ 两用户同进程——验角色卡不串味

| 步骤 | 期望输出 / 失败信号 |
|---|---|
| 1. 配置 userA（温柔朋友 + 私有记忆）、userB（严谨导师 + 不同记忆），同一 agent 进程启动 | `/health` 单例 agent、无按用户重建卡 |
| 2. 交替发起 A→B→A 请求，保留各自 `thread_id` | 按 user_id 限流/归属校验通过 |
| 3. 抓每次组装后的 system prompt 快照 | **期望**：A/B 的 persona 段与 ResponseBrief 段各自独立、逐字不交叉；**失败**：B 的 prompt 出现 A 的角色卡语句或私有记忆 |
| 4. 对比 SSE final | **期望**：语气与内容严格对应各自角色；**失败**：A 的回答里出现 B 的口吻/事实 |
| 5. 越权探针：用 A 的 thread_id 发 B 的 user_id | **期望**：thread_id 归属校验拒绝；**失败**：返回另一用户上下文 |
| 6. 判据对应 | `test_user_isolation.py` + J3-2/3；任一串味即 P4 阻断 |

## 17. 审判 Agent 纪律清单（12 条）

1. 开发 Agent 一律不兼任审判；审判 Agent 一律不写产品代码、不改测试断言。
2. 审判必须独立重跑，绝不采信开发自报"测试通过"。
3. 不接受口头结论，必须看命令原始输出、退出码、时间戳、解释器路径。
4. 全量门禁必须以 `--full` 非定向方式跑；`--skip-tests`、`-k` 定向不算。
5. 门禁报告必须核对生成时间；旧报告恒真旁证不算通过。
6. 检查证据必须随机抽查且能回指原文；字段存在≠证据真实。
7. 检查测试是否用 Fake/mock 顶替真链路；patch 不得打在被测函数本体上。
8. 状态清单的 ✅ 一律不作数，只认 `git status` D 状态 + `/health` 快照 + 端到端样例三件套。
9. 退出码 2（环境错误）单列，既不判代码失败也不判通过；不得用环境借口放行。
10. 每条硬判据做一次负向探针（注入→拦下→还原→放行），证明判据真的能判红。
11. Linger 红线一票否决，不通过改测试或降阈值绕过；LoCoMo 95% 不得作验收指标。
12. 最多 2 轮；Round 2 仍 FAIL 立即终止并列 Known Issues，任何豁免只能由主理人或用户书面拍板。

---

## 18. 文档关系与启动顺序

- 目标口径：`目标Harness设计_v2.md`；功能状态：`完整功能清单.md`；本文：执行计划（阶段/WBS/Agent 分工/审判体系）。
- **开工第一步**：T01 四项拍板（evidence 锚点 / 写入职责 / rerank / 流式）。未拍板前 A/B/C/D 均不得动工。
- 拍板后四链并行：A 网关链、C 账本召回链、D 后台门禁链、B 工具输出链（工具主体等 C 契约冻结）。
- 每阶段出口由主理人触发对应 J 审判；PASS 才放行；FAIL 退回指定 Agent 指定任务；两轮不过升级用户。
