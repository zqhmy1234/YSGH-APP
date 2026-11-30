# revise-memory：两步改掉一条记忆，写新与关旧在一个事务里

> **验证时间** 2026-12-01（#55 改造后）｜ **代码** `skills/revise-memory/SKILL.md`、`save_memory(supersedes=)`

## 它教什么

用户说“记错了”，怎么安全地改：**一次调用同时写新行、关旧行**。

## 触发条件

> 用户说“记错了”“其实是”“改成”并指向以前记过的事时

## 内部结构：两步

```
第 1 步：search_memories(query=线索) → 拿旧 entry_id
第 2 步：save_memory(新内容, supersedes=旧 entry_id) → 写新 + 关旧，同进同退
```

`delete_memory` 不再参与纠正——它只用于“用户确实要删掉这条”。

## 机制一：为什么从三步改成两步

改之前是 `save_memory` → `delete_memory(superseded_by=新id)` 两次调用，**没有事务**：第 2 步成功、第 3 步失败，就变成“新的写了、旧的还活着”，用户看到两条互相矛盾的事实。

现在 `supersedes` 走进后端同一个 `begin_nested` 事务：写新行 + 给旧行打 `valid_to` + 写 `superseded_by` + 两条审计（`MemoryCorrection` / `MemoryChangeLog`），任一步失败整笔回滚。

## 机制二：旧 id 不合法就整笔拒绝

后端在写之前校验 `supersedes`，五种情况直接 `status=rejected`，**一行都不落库**：

| reason | 什么情况 |
|---|---|
| `invalid_supersedes` | 不是 `m_<12hex>` 形状 |
| `supersedes_self` | 指向自己 |
| `supersedes_not_found` | 这条不存在 |
| `supersedes_foreign_entry` | 不是本人的 |
| `supersedes_already_closed` | 已经关过了 |

工具层只做形状预检（省一次网络往返），真正的归属与状态判定在后端事务里做。

## 机制三：`supersedes` 进幂等键

批哈希把 `supersedes` 算进去了。否则“同一个新内容，第一次纠正 A、第二次纠正 B”会被当成重试，第二次拿着旧回执说成功，实际没改 B。

## 机制四：带纠正时放宽前缀判重

平时前缀近似判重防重复；但纠正场景里“新说法和旧说法很像”是正常的，所以带 `supersedes` 时只保留**完全相等**的判重，近似命中的放行给后端事务处理。

## 业界对照

| 做法 | 常见实现 | 我们 |
|---|---|---|
| 修改 | 直接覆盖 | 写新行 + 关旧行（保留可追溯） |
| 一致性 | 两次调用 / 分布式事务 | 单事务（savepoint） |
| 追溯 | 无 | `superseded_by` + 修正链 + change log |

## 缺陷

1. **agent 与 backend 要一起上线**：新 agent 只在 `supersedes` 非空时才发字段，普通保存对旧后端仍兼容；但“纠正”落到旧后端会 422。
2. **仍可能残留两条**：如果模型先写了新内容（无 supersedes）、再单独调 delete，还是两次调用——技能里已明确禁止这么用，但没有运行时强制。
