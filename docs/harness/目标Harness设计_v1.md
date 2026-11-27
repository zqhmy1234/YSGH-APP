# 目标 Harness 设计 v1（唯一口径）

> 版本：2026-11-25・基线：
>
> `develop`
>
>  @ 
>
> `38d263e`
>
> （以 
>
> `git rev-parse HEAD`
>
>  为准）
> 状态：
>
> **目标设计，不是已实现状态**
>
> 。当前运行时仍是 legacy LangGraph Agent。
> 本文是「目标 harness 是什么、不是什么、怎么接线」的唯一来源。旧的 V3 / 五角色 / 架构总图 / 架构扩展文档已删除；历史台账（
>
> `docs/决策台账.md`
>
> 、
>
> `docs/lessons.md`
>
> 、
>
> `progress.md`
>
> ）保留为历史，不再作为当前架构入口。



***

## 0. 一句话结论

**主链不动：仍然是&#x20;**`legacy_agent_main.py → agents/agent.py`**&#x20;的 LangGraph&#x20;**`create_agent`**&#x20;+ 12 个工具。只把记忆的「写入记账」和「召回排序」从 agent 直连旧表，改成经 backend 的 canonical 记忆服务与检索服务。**



```
Backend /v1/chat
      │
      ▼
legacy_agent_main.py
      │
      ▼
agents/agent.py  ── create_agent(...) ── 12 tools
      │                                   │
      │                                   ├─ 记忆写 3 ──→ Backend Memory API ──→ B5 canonical ledger
      │                                   ├─ 记忆读 2 ──→ Backend Memory API（read model）
      │                                   └─ 记忆搜 1 ──→ Backend Search Kernel ──→ Qdrant/BGE + B5 ledger
      │
      ├─ llm_provider.py（qwen3.8-flash / DeepSeek）
      └─ LangGraph checkpointer（PostgreSQL）
```

**不引入第二个 loop，不恢复五角色，不移植&#x20;**`runAgentTask`**，不引入 Lingqu。**



***

## 1. 当前真实状态（先校正事实）



| 项                   | 当前事实                                                                                                                                                                                       |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 唯一入口                | `agent/src/main.py` → `agent/src/legacy_agent_main.py`                                                                                                                                     |
| 唯一聊天主链              | `agent/src/agents/agent.py` 的 LangGraph `create_agent`                                                                                                                                     |
| 工具                  | **12 个**：记忆 6 + 收藏 5 + 抓取 1；`export_knowledge_collections` 已摘除                                                                                                                             |
| 模型                  | `agent/src/llm_provider.py`；默认 `qwen3.8-flash` / DashScope，可配 DeepSeek                                                                                                                     |
| 角色卡                 | backend 构造 persona /response\_brief 并随请求发送；legacy `ChatRequest` 当前只接收 `user_id/message/thread_id`，**未消费这些字段**                                                                              |
| 记忆读写                | `save/update/delete/recent/stats` 经 `storage/database/local_client.py` **直连 PostgreSQL 旧&#x20;**`memories`**&#x20;表**；`search_memories` 先本地 `ilike`，再合并 backend RAG                        |
| 记忆召回                | `search_memories` 先查本地 `memories` 的 `ilike`，再合并 backend RAG；时间过滤在 backend 侧仍是硬过滤                                                                                                           |
| 旧 `memories` 表      | 迁移 `a4b5c6d7e8f9_add_agent_memory_tables.py`；**没有&#x20;**`evidence`**&#x20;/&#x20;**`valid_from`**&#x20;/&#x20;**`valid_to`**&#x20;/&#x20;**`recorded_at`                                  |
| B5 canonical ledger | 迁移 `f6a7b8c9d0e1_b5_memory_ledger.py` **已存在**：`memory_entries` / `memory_fact_claims` / `memory_corrections` / `memory_batches` / `memory_change_log` / `memory_drafts`；**未接线到 legacy 工具** |
| B5 写入端点             | `POST /api/v1/memory/agent`（`backend/app/api/agent_profile.py`）**已存在**；当前 legacy 没调用                                                                                                       |
| B5 读取端点             | `GET /api/v1/memory/agent`（`backend/app/api/memory.py`）**已存在**；当前 legacy 没调用                                                                                                               |
| 旧五角色 harness        | **工作树已删除（**`git status`**&#x20;为&#x20;**`D`**），未暂存、未提交**；HEAD `38d263e` 里仍在。按 HEAD checkout 会复活                                                                                            |
| Lingqu              | 当前 legacy **没有** Lingqu；它是已删除的 V3 层                                                                                                                                                        |
| Linger              | 完整 vendor 在 `agent/vendor/linger-upstream/`；不是运行时依赖                                                                                                                                        |

