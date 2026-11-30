---
name: revise-memory
description: 用户说"记错了""其实是""改成"并指向以前记过的事时，用 supersedes 一次写完新条目并关掉旧条目
---

# 改一条旧记忆

## 做什么

两步：找到旧条目 → 用 `save_memory(content=新事实, supersedes=旧ID)` 一次完成。
后端在**同一个事务**里写新条目并关闭旧条目（`valid_to` + `superseded_by`），
任一步失败整笔回滚——不会出现"新的写了一半""旧的关了新的没写"这种半截状态。
**不要再自己调 `delete_memory` 去关旧条目**：那是两次独立调用，中间失败就会留下两条并存。

## 第 1 步：找旧条目

用 `search_memories(query=用户给的线索)` 拿 `entry_id`。
用户说的是"最近几条里的"，可以先用 `get_recent_memories(days=..., limit=...)`
列出来让他指认——它最多能拿 100 条（后端按 `limit` 截取，`days` 是拿到后再过滤）。

找不到就如实说没找到，**不要凭印象编一个 `m_` 开头的 ID**。

## 第 2 步：写新条目并关闭旧条目

`save_memory(content=纠正后的事实, supersedes=第1步的 entry_id)`。
`content` 只写纠正后的正确说法，不复制旧条目的错误值。

**必须读返回值再决定怎么回复**：
- `status=ok` 且 `superseded=true` → 纠正完成，回一句"改过来了"即可；
- `status=ok` 但 `superseded=false` → 内容记上了但旧条目没关（例如后端没认出旧 id），
  如实说"新的记上了，旧的还没关掉"，不要声称已经替换；
- `status=idempotent` → 账本里已有同样内容，本次**没写新条目、旧条目也没关**。
  返回的 `entry_id` 等于旧 ID 就说"这条还是原来那句，你换个说法我再记"；
- `status=rejected` → **停**，看 `reason`：
  - `supersedes_not_found` / `supersedes_foreign_entry` / `supersedes_already_closed`
    / `invalid_supersedes` → 旧 ID 不可用，回到第 1 步重新找；
    不要换个 ID 硬试，也不要当成功回复；
  - 其它原因 → 说"这次没记上"，旧条目照旧不动；
- `status=unavailable` → 说"这次没记上，稍后再试"，旧条目不动。

## `delete_memory` 什么时候用

只在**用户明确要删掉这条记忆**时用（"把这条删了""不想留了"）。
它是软删除（回 `soft=true` + `valid_to`，行保留可追溯），不等于"纠正"。
纠正用第 2 步的 `supersedes`，不要用 `delete_memory` 收尾。

## 只改摘要的情况

用户只说"这条描述不对"，事实没变 → `update_memory_summary(entry_id, summary)`。
`summary` 超过 120 字会被截断，先精简。

## 一次只改一条

用户一次改了两件事，分两次走完整流程，不要合并成一条新记忆。

## 出错怎么说

任何一步失败都说"这次没记上，原来那条没动"，不要输出 `entry_id` 或字段名。
只有在真的拿到 `superseded=true` 时才能说"改好了"。
