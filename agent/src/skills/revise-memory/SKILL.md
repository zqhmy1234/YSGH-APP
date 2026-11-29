---
name: revise-memory
description: 用户说"记错了""其实是""改成"并指向以前记过的事时，写新条目并关掉旧条目
---

# 改一条旧记忆

## 做什么
三步：找到旧条目 → 写新条目 → 用 `superseded_by` 关掉旧条目。
**第 2 步没成功就不许进第 3 步**，否则新事实没写成、旧条目先被关掉，用户只剩一句假的"改好了"。

## 第 1 步：找旧条目

先用 `search_memories(query=用户给的线索)` 拿 `entry_id`。
只有用户指的是"最近几条里的"才用 `get_recent_memories`——**它后端固定最多 5 条**，
`days`/`limit` 只能减不能增，第 6 条以前的记忆它永远给不到。

找不到就如实说没找到，**不要凭印象编一个 `m_` 开头的 ID**。

## 第 2 步：写新条目

`save_memory(content=...)`，content 只写纠正后的事实，不复制旧条目的错误值。

**必须读返回值再决定下一步**：
- `status=ok` 且 `entry_id != 旧 ID` → 才进第 3 步；
- `status=idempotent` → 命中了已有条目（可能是近似去重，不一定就是新事实）。
  先比对返回的 `entry_id`：等于旧 ID 就**停**，说"这条还是原来那句，你换个说法我再记"；
- `status=rejected` / `unavailable` → **停**，说"这次没记上"，旧条目不动。

## 第 3 步：关掉旧条目

`delete_memory(entry_id=旧ID, superseded_by=新ID)`。
`delete_memory` 本来就是**软删**（回 `soft=true` + `valid_to`，记录保留可追溯），
不存在硬删路径；传 `superseded_by` 是为了留下替代链，不是"允许删除"的开关。

## 只改摘要的情况
用户只说"这条描述不对"，事实没变 → `update_memory_summary(entry_id, summary)`。
`summary` 超过 120 字会被截断，先精简。

## 一次只改一条
用户一次改了两件事，分两次走完整流程，不要合并成一条新记忆。

## 出错怎么说
一句"这次没改成"，不输出 `entry_id` 或字段名。旧条目还在就说还在，别说成"已经替换了"。
