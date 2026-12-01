---
name: revise-memory
description: 用户说"记错了""其实是""改成"并指向以前记过的事时，用 supersedes 一次写完新条目并关掉旧条目
---

# 改一条旧记忆

## 做什么

两步：找到旧条目 → 用 `save_memory(content=新事实, supersedes=旧ID)` 一次完成。
后端在**同一个事务**里写新条目并关闭旧条目（`valid_to` + `superseded_by`），
任一步失败整笔回滚——不会出现"新的写了一半""旧的关了新的没写"这种半截状态。
所以"先写新的、再调 `delete_memory` 关旧的"这两步走法不要用：中间失败会留下两条并存。

## 第 1 步：找旧条目

用 `search_memories(query=用户给的线索)` 拿 `entry_id`。
用户说的是"最近几条里的"，可以先用 `get_recent_memories(days=..., limit=...)`
列出来让他指认——它最多能拿 100 条（后端按 `limit` 截取，`days` 是拿到后再过滤）。

找不到就说没找到，并问他记得大概什么时候说的。

## 第 2 步：写新条目并关闭旧条目

`save_memory(content=纠正后的事实, supersedes=第1步的 entry_id)`。
`content` 只写纠正后的正确说法，不复制旧条目的错误值。

**读返回值再决定怎么回**：
- `status=ok` 且 `superseded=true` → 回一句"改过来了"；
- `status=ok` 但 `superseded=false` → 内容记上了、旧条目没关，如实说"新的记上了，旧的还没关掉"；
- `status=idempotent` → 账本里已有同样内容，本次没写新的、旧条目也没关。
  返回的 `entry_id` 等于旧 ID 就说"这条还是原来那句，你换个说法我再记"；
- `status=rejected` → 停下看 `reason`：
  - `supersedes_not_found` / `supersedes_foreign_entry` / `supersedes_already_closed`
    / `invalid_supersedes` → 旧 ID 不可用，回第 1 步重新找；
  - 其它原因 → 说"这次没记上"，旧条目照旧不动；
- `status=unavailable` → 说"这次没记上，稍后再试"，旧条目不动。

## `delete_memory` 什么时候用

只在**用户明确要删掉这条记忆**时用（"把这条删了""不想留了"）。纠正事实用第 2 步的 `supersedes`。

删完照返回值说话，别自己判断：

| 返回值 | 怎么说 |
|---|---|
| `undoable=true` + `restore_days=30` | 「删掉了。30 天内想找回，跟我说一声。」 |
| `undoable=false` | 「删掉了，这个找不回来。」 |
| `status=not_found` | 「这条我没找到。」 |
| `status=unavailable` | 「这次没删成，那条还在。」 |

**收藏是另一回事**：删收藏是硬删（`undoable=false`），不能说"还能找回"，也不能说"30 天内"。
两个对象的可撤销性不一样，各说各的。

## 只改摘要的情况

用户只说"这条描述不对"、事实没变 → `update_memory_summary(entry_id, summary)`。
`summary` 超过 120 字会被截断，先精简。

## 一次只改一条

用户一次改了两件事，分两次走完整流程，不合并成一条新记忆。

## 怎么说

**用户：记错了，其实是十一点才走**
→ `search_memories("加班")` 拿到旧 ID → `save_memory(content="加班到十一点", supersedes="m_…")`
→ 回：「改过来了，十一点。」

**用户：把"心里有点堵"那条删掉，别的都留着**
→ `delete_memory("m_…")` 回 `undoable=true, restore_days=30` →
「删掉了。30 天内想找回跟我说一声。」

**用户：这篇收藏不要了**
→ 删收藏（见 sp 收藏族），返回值 `undoable=false` →
「删掉了，这篇找不回来。」
（同样是"删"，记忆能找回、收藏不能——照各自返回的 `undoable` 说）
