# agent ↔ backend 内部调用：一条不能绕的路

> **读者** 工程师　｜　**覆盖** 两个进程之间的契约　｜　**验证时间** 2026-11-30
> **复验** `grep -n "X-Agent-Token\|X-On-Behalf-Of" backend/app/api/deps.py`

## 一句话

agent 能读能写记忆，但**只能通过 backend 的端点**，不直连数据库、不直连 Qdrant。这条边界是“只有一套真相”的前提。

## 三个端点（agent 只用这三个）

| 端点 | 干什么 | 谁调 |
|---|---|---|
| `POST /api/v1/memory/agent` | 写记忆、改记忆、删记忆 | 6 个记忆工具 |
| `GET /api/v1/memory/agent` | 读记忆、统计、近期 | 其余记忆工具 |
| `POST /api/v1/search/agent` | 召回 | `search_memories` |

收藏类工具走 `/api/v1/contents/agent/*`，同样是 HTTP，不直连表。

## 身份怎么传

两个头，缺一不可：

- `X-Agent-Token`：服务间令牌，证明“我是 agent”
- `X-On-Behalf-Of`：用户 id，证明“我在替谁做”

后端用 `agent_service_user` 依赖校验，然后按该用户权限执行。**不做 impersonation 的放行**。

## 哪里脆

1. **变量名不一致会静默失效**：agent 读 `AGENT_BACKEND_BASE_URL`，只配 `BACKEND_BASE_URL` 会回落 `127.0.0.1`，容器内指向自己 → 所有工具 `network` 失败，而模型只会说“服务连不上”。
2. **内部端点也是 HTTP**：网络抖动、超时都会发生，工具必须能把失败说清楚，不能吞。
3. **契约靠人守**：没有自动对拍时，backend 改字段、agent 还在发旧字段，只有真跑才暴露。
