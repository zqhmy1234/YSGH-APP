# Agent 工具集重构 · 产品本源推导草案（2026-11-27）

> 性质：**讨论稿，未定稿、未改代码**。用户明确：以「当初设计的 Agent 向用户承诺的功能」为界，**不是**整个 App 的功能，也不是当前 sp（sp 本身仍是待开发状态）。
> 真源：`agent/UPSTREAM.md` §二（上游13工具读码结论）+ `docs/决策台账.md` §4.12/§32 + `docs/harness/完整功能清单.md` 的「Agent 接线」列 + 当前 sp 调性（只读参考）。

## 〇、一句话结论

现有 14 工具是「上游 13 工具 - 语音 - 微信占位 + 人物2 + 导出摘除」的历史堆叠，**不是从产品定位推导出来的**。按产品本源重推，工具应分三层：**原子工具（少而稳）→ skill（多步骤编排）→ Agent 只暴露 skill + 必要原子工具**。

## 一、产品定位与调性（约束条件）

| 来源 | 内容 | 对工具集的约束 |
|---|---|---|
| README | 个人记忆整理与回顾 APP；自动整理照片/文字/语音碎片，AI 分类、四层事件聚合、描述性搜索、时间轴、去年今日回响 | 这些是 **App 能力**，多数不经 Agent 对话 |
| UPSTREAM §二 | 独立进程 + 后端反代；首接 App 客户端 AI 页；去 Coze 运行时；数据落我们 PG | Agent 是**对话侧记忆助理**，不是 App 控制器 |
| 决策台账 §32.1/32.2 | evidence 锚点用真实 message_id、禁止 LLM 自报；写入双主体（对话工具写"用户明确陈述"→confirmed，Fact Job 写"素材抽取"→draft） | 工具必须分「对话直写」与「后台抽取」两类 |
| 当前 sp 调性 | R1 只中文、R2 只做记忆与收藏、R3 拒答只一句、R4 不追问敏感、R5 不推断画像、R6 枚举封闭；要删改先问；不编造、不替用户决定 | 工具集要**小而可信**，宁可少给也不要给"必然失败"的工具 |
| §7.13 / §7.18 | 「对话式标注画像」是空头承诺；隐私开关零读取，已移除 | **画像类工具本期不做**（无产品授权口径） |

## 二、当初 Agent 向用户承诺的能力（真源清单）

从 UPSTREAM 的 13 工具反推，上游 Agent 对用户的承诺是：

| # | 承诺能力 | 上游工具 | 现状 |
|---|---|---|---|
| 1 | 存一条经历/想法/情绪/计划 | save_memory | ✅ 走 HTTP 后端 |
| 2 | 搜索记忆 | search_memories | ✅ |
| 3 | 取最近记忆 | get_recent_memories | ✅ |
| 4 | 看记忆统计 | get_memory_stats | ✅ |
| 5 | 改记忆摘要 | update_memory_summary | ✅ |
| 6 | 删记忆（软删可追回） | delete_memory | ✅ |
| 7 | 收藏外部内容（链接→正文→入库） | fetch_url_content + save_knowledge_collection | ⚠️ 走旧 LocalClient，零测试 |
| 8 | 搜收藏 | search_knowledge_collections | ⚠️ 同上 |
| 9 | 收藏统计 | get_knowledge_summary | ⚠️ 同上 |
| 10 | 永久删收藏 | delete_knowledge_collection | ⚠️ 同上 |
| 11 | 关联收藏与记忆 | link_memory_to_collection | ❌ 参数形状过时，sp 已写"做不到" |
| 12 | 导出收藏为可下载文件 | export_knowledge_collections | ❌ 已摘除（Coze 依赖不存在） |
| 13 | 语音转写 | voice_tools | ❌ 整体不需要（App 语音走后端） |
| 14 | 微信推送 | wechat_push_tools | ❌ 上游就是 8 行空占位 |

