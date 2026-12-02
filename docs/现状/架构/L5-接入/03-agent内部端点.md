# agent 内部端点：一条能以任意用户身份行事的通道

> **验证时间** 2026-12-01 ｜ **代码** `api/deps.py:161`

## 它做到什么

让 agent 进程以“某个用户”的身份读写数据，但不给它数据库凭据。

## 内部架构：4 个实体

| 实体 | 职责 | 位置 |
|---|---|---|
| `X-Agent-Token` | 入站共享密钥 | `deps.py:131` |
| `X-On-Behalf-Of` | 代执行的用户 id | `:132` |
| `agent_service_user` | 校验 + 解析 + 审计 | `:161` |
| OBO 审计 | 指纹 / user_id / 时间 / 路径 / request_id | `:143` |

## 内部运转步骤

```
① 读入站 token（agent_service_token_inbound）
     两把都空 → 503（fail-closed，绝不本地放行）
② secrets.compare_digest 比对（恒定时间）
③ 读 X-On-Behalf-Of → 查用户
     不存在 / 已冻结 → 401 / 403
④ 留 OBO 审计（token 指纹，不落明文）
⑤ 返回 User，后续按该用户权限执行
```

## 机制一：入站与出站密钥分开

`agent_service_token` 是 backend→agent 的**出站**密钥；这里是 agent→backend 的**入站**面，优先读 `agent_service_token_inbound`，未配置才回退旧密钥（启动日志 WARN）。

方向隔离的意义：一边泄露不等于两边都失守。

## 机制二：三个安全决定

1. **fail-closed**：密钥为空 → 503，不本地放行
2. **恒定时间比较**：不留时序侧信道
3. **代执行必审计**：指纹 + 用户 + 路径 + request_id

## 机制三：刻意收窄暴露面

只挂在服务间端点（`include_in_schema=False`，不入 OpenAPI），**不挂全局依赖**。

原因写在注释里：*“这条通道能以任意用户身份行事，暴露面必须最小”*。

## 一个已知的安全前提

`X-On-Behalf-Of` 是**明文头**。拿到入站 token 的调用方可以填任意 user_id。

所以入站 token 的保管等于“所有用户的数据”。

## 业界对照

| 做法 | 常见实现 | 我们 |
|---|---|---|
| 服务间鉴权 | 共享密钥 / mTLS | 共享密钥（入/出分离） |
| 代执行 | OAuth on-behalf-of | 明文头 + 审计 |
| 失败 | 放行 | fail-closed |

## 缺陷

1. **明文 OBO 头**：token 泄露 = 全量越权。
2. **无令牌轮换机制说明**：多久换一次、怎么换，代码里没写。
3. **审计只到“谁代谁”，不到“做了什么”**：具体操作要看业务日志。