> **工作树删除 ≠ 仓库删除。**
>
>  在提交这批 
>
> `D`
>
>  之前，任何「按 HEAD 恢复」都会把五角色 harness 带回来。新会话判断当前状态必须以 
>
> `git status --short`
>
>  为准，不能只看 HEAD。



***

## 2. 正确理解：旧说法逐条作废



| 旧说法                                 | 正确口径                                                                                                                                        |
| ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| 「当前跑的是五角色 Agent-v3 harness」         | 错。当前跑的是 legacy LangGraph Agent；旧 harness 在工作树已 `D`，HEAD 里仍在                                                                                 |
| 「Lingqu 是当前模型网关」                    | 错。当前是 `llm_provider.py`；Lingqu 已随 V3 删除                                                                                                     |
| 「Linger 的 `runAgentTask` 是聊天主 loop」 | 错。它是后台记忆维护 loop，调用点全在 `memory/day-read.ts` 与 `llm-wiki/agent-wiki-backend.ts`；未移植                                                           |
| 「Linger 有一个可移植的通用 Agent loop」       | 错。主对话模型 loop 在第三方 Runtime（codex/claude/pi/antigravity）；`run-loop.ts` 只是运行编排                                                                 |
| 「Linger 的记忆内核是它原创的」                 | 错。服务外壳是 Linger 的，事实抽取与时间召回内核借自 Hindsight（MIT）                                                                                               |
| 「当前是 13 个工具」                        | 错。实测 **12 个**；`export_knowledge_collections` 已摘除                                                                                            |
| 「只换 4 个记忆工具」                        | 错。**6 个记忆工具**受影响：`save_memory` / `search_memories` / `get_recent_memories` / `get_memory_stats` / `update_memory_summary` / `delete_memory` |
| 「B5 账本是这次新建的」                       | 错。迁移 `f6a7b8c9d0e1` 已存在；这次是**启用 + 接线**，不是建表                                                                                                 |
| 「写入内核可以画在 agent 工具内部」               | 错。canonical 写入在 backend；agent 只能走 `POST /api/v1/memory/agent`                                                                               |
| 「召回内核可以画在 agent 侧」                  | 错。Qdrant/BGE-M3、PG keyword、时间通道都在 backend；agent 只收 `SearchResult`                                                                           |
| 「旧 harness 可以保留作回滚」                 | 错。只从 HEAD 取回**机制**，不恢复五角色编排、API、适配器、提示词和测试                                                                                                  |
| 「LoCoMo 95% 是已验证收益」                 | 错。证据不足；两份 README 冲突、本机无结果文件，不能作为设计依据                                                                                                        |
| 「12 个工具接口完全不变」                      | 不准确。**工具名和数量不变**；但 canonical `entry_id` 是字符串（`m_<12hex>`），旧工具是 `memory_id: int`，参数类型是否改 string 必须作为接线决策                                     |



***

## 3. 目标边界：Agent 只做对话，Backend 做账本与召回

### 3.1 Agent 进程

保留：



* `legacy_agent_main.py` 服务入口与 SSE；

* `agents/agent.py` 的 `create_agent` 工具循环；

* `llm_provider.py`；

* LangGraph checkpointer（`thread_id`、40 条窗口）；

* 输出校验、无工具重试、悬空 `tool_call` 修复；

* 12 个工具名与工具数量；

* 角色卡 /persona 由请求携带，不在 agent 内重建。

不保留：



* 五角色 Orchestrator；

* `runAgentTask` 主链；

* 第二套 loop / 第二套编排；

* Lingqu。

### 3.2 Backend 进程

承担：