**后来新增**：`list_persons` / `record_person`（第25项，Agent 可读写入际关系）——这是**唯一一次从产品需求（而非上游交付包）长出来的工具**。

## 三、推导：Agent 应该有哪些工具

### 原则
1. **承诺即能力**：sp 说做不到的，要么补工具、要么砍承诺——不能长期挂着"残缺工具 + prompt 绕开"
2. **App 能力 ≠ Agent 工具**：批量导入/事件聚合/时间轴/回响调度在 backend 和端侧，不放进对话工具
3. **原子工具少而稳**：一个工具一件事，参数形状固定、可测试
4. **多步骤编排交给 skill**：复述确认、访谈冷启动、导出这类跨多工具的流程，用 Anthropic Agent Skills 做渐进披露，不塞进 sp

### 推导出的工具集（草案，待你拍板）

**A 层 · 核心原子工具（保留，走 HTTP 后端通道）**
- `save_memory` / `search_memories` / `get_recent_memories`
- `get_memory_stats` / `update_memory_summary` / `delete_memory`
- `list_persons` / `record_person`

**B 层 · 收藏域原子工具（现有，但要脱胎换骨）**
- `fetch_url_content` / `save_knowledge_collection` / `search_knowledge_collections`
- `get_knowledge_summary` / `delete_knowledge_collection`
- 缺口：全走旧 LocalClient 直连、零测试覆盖 → 应迁到 HTTP 后端通道（与 A 层一致）

**C 层 · 待重做/待定**
- `link_memory_to_collection`：修参数形状（int → `m_<12hex>`），或彻底下线并砍掉 sp 承诺
- `export_knowledge_collections`：接 COS presigned 恢复，或正式废弃（用户曾拍板"导出要完整含敏感项"，但那是 App 导出，不是 Agent 收藏导出）

**D 层 · 应包装成 skill 的（Anthropic Agent Skills 形式）**
- `skill:record-memory` — 存记忆的完整流程：判断分库 → 打标 → 复述 → 调 save_memory → 回执。**把当前 sp 里大段打标规则搬进 skill**
- `skill:revise-memory` — get_recent → save 新条目 → delete 旧条目带 superseded_by 的多步编排
- `skill:record-person` — 六维采集 + 复述确认 + 写库（当前写在 sp 的那段"记人"规则）
- `skill:manage-collection` — fetch → 分类 → save 收藏 → 关联记忆（含修好的 link）
- `skill:review-memory` — "我都存了什么"的概览（get_stats + get_recent 组合 + 三行内回复）

**E 层 · 明确不做（要有书面结论，不能挂着）**
- 语音转写工具（App 走后端，Agent 不需要）
- 微信推送工具（上游空占位，企微入口本轮不动）
- 画像标注工具（§7.13 空头承诺，隐私开关已移除，无产品授权口径）

## 四、待你拍板的问题

1. **B 层 5 个收藏工具是否统一迁 HTTP 后端通道**？（架构决策，工作量大但一次性解决"通道不一致 + 零测试"）
2. **C 层两个残缺工具**：修 / 废？各自给结论
3. **D 层 skill 范围**：上面 5 个都做，还是先做最重的 2 个（record-memory / record-person）？
4. **工具总数**：A 8 + B 5 + C 修2 + D skill 5 = **20 个入口**（含 skill），还是 skill 不计入工具数、只暴露 skill 给 Agent？
5. **sp 谁来写**：sp 是另一会话在改，我们这轮只交付工具与 skill；待两边合并时再统一 sp（避免打架）

## 五、证据边界

- 上游 13 工具清单、语音/微信工具的处置、去 Coze 决策：`agent/UPSTREAM.md` §二/§三/§四 —— **硬证据**
- 决策台账 §32 的 evidence 锚点/写入双主体 —— **用户拍板**
- §7.13/7.18 画像空头承诺 —— **审计结论**
- D 层 skill 划分、A/B/C/E 层归类、工具总数建议 —— **本稿设计判断，待用户拍板**
