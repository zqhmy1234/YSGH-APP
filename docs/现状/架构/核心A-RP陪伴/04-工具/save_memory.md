# save_memory：内部有 8 个实体，靠三个机制守住“不重、不编、不丢”

> **验证时间** 2026-12-01　｜　**代码** `agent/src/tools/memory_tools.py:765` 起、`backend/app/domain/memory/ledger.py`

## 它做到什么

模型把一句“值得记的话”写进账本。三个要求：**同一句不写两遍**、**没有真实来源就不写**、**写没写成要说清**。

## 内部架构：8 个实体

| # | 实体 | 职责 | 位置 |
|---|---|---|---|
| 1 | 工具壳 `save_memory` | 收参数、校验必填、把结果包成 JSON | `memory_tools.py:765` |
| 2 | 证据解析 `_message_id()` | 从请求上下文取真实消息锚点 | `:196` |
| 3 | 幂等键 `_entry_id_for()` | 由 用户+消息+正文前缀 算 `m_<12hex>` | `:186` |
| 4 | 预检去重 | 查已有记录，命中就提前返回 | 工具内 |
| 5 | HTTP 客户端 | 带 `operation_id` 打 backend | 工具内 |
| 6 | backend 写入端点 | 收提案、调账本 | `/api/v1/memory/agent` |
| 7 | 账本 `ledger` | 双写（旧表权威 + 新表影子/savepoint） | `domain/memory/ledger.py` |
| 8 | 回执组装 | 把状态翻成 JSON 给模型 | 工具内 |

## 内部运转步骤

```
① 校验：content 非空？空 → rejected(empty_content)，结束
② 取锚点：_message_id() 抛 PermissionError → rejected(missing_message_id)，结束
③ 算键：entry_id = sha256(user|message_id|norm(content)[:50])[:12]
④ 预检：查到 existing_id → idempotent，返回（不写）
⑤ 发包：POST /memory/agent，body 带 entry_id + operation_id="save:{entry_id}"
⑥ 账本：
     ├ 开 savepoint
     ├ 写旧表（权威，必须成功）
     └ 写新表（影子，失败只回滚这一段）
⑦ 回执：ok / idempotent / rejected / unavailable
⑧ 工具壳：拼 JSON（回显 category/mood/topics/people/location + related_memories）
```

## 机制一：幂等键三段拼

```python
entry_id = "m_" + sha256(f"{user_id}|{message_id}|{norm(content)[:50]}")[:12]
```

| 段 | 作用 |
|---|---|
| `user_id` | 跨用户不碰撞 |
| `message_id` | 同一条消息重试 → 同 id，收敛 |
| 正文前 50 字 | 同一条消息写两件事 → 不同 id，不误合并 |

三种结果：重试→幂等；一条消息写两件事→两条；不同消息说同一句→两条。

为什么不用纯内容哈希：那样“隔一周又说一次”会被判重复，丢记忆。
为什么是 50 字：太短会误合并，太长会让标点微调变成新记忆。

## 机制二：证据锚点不可由模型传

工具签名里**没有 ID 参数**（docstring 写死“evidence 由系统注入”）。锚点只能从后端注入的请求上下文取。

如果模型能传 `message_id`，它就能编一个——这就是“证据铁律”。

## 机制三：双写不对等

```
savepoint 内：写旧表（权威）→ 写新表（影子）
影子失败：只回滚新表，旧表保留，由后端回执字段体现（agent 侧不单独给状态）
```

过渡期不能让新表拖垮可用性。旧表是当下真相，新表是目标态。

## 内部状态机

```
        ┌─ rejected(empty_content)
输入 ───┼─ rejected(missing_message_id)
        ├─ idempotent(existing_id)
        ├─ unavailable(网络/后端 5xx)
        └─ ok(entry_id) ──┬─ 后端回执含 shadow 失败标记
                          └─ shadow_failed=false
```

## 业界对照

| 做法 | 谁用 | 我们的选择 |
|---|---|---|
| 幂等键 | Stripe / AWS | 用，但**派生**而非客户端生成 |
| 双写 + 影子表 | DB 迁移期 | 用，明确“旧表优先” |
| Outbox | 分布式事务 | 没用，写入同一事务内完成 |
| 内容相似去重 | 笔记类产品 | 没做，同一件事说两次算两条 |

## 缺陷

1. **前 50 字相同即判重**：同一条消息写两段“开头雷同”的事，第二段会丢。
2. **影子写失败无重试**：只记 `shadow_failed`，新表可能长期落后。
3. **工具描述没写 50 字规则**：模型不知道这个限制。