| 组件                       | 职责                                                                                                                        | 现状                   |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------- | -------------------- |
| Memory API               | `POST/GET/DELETE /api/v1/memory/agent`；`propose → validate → commit`；整批失败回滚                                               | 端点已有；legacy 未接       |
| B5 canonical ledger      | `memory_entries` / `memory_fact_claims` / `memory_corrections` / `memory_batches` / `memory_change_log` / `memory_drafts` | 迁移已有；未接线             |
| Recall Kernel            | dense/sparse + keyword + ledger/time 多路；RRF k=60；alternates ≤6；原文 S / 摘要 W 双列；时间加权；`partial/gap`                          | 需在 backend 搜索服务落地    |
| Fact Job                 | 3000 字窗口、内容 hash、batch key 幂等；写 drafts/batches                                                                            | 需在 backend worker 落地 |
| Persona / Consent / Echo | 角色卡、授权、回响                                                                                                                 | 已有，不动                |
| Qdrant + BGE-M3          | dense/sparse 真身                                                                                                           | 已有，保留                |
| PostgreSQL               | B5 ledger、旧 `memories`、checkpoint                                                                                         | 已有                   |

> **边界铁律**
>
> ：agent 不直连 Qdrant、COS、canonical 表；所有记忆读写与召回都经 backend 契约。旧 
>
> `memories`
>
>  表只作为迁移期旧数据，不作为目标写模型。



***

## 4. 写入链：6 个记忆工具怎么改

### 4.1 工具分流



| 工具                      | 目标路径                                     | 说明                                                         |
| ----------------------- | ---------------------------------------- | ---------------------------------------------------------- |
| `save_memory`           | `POST /api/v1/memory/agent`              | 生成稳定 `entry_id`；必带 evidence；写 `valid_from` / `recorded_at` |
| `update_memory_summary` | `POST /api/v1/memory/agent`              | 更新同一 `entry_id` 的 summary；不新增重复行                           |
| `delete_memory`         | `DELETE /api/v1/memory/agent/{entry_id}` | 软删除 / `valid_to` 关闭；保留替代链                                  |
| `get_recent_memories`   | `GET /api/v1/memory/agent`               | 走 canonical read model；不再查旧 `memories`                     |
| `get_memory_stats`      | `GET /api/v1/memory/agent`               | 统计来自 canonical read model；不再查旧表                            |
| `search_memories`       | `POST /api/v1/search/agent`              | 走 backend Recall Kernel；不再做本地 `ilike` 主路径                  |

### 4.2 canonical 写入不变量



1. **propose 不直接 confirmed**：先写 `memory_drafts` / 批次，状态为 draft。

2. **整批校验**：先 validate 整批，任一条失败整批不落盘。

3. **快照 + 回滚**：commit 前快照；写入失败恢复快照；不留下半批。

4. **change log 由应用写**：模型不写审计日志；应用在 commit 时写 `memory_change_log`。

5. **证据必填**：每条 entry 必须有 `evidence`；缺失直接 rejected。

6. **双时间**：`valid_from`（事实生效）与 `recorded_at`（记录时间）分开；不混成一个 `created_at`。

7. **更正优先**：用户明确修正永久优先；旧条目 `valid_to` 关闭并留 `superseded_by` 替代链。

8. **幂等**：`entry_id` / `batch_hash` / 内容 hash 保证跨进程重试收敛，不追加重复行。

### 4.3 ID 类型决策（必须显式拍板）

旧工具是 `memory_id: int`，canonical 是 `entry_id: str`（`m_<12hex>`）。目标设计建议：



* **工具名不变**；

* `save_memory` 返回 `entry_id: str`；

* `update_memory_summary` / `delete_memory` 参数改为 `entry_id: str`；

* 旧整数 ID 不再作为跨进程主键；迁移期如需兼容，只能在 adapter 内做映射，不能把两套 ID 混进模型上下文。

这是一处 **tool schema 变化**，不是「接口完全不变」；必须在接线批次单独验证 LLM 能正确填 string。



***

## 5. 召回链：backend Recall Kernel

### 5.1 输入

`POST /api/v1/search/agent` 接收：



* `q`：主查询；

* `alternates`：≤6 个改写，每个单独投票；

* `time_from` / `time_to` / `event_from` / `event_to` / `as_of`；

* `layers`：narrative /fact\_claim 等；

* `limit`。

### 5.2 通道



| 通道      | 实现                      | 作用                   |
| ------- | ----------------------- | -------------------- |
| dense   | Qdrant + BGE-M3         | 语义召回                 |
| sparse  | Qdrant + BGE-M3         | 词项 / 实体召回            |
| keyword | PostgreSQL（精确词 / 事实）    | 精确补充，不替代向量           |
| ledger  | B5 canonical read model | 有 evidence 的记忆条目     |
| time    | 时间参数                    | **只加权 / 投票，不直接过滤候选** |

