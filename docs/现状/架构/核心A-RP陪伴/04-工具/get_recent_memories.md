# get_recent_memories：参数与源头现在对齐了（默认 5，最多 100）

> **验证时间** 2026-12-01（#46 修完）｜ **代码** `memory_tools.py:1073`、`api/memory.py:81`、`read_model.py:198`

## 它做到什么

按时间倒序取最近几天的记忆，只读叙事层。条数由 `limit` 决定：工具侧收敛到 `[1, 100]`，并**显式传给后端**——不再出现“要 20 条只给 5 条”。

## 内部架构：3 个实体

| 实体 | 职责 | 位置 |
|---|---|---|
| 工具壳 | `days` 收敛（0–3650）、`limit` 收敛（1–100） | `memory_tools.py:1073` |
| 后端端点 | `GET /memory/agent?limit=`，默认 5 | `api/memory.py:81` |
| 读模型 | `narrative_snapshot_rows(limit=)`，默认 `NARRATIVE_LIMIT=5` | `read_model.py:198` |

## 内部运转步骤

```
① days 截断到 [0, 3650]，limit 夹到 [1, 100]（默认 20）
② GET /memory/agent?limit=<want>（显式传，不依赖后端默认）
③ 后端 narrative_snapshot_rows(limit=want) 取数
④ 工具按 days 过滤后，再按 want 截断
⑤ 组装返回（count 是实际条数）
```

## 机制：为什么默认值仍是 5

后端 `limit` 的**默认值是 5**，不是 20。原因：不传 limit 的调用方是 `save_memory` 的判重预检和 `get_memory_stats`——那是“回看最近几条算重复”，把默认抬到 20 会让前缀判重的命中面变大，属于另一类行为变化（#46 不修这个）。

要更多条数，调用方必须显式传；agent 工具就是这么做的。

## 机制：注入快照与列表读取是两条链

- `read_snapshot()` 走 `NARRATIVE_LIMIT=5`，每轮注入 prompt 的 narrative 固定 5 条，**不随 limit 变**；
- `get_recent_memories` 走 `narrative_snapshot_rows(limit=)`，按需取。

分开的意义：用户可以要 100 条，但每轮上下文不会因此变长。

## 机制：unavailable 不等于“没有记忆”

工具描述：*“status=unavailable 表示服务没连上，不要据此说「你没有记忆」”*。

这是最容易犯的错：把“我取不到”说成“你没有”。

## 业界对照

| 做法 | 常见实现 | 我们 |
|---|---|---|
| 分页 | cursor | 无分页，但有上限参数（1–100） |
| 默认值 | 服务端定 | 5（历史口径），工具显式覆盖 |
| 不可用 | 抛错 | 返回 unavailable |

## 缺陷

1. **没有游标分页**：超过 100 条只能靠调大 `days` 分批，拿不到“下一页”。
2. **只读叙事层**：修正、资产、摘要都拿不到。
3. **100 条会撑上下文**：工具允许，但模型真的一次要 100 条时，token 成本由它自己承担——描述里已提示“按需取”。
