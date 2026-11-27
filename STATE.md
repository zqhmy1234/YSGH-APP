# STATE — 忆述光华 · 当前状态（唯一来源）

> **规则**：本文件只回答「现在我们到哪了」。流水账进 `progress.md`，决策进 `docs/决策台账.md`，目标 harness 只看 `docs/harness/目标Harness设计_v2.md`。
> 历史长文不再堆在这里；需要考古用 `git log` 与 `progress.md`。

**最后更新**：2026-11-25
**分支**：`develop` ｜ **HEAD**：`38d263e`（以 `git rev-parse HEAD` 为准）
**工作树**：有未提交的 harness 删除与恢复改动；判断当前代码以 `git status --short` 为准，不要只看 HEAD。

---

## 正在做什么

**Harness 重置收口（2026-11-25）**：已删除旧的五角色 / Agent-v3 / 架构总图 / 架构扩展 / 旧架构图产物；已建立唯一目标口径：

- `docs/harness/目标Harness设计_v2.md`（唯一目标口径；§7 = backend 业务域 B1–B9 与 Agent harness 的连接对应）
- `docs/harness/开发计划_多Agent协作.md`（执行层：P0–P6、35 条 WBS、4 开发 Agent + 4 审判 Agent 分工与门禁）
- `docs/harness/assets/目标Harness架构_v2.svg`

**目标不是“换 Agent”，是换记忆记账与召回边界：**

- 聊天主链是 `agent/src/main.py → chat_service.py → agents/agent.py` 的 LangGraph `create_agent`；
- 仍是 **12 个工具**（记忆 6 + 收藏 5 + 抓取 1）；
- 模型出口统一走 Lingqu（`AGENT_LLM_BACKEND=lingqu`），`llm_provider.py` 保留为 `direct` 备用通道；
- 6 个记忆工具改为经 backend 的 `POST/GET/DELETE /api/v1/memory/agent` 与 `/api/v1/search/agent`；
- 写入落已存在的 canonical 记忆账本（`f6a7b8c9d0e1`），不再往旧 `memories` 表加字段；
- 召回在 backend（Qdrant + BGE-M3 + PG keyword + ledger），RRF k=60、双列、时间加权、`partial/gap`。

---

## 当前事实（容易读错的点）

| 项 | 事实 |
|---|---|
| 唯一入口 | `agent/src/main.py` → `chat_service.py` |
| 唯一主链 | `agents/agent.py` 的 LangGraph `create_agent` |
| 工具数 | **12**，不是 13；`export_knowledge_collections` 已摘除 |
| 记忆读写现状 | `save/update/delete/recent/stats` 直连旧 `memories` 表；`search` 先本地 `ilike`，再合并 backend RAG |
| 旧 `memories` 表 | 迁移 `a4b5c6d7e8f9`；**无 evidence / valid_from / valid_to / recorded_at** |
| canonical 记忆账本 | 迁移 `f6a7b8c9d0e1` **已存在**；六表齐全；待接线到记忆工具 |
| 记忆账本 API | `POST/GET/DELETE /api/v1/memory/agent` 已有；待接线 |
| 旧五角色 harness | **工作树已 D、未暂存未提交；HEAD `38d263e` 里仍在** |
| Lingqu | 待接线；模块在 HEAD，工作树 D |
| Linger | `agent/vendor/linger-upstream/` 只读参考；不是运行时依赖 |

> **工作树删除 ≠ 仓库删除。** 在旧 harness 的 `D` 提交前，按 HEAD checkout 会把它复活；新会话不要把它当当前代码。

---

## 下一步

1. **单独提交旧 harness 删除**：把工作树里的五角色/harness/V3 删除落成一个清晰 commit；否则 HEAD 会继续把它们当“可恢复的当前实现”。
2. **拍板 tool schema**：canonical `entry_id` 是 `m_<12hex>` 字符串，旧工具是 `memory_id: int`；决定 `save/update/delete` 是否改 string。不能既说“接口完全不变”又写 canonical。
3. **接线 P1**：`save_memory` / `update_memory_summary` / `delete_memory` 走 Memory API；`get_recent_memories` / `get_memory_stats` 走 canonical read model；`search_memories` 走 Search API。
4. **接线 P2**：backend Recall Kernel 去时间硬过滤，补 RRF/alternates/双列/`partial/gap`。
5. **接线 P3**：backend worker 落 Fact Job，3000 字窗口 + 内容 hash + batch hash 幂等。
6. **拍板 P4**：旧 `memories` 与 canonical 记忆账本的迁移期关系（并存 / 投影 / 回填 / 切换点）。

---

## 阻塞与未决

- 旧 `memories` 迁移期：投影、回填、切换点未拍板。
- canonical read model 的 `recent/stats` 契约未定；当前 `GET /api/v1/memory/agent` 是 narrative snapshot，不是 stats 端点。
- `memory_id: int → entry_id: str` 的 tool schema 变更未拍板。
- 旧 harness 四层折叠成两层（`PREFERENCE` / `ASSET` → `narrative`）是否沿用未拍板。
- 旧 harness 的 `pg_memory` 未联调、`digest` 无 evidence、`test_linger_parity` 空验证等弱点未修。
- 全量门禁与真机未在本轮重跑；任何“已完成”必须重新跑证据，不能引用旧报告。

---

## 已删除的旧文档/产物

已删除：`docs/agent-v3/`、`docs/架构图/`、`docs/架构总图_定稿.md`、`docs/架构扩展_*`、`docs/架构重构总计划_v3_20261123.md`、`docs/background-index.md`、`docs/legacy-retirement.md`、旧的 canonical 记忆账本与角色卡设计、任务卡。

Git 历史仍可回看：`git log --diff-filter=D -- <路径>`。历史台账（`docs/决策台账.md`、`docs/lessons.md`、`progress.md`）保留为历史，不再作为当前架构入口。

---

## 判断当前 harness 的三处入口

1. `docs/harness/目标Harness设计_v2.md`（目标口径）；
2. `git status --short`（旧 harness 是否仍为 `D`）；
3. `agent/src/main.py` + `agent/src/agents/agent.py` 的真实 import 链。

不要再用「五角色」「Lingqu 当前运行时」「13 工具」「runAgentTask 主 loop」做设计前提。
编号口径：v2 §7 的 B1–B9 指 backend 业务域（B5=记忆、B7=有人味），不是 2026-08 深度设计 01–05e；详见 v2 §7。