### 5.3 排序不变量



1. **RRF k=60**；每个 alternate 是独立一票，不合并成一个查询。

2. **双列分开**：原文列 `S1..`、摘要列 `W1..` 分开排序、分开截断；不混成一个分数。

3. **时间只加权**：问「三月」不应把一月的事实直接过滤掉；时间窗口参与投票 / 重排。

4. **空结果三态**：`grounded` / `partial` / `empty`；只有原文列确实查过才允许报 `empty`。

5. **通道失败显式**：dense/sparse/keyword 任一挂 → `partial` + gap code，不伪装成「没记录」。

6. **溯源**：每条命中带 `evidence_id`、channel、原文片段；模型回答能回指。

> 现状提醒：
>
> `backend/app/ports/search.py`
>
>  把 
>
> `time_from/time_to`
>
>  注释为 payload filter（非召回路）；
>
> `backend/app/domain/search/pg_fallback.py`
>
>  与 
>
> `rewrite.py`
>
>  仍有 
>
> `WHERE taken_at`
>
>  硬过滤。目标态必须改这条 backend 契约，不能只在 agent 侧加权重。



***

## 6. 后台 Fact Job



* 运行位置：backend worker /queue，不在聊天请求路径。

* 输入：person + day + 3000 字窗口。

* 幂等：内容 hash + `batch_hash`（确定性）；同一输入重跑是 no-op，不产生双份。

* 输出：`memory_drafts` / `memory_batches` / 待 commit 的 proposals；不直接改聊天上下文。

* 失败：窗口失败留 gap，下次重试；不静默丢。

* 禁止：把 `runAgentTask` 搬成聊天 loop；把 Fact Job 做成第二个 Orchestrator。



***

## 7. 明确不做



* 不恢复五角色 harness（Orchestrator + Muse/Librarian/Provenance/Sculptor/Serendipity）。

* 不把 `runAgentTask` 当聊天 loop；不移植 Linger 的 `run-loop.ts`。

* 不引入 Lingqu；不引入第二套模型网关。

* 不新增 B5 六表；只启用已有迁移。

* 不往旧 `memories` 表加 `evidence` / `valid_from` / `valid_to` / `recorded_at`。

* 不让 agent 直连 canonical 表、Qdrant 或 COS。

* 不为了「兼容旧 harness」保留两套编排。

* 不把 LoCoMo 95% 当作已证收益。



***

## 8. 迁移与验收

### 8.1 分阶段



| 阶段      | 内容                                 | 完成判据                                             |
| ------- | ---------------------------------- | ------------------------------------------------ |
| P0 清理   | 删除旧架构文档 / 旧图；旧 harness 的 `D` 单独提交  | `docs/` 无旧架构入口；`git status` 不再把旧 harness 当「当前代码」 |
| P1 写入接线 | 6 个记忆工具中 3 写 + 2 读改走 Memory API    | `save/update/delete` 不直连旧表；entry 带 evidence；整批回滚 |
| P2 召回接线 | `search_memories` 改走 Search Kernel | 时间只加权；双列；`partial/gap`；原文列查过才 `empty`            |
| P3 后台加工 | Fact Job 接 backend worker          | 重跑幂等；batch hash 稳定；失败留 gap                       |
| P4 迁移收口 | 旧 `memories` 数据投影 / 回填 / 切换点       | 由用户拍板；未拍板前旧表只读暂留                                 |

### 8.2 DoD



* 12 个工具名和数量不变；6 个记忆工具走 backend，6 个不动（收藏 5 + 抓取 1）。

* `save_memory` 写入的每条 canonical entry 都有 `evidence`、`valid_from`、`recorded_at`。

* 用户修正优先；旧条目关闭并留替代链。

* `search_memories` 在时间范围外仍能召回相关旧事实；失败返回 `partial`，不静默空。

* `get_recent_memories` / `get_memory_stats` 不再读旧 `memories`。

* Fact Job 重跑不产生双份。

* 全量门禁通过；不靠「只跑定向测试」宣称完成。

### 8.3 仍未拍板



1. 旧 `memories` 与 B5 的迁移期关系：并存 / 投影 / 回填 / 切换点。

2. `get_recent_memories` / `get_memory_stats` 的 canonical read model 契约（当前 `GET /api/v1/memory/agent` 是 narrative snapshot，不是 stats 端点）。

