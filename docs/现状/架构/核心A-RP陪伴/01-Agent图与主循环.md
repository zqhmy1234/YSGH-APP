# Agent 图与主循环

> **读者** 工程师　｜　**覆盖** agent 进程的入口与一次生成　｜　**验证时间** 2026-11-30
> **复验** `grep -n "def chat\|def chat_stream\|create_agent" agent/src/chat_service.py agent/src/agents/agent.py`

## 一句话

agent 是一个**单图单循环**的服务：收一句话 → 跑 LangGraph → 调工具 → 出文本。它没有多角色编排，也不存业务数据。

## 两个入口

| 入口 | 位置 | 用途 |
|---|---|---|
| `chat()` | `chat_service.py:599` | 一次性返回 |
| `chat_stream()` | `:728` | SSE 流式 |

流式那条有个关键实现：**用工作线程 + 队列**，不是直接在生成器里迭代（`:758-781` 有解释）。原因是客户端断连时生成器会被取消，回复就丢了；用线程跑完再把结果写回队列，才能“断连不丢回复”。

## 一次生成经历什么

```
chat() → run_agent() → run_agent_with_validation()
                          ├─ 建图（create_agent + checkpointer，agent.py:327/388）
                          ├─ 跑一轮
                          ├─ 输出校验（格式/分类/边界/语言/共情/措辞）
                          └─ 不合格 → 只改写这句话（不重跑工具链）
```

`checkpointer=get_memory_saver()`：多轮上下文落在 Postgres，`thread_id` 决定跟哪段历史拼接。

## 工具与技能

- **16 个工具**：`agent/src/tools/*.py`，`@tool` 装饰器共 16 处
- **5 个技能**：`agent/src/skills/` — record-memory / review-memory / revise-memory / manage-collection / record-person

技能不是代码，是给模型看的操作说明；工具才是真动作。**技能写错 → 模型选错工具**，这是触发率问题的根源。

## 三条边界

1. 不持凭据（不连 Qdrant、不拿对象存储 key）
2. 只出提案，写库回 backend `/api/v1/memory/agent`
3. 危机与红线不进模型，留在 backend 短路

## 哪里脆

1. **校验失败曾经整轮重跑**：会把 `save_memory` 重放一遍，一轮 21 秒。2026-11-30 已改成“只改写这句话”。
2. **checkpointer 表膨胀**：每轮都写，跟业务库同库，备份会变慢。
3. **流式的线程不可强杀**：客户端断开后线程仍跑完，属于用资源换“不丢回复”。
