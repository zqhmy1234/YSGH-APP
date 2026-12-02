# search_memories：四路降级，每个降级都要说清

> **验证时间** 2026-12-01 ｜ **代码** `agent/src/tools/memory_tools.py:965`

## 它做到什么

模型按语义找回记忆。主路径一定走后端召回内核，**本地模糊匹配只在后端不可用时兜底**。

## 内部架构：5 个实体

| 实体 | 职责 | 位置 |
|---|---|---|
| 工具壳 | 参数校验、limit 收敛 | `:965` |
| 后端客户端 | `POST /api/v1/search/agent` | 工具内 |
| `_clamp_limit` | 限制返回条数 | 工具内 |
| `_degraded_search` | 本地兜底（分类/情绪/主题过滤） | 工具内 |
| 结果组装 | status + degraded + 条数 | 工具内 |

## 内部运转步骤

```
① 收敛参数：limit、category、mood、topics
② 调后端 /search/agent
     ├ 成功 → 读 status（grounded / partial / empty）
     └ 失败 → 按原因走降级，四选一
③ 降级：_degraded_search(...) + degraded=true + 原因
④ 组装 JSON：status、degraded、结果条数（降级原因写在 degraded 旁边）
```

## 机制一：三个降级原因，不是笼统“失败”

| 原因码 | 什么情况 |
|---|---|
| `search_api_disabled` | 开关关了 |
| `backend_not_configured` | 后端地址没配 |
| `backend_<kind>` | 后端报错（超时/5xx 等） |

每个原因都写进返回，模型据此决定怎么跟用户说。

## 机制二：degraded 要传给用户

工具描述明确：*“degraded=true 表示走的是本地降级，结果可能不全，要跟用户说清”*。

不传会怎样：模型把“本地粗略过滤”当成“搜索全库”，说“我记得没有这件事”——用户被误导。

## 机制三：三态而不是“有/没有”

| status | 含义 |
|---|---|
| `grounded` | 有依据的命中 |
| `partial` | 部分命中（比如只命中一层） |
| `empty` | 确实没有 |

`empty` 才能说“没记到”；`degraded` 时不能说。

## 业界对照

| 做法 | 常见实现 | 我们 |
|---|---|---|
| 检索失败 | 报错/返回空 | 降级 + 标记原因 |
| 结果状态 | 数组 | 三态 + degraded |
| agent 直连库 | 常见 | **禁止**，只走 HTTP |

## 缺陷

1. **本地降级是“假搜索”**：只按分类/情绪/主题过滤，不是语义匹配。
2. **降级无遥测**：后端挂了很久，只有每次调用时的 `degraded` 标记。
3. **limit 上限未在描述里给出**：模型不知道最多能要几条。