3. `memory_id: int → entry_id: str` 的 tool schema 变更是否接受。

4. 旧 harness 四层折叠成两层的做法是否沿用（`PREFERENCE` / `ASSET` → `narrative`）。

5. 旧 harness 的 `digest` 无 evidence、`pg_memory` 未联调、`test_linger_parity` 空验证等弱点是否在接线批次一并修。



***

## 9. 机制来源与取回方式

机制语义来自 **Hindsight 记忆内核 + Linger 的 RRF / 证据打包**；实现上，HEAD 的旧 harness 已经做过一遍，不需要从零照 Linger 重写：



| 机制                                       | HEAD 旧 harness 文件                                     | 取回方式                            |
| ---------------------------------------- | ----------------------------------------------------- | ------------------------------- |
| propose /validate/commit、快照回滚、change log | `agent/src/memory/ledger.py`                          | `git show HEAD:...` 取回机制，不恢复五角色 |
| 批次幂等、3000 字窗口                            | `agent/src/jobs/nightly.py`                           | 取回 batch hash 逻辑                |
| RRF k=60、alternates、双列、partial           | `agent/src/agents/librarian.py`                       | 取回排序不变量                         |
| 四层 / 双时间 / 修正优先                          | `agent/src/agents/sculptor.py`、`harness/contracts.py` | 取回领域规则                          |
| backend canonical 适配                     | `agent/src/adapters/backend_memory.py`                | 取回 API 调用方式，改接当前 backend 端点     |

**取回的是机制，不是编排。** 不恢复 `harness/orchestrator.py`、五角色、V3 API / 端口 / 提示词 / 测试。

旧 harness 的已知弱点（取回时不要照抄）：



* `pg_memory.py` 未联调；

* 四层被 `backend_memory.py` 折叠成两层；

* `digest` 不带 `evidence_id`；

* 时间仍是硬过滤；

* `test_linger_parity.py` 用 `FakeSearch` 忽略日期，属于空验证。



***

## 10. 文件与产物



| 路径                                                                    | 作用                                                                   |
| --------------------------------------------------------------------- | -------------------------------------------------------------------- |
| `docs/harness/目标Harness设计_v1.md`                                      | 本文，唯一目标口径                                                            |
| `docs/harness/assets/目标Harness对比.png` / `.svg`                        | 新旧边界对比图（修正版）                                                         |
| `docs/harness/tools/gen_目标Harness对比.py`                               | 对比图生成脚本                                                              |
| `agent/src/agents/agent.py`                                           | 当前唯一聊天主链                                                             |
| `agent/src/tools/memory_tools.py`                                     | 6 个记忆工具；目标改接线                                                        |
| `agent/src/tools/url_fetch_tools.py`                                  | 收藏 5 + 抓取 1（分布在 memory\_tools/url\_fetch\_tools）；目标不动                |
| `backend/app/api/agent_profile.py`                                    | `POST /api/v1/memory/agent`；`DELETE /api/v1/memory/agent/{entry_id}` |
| `backend/app/api/memory.py`                                           | `GET /api/v1/memory/agent`                                           |
| `backend/app/domain/memory/`                                          | B5 read/write 领域实现                                                   |
| `backend/migrations/versions/f6a7b8c9d0e1_b5_memory_ledger.py`        | B5 六表（已存在）                                                           |
| `backend/migrations/versions/a4b5c6d7e8f9_add_agent_memory_tables.py` | 旧 `memories` 表                                                       |
| `backend/app/ports/search.py`                                         | 搜索契约；`time_from/to` 当前是 payload filter                               |
| `agent/vendor/linger-upstream/`                                       | Linger 完整源码；只读参考，不是运行时依赖                                             |

## 11. 旧文档清理说明

本次已删除旧的五角色 / Agent-v3 / 架构总图 / 架构扩展 / 旧架构图产物。Git 历史仍可通过 `git log --diff-filter=D -- <路径>` 回看。历史台账（`docs/决策台账.md`、`docs/lessons.md`、`progress.md`）保留为历史记录，不再作为当前架构入口。

**判断当前 harness 只认三处：**



1. 本文件；

2. `git status --short`（旧 harness 是否仍为 `D`）；

3. `agent/src/main.py` 与 `agent/src/agents/agent.py` 的真实 import 链。

不要再用「五角色」「Lingqu 当前运行时」「13 工具」「B5 新增表」「runAgentTask 主 loop」这些旧说法做设计前提。