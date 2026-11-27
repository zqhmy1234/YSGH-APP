# 目标 Harness 设计 v2（正式主链 + Lingqu 模型网关 + canonical 记忆）

> 版本：2026-11-25
> 基线：`develop` @ `38d263e`
> 文档定位：本文是**目标口径**——现行 Agent 服务是什么、每部分对应哪个文件、本次接哪些线、接完怎么验收。实现状态以对应代码路径为准。

---

## 0. 一句话结论

现行主链是 `agent/src/main.py → agent/src/chat_service.py → agent/src/agents/agent.py` 的 LangGraph `create_agent`，带 12 个工具与 PostgreSQL checkpointer。本次设计做两件事：

1. **模型出口统一到 Lingqu**：Lingqu 是多 provider 模型网关（13 个 profile / 5 家 provider、统一凭证、按 purpose 路由、故障转移、遥测）。它通过一个 LangChain `BaseChatModel` 适配器成为 `create_agent` 的模型后端；`llm_provider.py` 保留为 `direct` 备用通道。
2. **记忆写入与召回统一到 backend**：6 个记忆工具从直连存量表改为经 backend 的 canonical 账本服务与 Recall Kernel。

其余 6 个工具（收藏 5 + 抓取 1）、工具循环、SSE、输出校验、无工具重试、悬空 `tool_call` 修复全部沿用现有实现，不改接口。

```
Backend /v1/chat
      │
      ▼
agent/src/main.py → chat_service.py           服务入口 / SSE / 限流 / 身份注入
      │
      ▼
agents/agent.py :: build_agent()               LangGraph create_agent，单例缓存
      │                     │
      │  model=              │  tools=[12]
      ▼                     ├── 记忆 6 ──→ backend Memory API ──→ canonical 记忆账本
LingquChatModel              ├── 收藏 5 ──→ 现有知识收藏实现（不动）
（BaseChatModel 适配器）      └── 抓取 1 ──→ 现有 fetch 实现（不动）
      │
      ▼
LingquGateway
  ├─ catalog（13 profiles / 5 providers）
  ├─ SecretResolver（统一 key + 单家覆盖）
  ├─ RoutingPolicy（purpose=chat + 故障转移链）
  ├─ LiteLLMEngine（唯一 import litellm 的位置）
  └─ Telemetry / probe / doctor
      │
      ▼
DashScope / DeepSeek / Kimi / MiniMax / GLM
```

**职责边界一句话**：agent 负责对话编排与工具调用；backend 负责账本、召回与权限；Lingqu 负责模型出口。三者之间只有契约，没有跨进程直连存储。

---

## 1. 系统事实

本章按"组件 → 代码位置 → 行为 → 接线影响"陈述，作为后续所有改动的基线。

### 1.1 服务入口与请求链

| 组件 | 代码位置 | 行为 |
| --- | --- | --- |
| 服务入口 | `agent/src/main.py` | `app_from_env()` 加载 `agent/.env`（进程环境优先），导入 `chat_service.app` 作为 ASGI app；模块级 `app` 供 `uvicorn main:app` 使用 |
| HTTP 面 | `agent/src/chat_service.py` | `ChatRequest` 只含 `user_id` / `message` / `thread_id`；后端反代时注入 `user_id`，做格式校验、按 `user_id` 限流、`thread_id` 归属校验、`new_context(method="chat", user_id=…, run_id=thread_id)`，再调用 `run_agent_stream` |
| 编排核心 | `agent/src/agents/agent.py` | `_prepare_run()` 统一处理 `user_id` fail-closed 守卫、agent 单例、thread_id 派生、`recursion_limit`（默认 10）、`heal_dangling_tool_calls()`；`run_agent()` 同步版、`run_agent_stream()` 流式版共用它 |
| 输出校验 | `agent/src/utils/output_validator.py` | `run_agent_with_validation` / `stream_agent_with_validation`；流式用 `agent.stream(..., stream_mode=["messages", "updates"])`，产出 `delta / tool / replace / final` 四类事件 |
| 对话状态 | `agent/src/storage/memory/memory_saver.py` | LangGraph checkpointer（PostgreSQL）；`AgentState` 把消息窗口裁到最近 40 条（20 轮） |

**接线影响**：Lingqu 接入点在 `build_agent()` 与 `build_agent_no_tools()` 的 `model=` 参数；HTTP 面、校验层、checkpointer 均不改。后端已在 `backend/app/api/chat.py:120,311` 发送 `persona` / `response_brief`，但 `ChatRequest`（`chat_service.py:107`）尚未声明这两个字段、`agents/agent.py` 也未消费——这是角色卡与回应说明改造的待补接线，见 §7。

### 1.2 工具集（12 个，单一真源）

`agent/src/agents/agent.py::_TOOL_LIST()` 是工具集唯一真源；`build_agent()` 与 `agent_runtime_summary()` 都从它取数，`/health` 与启动日志的工具数因此恒等于实际数量。

| 域 | 工具 | 实现位置 | 本次是否改接线 |
| --- | --- | --- | --- |
| 记忆 | `save_memory` | `agent/src/tools/memory_tools.py:781` | 改：写入走 backend |
| 记忆 | `search_memories` | `agent/src/tools/memory_tools.py:993` | 改：召回走 backend |
| 记忆 | `get_recent_memories` | `agent/src/tools/memory_tools.py:1124` | 改：读取走 canonical read model |
| 记忆 | `get_memory_stats` | `agent/src/tools/memory_tools.py:1183` | 改：统计走 canonical read model |
| 记忆 | `update_memory_summary` | `agent/src/tools/memory_tools.py:1247` | 改：同 entry_id 更新 |
| 记忆 | `delete_memory` | `agent/src/tools/memory_tools.py:1280` | 改：软删除 + 替代链 |
| 收藏 | `save_knowledge_collection` / `search_knowledge_collections` / `get_knowledge_summary` / `delete_knowledge_collection` / `link_memory_to_collection` | `memory_tools.py` + `agent/src/tools/url_fetch_tools.py` | 不动 |
| 抓取 | `fetch_url_content` | `agent/src/tools/url_fetch_tools.py` | 不动 |

### 1.3 模型接入现状

`agent/src/llm_provider.py` 是当前模型配置真源：

- `load_llm_settings()` 只读环境变量。`AGENT_LLM_API_KEY` 或 `DASHSCOPE_API_KEY` 二选一；`AGENT_LLM_BASE_URL` 显式指定时覆盖端点推导；默认模型 `qwen3.8-flash`，默认 `AGENT_ENABLE_THINKING=true`，`AGENT_LLM_TEMPERATURE=0.7`、`AGENT_LLM_MAX_TOKENS=2048`、`AGENT_LLM_TIMEOUT=120`。
- 百炼路径按 key 前缀推导端点（`sk-sp-` 走 token-plan 专属端点、`sk-ws-` 走 workspace host、`sk-` 走公共端点），`sk-ws-` 补 `X-DashScope-WorkSpace` header；推理开关是 `extra_body.enable_thinking`。
- 非 aliyuncs 端点判定为通用 OpenAI 兼容供应商（如 DeepSeek），跳过百炼专有参数，避免非标准字段引发 400。
- `build_chat_model()` 返回 `langchain_openai.ChatOpenAI`，按 `(settings, streaming)` 做 `lru_cache(maxsize=2)`，复用 httpx 连接池。`reset_llm_cache()` 清缓存。

`build_agent()` 与 `build_agent_no_tools()` 各调用一次 `build_chat_model()`，分别构造带 12 工具的 agent 与无工具重试 agent。

### 1.4 记忆读写与召回现状

| 操作 | 当前实现 | 数据落点 |
| --- | --- | --- |
| `save_memory` / `update_memory_summary` / `delete_memory` / `get_recent_memories` / `get_memory_stats` | 经 `agent/src/storage/database/local_client.py` 直连 PostgreSQL `memories` 表 | 迁移 `a4b5c6d7e8f9_add_agent_memory_tables.py`；该表没有 `evidence` / `valid_from` / `valid_to` / `recorded_at` |
| `search_memories` | 先本地 `ilike`，再合并 backend RAG | Qdrant + BGE-M3（向量）与 PostgreSQL（关键词） |

### 1.5 已就位的基础设施（接线即可用，无需新建）

| 设施 | 代码位置 | 说明 |
| --- | --- | --- |
| canonical 记忆账本 | 迁移 `backend/migrations/versions/f6a7b8c9d0e1_b5_memory_ledger.py` | 六表：`memory_entries` / `memory_fact_claims` / `memory_corrections` / `memory_batches` / `memory_change_log` / `memory_drafts` |
| 写入端点 | `backend/app/api/agent_profile.py:185` `POST /api/v1/memory/agent` | `MemoryWriteIn` 要求 `entry_id`（`m_<12hex>`）与 `evidence`；缺 evidence 写 `status="rejected"`；`entry_id` 已存在则幂等返回；成功写审计日志 |
| 删除端点 | `backend/app/api/agent_profile.py:243` `DELETE /api/v1/memory/agent/{entry_id}` | 按 `user_id` 校验归属后删除 |
| 读取端点 | `backend/app/api/memory.py:47` `GET /api/v1/memory/agent` | 返回 narrative snapshot |
| 搜索端点 | `backend/app/api/search.py:136` `POST /api/v1/search/agent`（`include_in_schema=False`） | 契约 `backend/app/ports/search.py::SearchQuery`；复用同一 `rag_search`，`time_from/time_to` 目前是 payload filter |
| 搜索实现 | `backend/app/domain/search/pg_fallback.py`、`backend/app/domain/search/rewrite.py` | 当前含 `WHERE taken_at` 时间硬过滤；Recall Kernel 落地时改为加权 |
| Qdrant / BGE-M3 | backend 既有组件 | dense / sparse 真身，保留 |
| Lingqu 模型目录 | `agent/config/lingqu-catalog.json` | 13 个 profile、5 家 provider，默认 `deepseek/deepseek-v4.1-flash`；随接线纳入版本管理 |
| LiteLLM 依赖 | `agent/pyproject.toml` | `litellm>=1.80,<2` 已声明，接入时为运行时依赖 |

---

## 2. 目标边界与职责划分

### 2.1 Agent 进程承担

- `chat_service.py` 的 HTTP 服务、SSE、限流、身份与 `thread_id` 校验。
- `agents/agent.py` 的 `create_agent` 工具循环、单例缓存、`handle_tool_errors` 中间件、无工具重试 agent、悬空 `tool_call` 修复。
- 12 个工具名与数量，以及收藏/抓取 6 个工具的现有实现。
- 模型调用：经 Lingqu `BaseChatModel` 适配器发起，直连通道仅在开关切换时启用。
- 角色卡 / persona 由后端按 user_id 从 `UserAIPersona` 快照加载并随请求注入（角色卡拍板 §30.4/30.6）；agent 内不重建卡，只把注入的 `persona` / `response_brief` 组装进 prompt。

### 2.2 Backend 进程承担

| 组件 | 职责 | 落点 / 状态 |
| --- | --- | --- |
| Memory API | `POST /api/v1/memory/agent`、`DELETE /api/v1/memory/agent/{entry_id}`、`GET /api/v1/memory/agent`；整批校验、幂等、审计 | 端点已存在；本次接工具 |
| canonical 记忆账本 | 六表；双时间、证据、修正链、批次幂等 | 迁移已存在；本次启用 |
| Recall Kernel | dense/sparse + keyword + ledger + time 多路，RRF 排序，双列，三态结果 | 本次在 backend 搜索服务落地 |
| Fact Job | 3000 字窗口、内容 hash、batch key 幂等；写 drafts / batches | 本次在 backend worker 落地 |
| Persona / Consent / Echo | 角色卡、授权、回响 | 已有，不动 |
| Qdrant + BGE-M3 / PostgreSQL | 向量真身、账本与 checkpoint | 已有，不动 |

### 2.3 边界铁律

1. agent 的所有记忆读写与召回都经 backend HTTP 契约；agent 进程内不出现 Qdrant client、COS client 或 canonical 表的 SQLAlchemy 模型。
2. 存量 `memories` 表只在迁移期提供只读兼容，不作为目标写模型，也不为其新增 `evidence` / 双时间字段。
3. 一条对话只经过一个模型网关出口。`create_agent` 与无工具重试 agent 使用同一个 `LingquChatModel` 构造路径，避免出现两套模型配置。
4. purpose 是路由与计费标签，不是编排层级；主链统一用 `chat`。

---

## 3. Lingqu 模型网关接入

本章说明 Lingqu 是什么、它和 LangGraph 之间的契约落差如何补、配置、降级与时序。

### 3.1 Lingqu 能力清单与代码落点

Lingqu（灵渠）的职责是**在 agent 与多家模型 API 之间提供唯一出口**。它是一套已写完整、有单元测试的模块，当前在工作树中处于待恢复状态（`git show develop:<path>` 可取回原文）。

| 能力 | 代码位置 | 具体行为 |
| --- | --- | --- |
| 模型目录 | `agent/src/adapters/lingqu/catalog.py` + `agent/config/lingqu-catalog.json` | 13 个 `ModelProfile`，覆盖 DeepSeek / Qwen / Kimi / MiniMax / GLM 五家；每个 profile 带 `litellm_model`、`base_url`、`base_url_fallback`、`context_window`、`max_output`、`capabilities`、`extra_body`、`source`、`verified_at`。加载时校验 provider 齐全、default 存在且为 DeepSeek、每行有 source 与 verified_at |
| 调用契约 | `agent/src/adapters/lingqu/contracts.py` | `ModelProfile` / `ModelRequest` / `ModelReply` / `Usage` / `Health` 均为 frozen pydantic 模型，`extra="forbid"`；provider SDK 类型不越出该模块 |
| 唯一引擎适配 | `agent/src/adapters/lingqu/engine.py` | 全模块唯一 `import litellm` 的位置。`LiteLLMEngine.complete()` 把 `ModelRequest` 翻成 litellm 参数（含 tools、tool_choice、按 Kimi 走 `max_completion_tokens`、gateway key 走 `openai/` 前缀），把响应翻回 `ModelReply`；`FakeEngine` 供无网络测试 |
| 凭证解析 | `agent/src/adapters/lingqu/credentials.py` | 两种形态：`COMPANY_LLM_API_KEY`（+ 可选 `COMPANY_LLM_BASE_URL`）统一 key，或 `LINGQU_<PROVIDER>_API_KEY` 单家覆盖；`base_url` 支持 `{workspace_id}` 模板；`Credential.__repr__` 脱敏，`fingerprint` 是 sha256 前 8 位，`redact()` 清理日志中的 key 形态 |
| 路由策略 | `agent/src/adapters/lingqu/router.py` | 显式选择：`LINGQU_PROFILE_<PURPOSE>` 指定 profile；故障转移：`LINGQU_FALLBACK_CHAIN`（默认 `qwen/qwen4-max,glm/glm-5.3`），`LINGQU_FALLBACK_ENABLED=0` 可关。转移只由 provider 失败触发，不由输入文本语义触发 |
| 错误归一化 | `agent/src/adapters/lingqu/errors.py` | 把 SDK 异常归为 auth / bad_request / rate_limit / timeout / context_overflow / content_filter / provider_down / provider_internal；只有 `retryable=True` 的类别触发 fallback；错误文本过 `redact()` |
| 网关门面 | `agent/src/adapters/lingqu/gateway.py` | `LingquGateway.complete(LLMRequest) -> LLMResponse` 遍历候选 profile：逐家解析凭证 → 调用 engine → 记录遥测 → 成功即返回；另提供 `probe()`（连通性 Health）、`doctor()`（凭证摘要）、`route()`、`set_active()`。工具调用场景下把 `max_tokens` 下限抬到 1024（推理模型会先消耗 hidden reasoning，256 时实测正文为 0） |
| 遥测 | `agent/src/adapters/lingqu/telemetry.py` | 进程内环形缓冲 500 条，字段只有 profile / purpose / status / latency / token 用量 / error_kind / fallback_index；不存 prompt、key 或消息正文 |
| 运维面 | `agent/src/adapters/lingqu/admin.py` / `cli.py` | `list` / `use` / `probe` / `doctor` / `catalog-check` / `routes`；HTTP 层只输出脱敏后的 fingerprint，`SelectionStore` 只持久化 profile id |
| 测试 | `agent/tests/agentv3/lingqu/` | `test_catalog.py` / `test_credentials.py` / `test_gateway.py` / `test_live.py`；`FakeEngine` 让 catalog/router/凭证逻辑脱离网络可测 |

**接入价值**：当前 `llm_provider.py` 只支持单一端点与单一模型。Lingqu 提供配置化的多供应商出口——换模型改 catalog 行或环境变量，不动代码；provider 故障时自动转移且留痕；统一凭证注入避免 key 散落；probe/doctor 让运维在发版前判定模型可用性。

### 3.2 契约落差：为什么不能把 gateway 直接塞给 `create_agent`

`create_agent(model=..., tools=..., checkpointer=...)` 要求 `model` 是 LangChain `BaseChatModel`：需要 `bind_tools()`、多轮 `BaseMessage` 序列、`_generate` / `_stream`、以及 `AIMessage.tool_calls` 结构。`output_validator` 还订阅 `stream_mode="messages"` 的 token 增量。

Lingqu 的 `LingquGateway.complete()` 接收 `LLMRequest(system, user, tool_schemas, max_chars, temperature)`，返回 `LLMResponse(text, tool_calls, finish)`——一次调用、两个字符串字段，没有完整消息数组，也没有 `bind_tools` 概念。

**接入方式**：加一层 `BaseChatModel` 适配器，把 LangGraph 的消息世界翻译成 Lingqu 的调用契约；同时给 Lingqu 契约补上必要字段。不替换 `create_agent`，不新增第二条工具循环。

### 3.3 adapters 目录恢复与 Lingqu 自持契约

`agent/src/adapters/lingqu/` 下 12 个文件当前在工作树中处于待恢复状态；恢复它们是接线第一步。恢复后做一处结构调整：

- `gateway.py` 目前从 `harness.contracts` 引入 `LLMRequest` / `LLMResponse` / `ToolCall`，从 `ports` 引入 `PortError` / `PortTimeout` / `PortUnavailable`。这两个包属于另一套编排层的共享契约。
- **接线决策：Lingqu 自持契约。** 在 `agent/src/adapters/lingqu/contracts.py` 内定义 `LLMRequest` / `LLMResponse` / `ToolCall`（或把已有 `ModelRequest` / `ModelReply` 扩展为唯一契约），在 `errors.py` 内定义 `PortError` 及其子类，删除 `gateway.py` 对 `harness` / `ports` 的 import。

理由：Lingqu 的上下游只依赖自己的 catalog / resolver / engine。自持契约后，接线不需要恢复另一套编排目录，也就能按 LangGraph 的需要自由扩展消息字段。

契约扩展清单（改 `lingqu/contracts.py`）：

| 字段 | 类型 | 用途 |
| --- | --- | --- |
| `purpose` | Literal 增加 `"chat"` | 主链统一用 `chat` 作为路由键；其余 purpose 供后台加工子进程使用 |
| `messages` | `tuple[dict, ...] = ()` | OpenAI 风格完整消息数组（role=system/user/assistant/tool，assistant 带 `tool_calls`，tool 带 `tool_call_id`）；engine 优先传它，缺省回落到 `[system, user]` |
| `tool_schemas` | `tuple[dict, ...]` | OpenAI function 格式的工具 schema，由适配器 `bind_tools()` 提供 |
| `max_tokens` | int | 取代 `max_chars` 作为令牌预算；`gateway.complete()` 的"带工具下限 1024、上限 4096"规则保留 |
| `extra_body` | dict | 透传 provider 专有参数（如百炼 `enable_thinking`） |

`engine.py` 相应改一处：`kwargs["messages"] = list(request.messages) if request.messages else [system, user]`。

### 3.4 适配器实现：`agent/src/lingqu_chat_model.py`（新增）

放在 `agent/src/` 顶层，避免依赖 adapters 包的目录结构。接口契约：

```python
class LingquChatModel(BaseChatModel):
    gateway: LingquGateway
    purpose: str = "chat"
    bound_tools: tuple[dict, ...] = ()
    model_config = ConfigDict(arbitrary_types_allowed=True)

    @property
    def _llm_type(self) -> str: ...                      # 返回 "lingqu"

    def bind_tools(self, tools, *, tool_choice=None, **kwargs) -> LingquChatModel:
        # convert_to_openai_tool(t) 转成 function schema；返回 model_copy(update=...)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        # _split_messages: SystemMessage → system 文本，其余 → messages 数组
        # gateway.complete(LLMRequest(purpose, system, messages, tool_schemas, ...))
        # ModelReply → AIMessage(content=text, tool_calls=[{name, args, id, type}])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        # 与 _generate 同一份调用；把 reply.text 产出为 AIMessageChunk
        # 保证 stream_mode="messages" 仍能向 output_validator 供 delta 事件
```

关键实现约束：

1. `AIMessage.tool_calls` 的 `id` 必须每次调用唯一（用 `call_<uuid4hex>`）；这个 id 会进入 checkpointer，并被 `heal_dangling_tool_calls()` 用于匹配 `ToolMessage`。
2. `finish="tool_calls"` 时正文可能为空，此时 `AIMessage(content="")` 合法；`finish="length"` 时记一条 `log_event("lingqu_length_cut")`，让截断可见。
3. `_stream` 至少产出一个 chunk。当前 SSE 契约要求首轮有 token 增量；gateway 是整段返回，适配器把它作为一个 chunk 推出即可，不假装逐 token。
4. 适配器只做协议翻译，不做重试、不做 fallback、不做工具执行——这些分别由 gateway 与 `create_agent` 承担，职责不重叠。

### 3.5 主链接线：改哪些文件

| 文件 | 改动 |
| --- | --- |
| `agent/src/agents/agent.py` | `build_agent()` 与 `build_agent_no_tools()` 的 `llm = build_chat_model()` 改为 `llm = build_model()`（新函数按开关返回 `LingquChatModel` 或直连 `ChatOpenAI`）。两处必须同改 |
| `agent/src/lingqu_chat_model.py` | 新增：`LingquChatModel`、`build_model()`、消息翻译与 chunk 产出 |
| `agent/src/adapters/lingqu/*.py` | 从 HEAD 恢复；按 §3.3 做自持契约改造，增加 `messages` / `chat` purpose / `max_tokens` |
| `agent/config/lingqu-catalog.json` | 增加 `qwen/qwen3.8-flash` profile（见 §3.6），使切换当天默认模型与现状一致 |
| `agent/pyproject.toml` | `litellm>=1.80,<2` 为运行时依赖，注释指向 Lingqu engine |
| `agent/src/agents/agent.py::agent_runtime_summary()` | `model` 字段改读网关当前 active profile id，增加 `llm_backend` 字段（`lingqu` / `direct`），供启动日志与 `/health` 判定 |
| `agent/tests/agentv3/lingqu/` | 恢复测试；新增适配器契约测试（`bind_tools`、消息翻译、tool_call id、fallback 不触发于 400） |

### 3.6 配置与凭证

**开关**：`AGENT_LLM_BACKEND=lingqu|direct`，默认 `lingqu`。`direct` 走现有 `llm_provider.build_chat_model()`，作为备用通道；两种模式下 `create_agent` 的其余参数完全一致。

**Lingqu 环境变量**（完整列表见 `agent/src/adapters/lingqu/README.md`）：

| 变量 | 作用 | 建议值 |
| --- | --- | --- |
| `COMPANY_LLM_API_KEY` | 统一 key，所有 profile 共享 | 必填（或配单家 key） |
| `COMPANY_LLM_BASE_URL` | 公司 OpenAI 兼容网关；设置后 engine 走 `openai/` 前缀 | 按部署填 |
| `LINGQU_<PROVIDER>_API_KEY` | 单家覆盖，如 `LINGQU_QWEN_API_KEY` | 需要按家分流时填 |
| `LINGQU_PROFILE_CHAT` | 主链使用的 profile | 切换期设 `qwen/qwen3.8-flash` |
| `LINGQU_FALLBACK_CHAIN` | 故障转移候选 | 默认 `qwen/qwen4-max,glm/glm-5.3` |
| `LINGQU_FALLBACK_ENABLED` | `0` 关闭故障转移 | 默认开 |
| `LINGQU_DEFAULT_PROFILE` | 网关启动时的 active profile | 与 `LINGQU_PROFILE_CHAT` 对齐 |
| `LINGQU_TIMEOUT_S` | 单次模型调用超时 | 默认 30；主链现状是 120，切换期设 120 避免行为突变 |
| `LINGQU_CATALOG_PATH` / `LINGQU_SELECTION_PATH` | 目录文件 / active profile 持久化文件 | 默认 |
| `LINGQU_PROFILE_<PURPOSE>` | 后台加工子进程的 profile | 按需 |

**catalog 的 qwen3.8-flash 行**：现有目录里没有 `qwen3.8-flash`（有 `qwen/qwen3.8-plus` 与 `qwen/qwen4-max`）。为保证切换当天行为不变，在 `agent/config/lingqu-catalog.json` 增加：

```json
{
  "id": "qwen/qwen3.8-flash",
  "provider": "qwen",
  "model": "qwen3.8-flash",
  "litellm_model": "dashscope/qwen3.8-flash",
  "base_url": "https://{workspace_id}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
  "base_url_fallback": "https://dashscope.aliyuncs.com/compatible-mode/v1",
  "api_mode": "openai_chat",
  "context_window": 1000000,
  "max_output": 131072,
  "capabilities": ["chat", "tools", "json"],
  "params": {"temperature": 0.7, "max_tokens": 2048},
  "extra_body": {"enable_thinking": true},
  "credential": "company_llm",
  "source": "https://help.aliyun.com/zh/model-studio/qwen-api-via-openai-chat-completions",
  "verified_at": "2026-11-25"
}
```

`catalog.py::_validate()` 要求 catalog 的 `default_profile` 为 DeepSeek profile——保留 `deepseek/deepseek-v4.1-flash` 作为目录默认值，用 `LINGQU_DEFAULT_PROFILE=qwen/qwen3.8-flash` 覆盖网关 active profile，两者不冲突。

**凭证纪律**：key 只从环境变量或 Infisical 注入，不进 catalog、不进日志、不进 `SelectionStore`；`doctor` 只显示 `credential_source` 与 sha256 前 8 位。适配器不得把 `Credential` 对象带进 `AIMessage` 或 `log_event`。

### 3.7 与 `llm_provider.py` 的关系

`llm_provider.py` 保留，角色从"唯一模型出口"变为"直连备用通道"：

- **默认**：`AGENT_LLM_BACKEND=lingqu`，所有模型调用经 Lingqu。
- **备用**：`AGENT_LLM_BACKEND=direct`，走现有 `build_chat_model()`，用于 Lingqu 网关整体不可用时的人工切换；无需改代码，只改环境变量并 `reset_agent_cache()`。
- **不并存**：一次请求只会有一个出口。`build_model()` 是唯一决策点，agent 内其他位置不直接 import `ChatOpenAI`。
- **配置不重复维护**：`llm_provider.py` 中百炼 key/端点配对、`enable_thinking` 等知识，在 Lingqu 侧由 catalog row（`base_url` / `base_url_fallback` / `extra_body`）与 `SecretResolver` 承载。切到 direct 时这些行为按现有实现生效。

**切换判据**：`LINGQU_LIVE=1` 跑 `python -m agentv3.lingqu.cli probe qwen/qwen3.8-flash` 返回 `OK`，且 `doctor` 显示 `credential=company_llm`（或对应 provider）后，才把默认开关切到 `lingqu`。

### 3.8 失败降级矩阵

| 失败类别 | Lingqu 分类 | fallback | 主链表现 |
| --- | --- | --- | --- |
| 429 / 5xx / timeout / connection | `rate_limit` / `provider_internal` / `timeout` / `provider_down` | 是，按 `LINGQU_FALLBACK_CHAIN` 逐家尝试 | 用户无感；telemetry 记 `fallback_index` 与 `error_kind` |
| 401 / 403 | `auth` | 否 | 调用失败，`log_event("lingqu_error", kind="auth")`；SSE 返回明确错误 |
| 400 / 工具 schema 非法 | `bad_request` | 否 | 调用失败；调用方参数问题，换模型无意义 |
| 上下文超限 | `context_overflow` | 否 | 把消息窗口从 40 条收紧到 20 条重试一次；仍失败则报错 |
| 内容过滤 | `content_filter` | 否 | 交给输出校验层走降级回复 |
| 全部候选耗尽 | `PortUnavailable` | — | 工具循环终止，SSE 返回服务不可用；不编造回复，不静默返回空串 |
| 凭证缺失 | `MissingCredential` | 跳过该 profile | 所有候选都缺凭证时 `PortUnavailable`；`doctor` 可定位 |

降级过程纪律：任何失败都进 `Telemetry` 与 `yishu.observability.log_event`；错误原文只进日志，不进 `ToolMessage` 内容；不把 provider 错误包装成"没有记忆"。

### 3.9 接线后的调用时序

```mermaid
sequenceDiagram
    participant BE as Backend /v1/chat
    participant HTTP as chat_service.py
    participant AG as agents/agent.py
    participant LM as LingquChatModel
    participant GW as LingquGateway
    participant RP as RoutingPolicy + SecretResolver
    participant EN as LiteLLMEngine (litellm)
    participant PV as Model Provider
    participant TOOL as 记忆工具 ×6
    participant MA as Backend Memory / Search API
    participant CK as PostgreSQL checkpointer

    BE->>HTTP: ChatRequest(user_id, message, thread_id)
    HTTP->>HTTP: 校验 / 限流 / new_context
    HTTP->>AG: run_agent_stream(message, user_id, ctx)
    AG->>AG: _prepare_run() → build_agent()（单例）
    AG->>LM: create_agent(model=..., tools=12, checkpointer)
    LM->>GW: complete(LLMRequest(purpose=chat, messages, tool_schemas))
    GW->>RP: route("chat") → (primary, fallback...)
    RP-->>GW: candidates
    loop 候选 profile
        GW->>RP: resolve(profile) → Credential
        GW->>EN: complete(profile, ModelRequest, credential)
        EN->>PV: litellm.completion(...)
        PV-->>EN: response
        EN-->>GW: ModelReply(text, tool_calls, finish, usage)
        GW->>GW: Telemetry.record(profile, status, latency, usage)
        alt provider 失败且 retryable
            GW->>GW: 尝试下一个候选
        else 成功或不可重试
            GW-->>LM: LLMResponse
        end
    end
    LM-->>AG: AIMessage(content, tool_calls[{name,args,id}])
    AG->>TOOL: 执行工具调用（LangGraph 中间件）
    TOOL->>MA: POST/GET/DELETE /api/v1/memory/agent ; POST /api/v1/search/agent
    MA-->>TOOL: entry_id / SearchResult
    TOOL-->>AG: ToolMessage(tool_call_id)
    AG->>CK: 保存消息与 tool_call 结果
    AG->>LM: 下一轮（带完整 messages）
    LM-->>AG: AIMessage(最终正文)
    AG-->>HTTP: delta / tool / replace / final 事件
    HTTP-->>BE: SSE 流
```

### 3.10 Lingqu 接线验收

- `agentv3.lingqu` 的 catalog / credentials / gateway 单测全绿；`catalog-check` 与 `doctor` 通过。
- 适配器契约测试覆盖：`bind_tools` 产出 function schema、`messages` 翻译保序、`tool_call.id` 唯一、400 不触发 fallback、429 触发一次 fallback、`_stream` 至少产出一个 chunk。
- 启动日志与 `/health` 显示 `llm_backend=lingqu` 与 active profile id。
- 12 个工具名与数量不变；带工具轮次正文稳定非空（gateway 的 1024 token 下限生效）。
- `AGENT_LLM_BACKEND=direct` 切换后，同样的问题仍能正常回答，证明备用通道可用。
- 全量测试门禁通过，不以定向测试代替。

---

## 4. 写入链：6 个记忆工具怎么改

### 4.1 工具到端点的映射

| 工具 | 目标路径 | 改动要点 |
| --- | --- | --- |
| `save_memory` | `POST /api/v1/memory/agent` | agent 侧生成稳定 `entry_id`（`m_<12hex>`）；必带 `evidence`；写 `valid_from` 与 `recorded_at` |
| `update_memory_summary` | `POST /api/v1/memory/agent`（同 `entry_id`） | 更新 summary，不新增重复行；服务端按 `entry_id` 幂等 |
| `delete_memory` | `DELETE /api/v1/memory/agent/{entry_id}` | 软删除 / 关闭 `valid_to`，保留 `superseded_by` 替代链 |
| `get_recent_memories` | `GET /api/v1/memory/agent` | 读 canonical read model；统计与列表字段以 read model 契约为准 |
| `get_memory_stats` | `GET /api/v1/memory/agent` | 统计从 canonical read model 派生；backend 需在 snapshot 里补 stats 字段或提供专用子路径 |
| `search_memories` | `POST /api/v1/search/agent` | 走 backend Recall Kernel；本地 `ilike` 退出主路径 |

### 4.2 canonical 写入不变量

1. **propose 与 commit 分离**：先写 `memory_drafts` 与 `memory_batches`，状态为 draft；校验通过后 commit。
2. **整批校验**：先校验整批，任一条失败整批不落盘。
3. **快照 + 回滚**：commit 前快照，写入失败恢复快照，不留半批。
4. **审计由应用写**：模型不写审计日志；commit 时应用写 `memory_change_log`。
5. **证据必填**：每条 entry 有 `evidence`，缺失直接 rejected（backend 已实现该校验）。
6. **双时间**：`valid_from`（事实生效）与 `recorded_at`（记录时间）分开，不合并为单一 `created_at`。
7. **更正优先**：用户明确修正永久优先；旧条目关闭 `valid_to` 并留 `superseded_by`。
8. **幂等**：`entry_id` / `batch_hash` / 内容 hash 保证跨进程重试收敛，不追加重复行。

### 4.3 ID 类型决策

工具名与工具数量不变；ID 类型变化：

- `save_memory` 返回 `entry_id: str`（`m_<12hex>`）。
- `update_memory_summary` 与 `delete_memory` 的参数从 `memory_id: int` 改为 `entry_id: str`。
- 跨进程主键统一改为字符串 `entry_id`；迁移期如需兼容，只在工具 adapter 内做映射，不把两套 ID 同时塞进模型上下文。

这是一处 tool schema 变化。接线批次必须专门验证 LLM 能正确填 string 参数，并验证 `heal_dangling_tool_calls()` 在新 ID 下仍能匹配 `ToolMessage`。

### 4.4 接线步骤

1. 在 `agent/src/tools/memory_tools.py` 抽出统一的 backend client（base_url、服务间鉴权、超时、错误归一化），6 个工具共用，避免六份 HTTP 样板。
2. 逐个替换工具内部对 `storage/database/local_client.py` 的调用；保留函数签名中的业务参数，仅替换 ID 类型与返回结构。
3. tool docstring 同步更新（模型靠它判断参数类型）；`config/agent_llm_config.json` 的 `sp` 中若描述工具用法，同步更新。
4. backend 侧补 `GET /api/v1/memory/agent` 的 stats 视图与 Recall Kernel 端点实现。
5. 用契约测试逐一验证 6 个工具：入参、返回、幂等、错误透传。

---

## 5. 召回链：backend Recall Kernel

### 5.1 输入契约

`POST /api/v1/search/agent` 接收：`q`（主查询）、`alternates`（≤6 个改写，每个独立投票）、`time_from/time_to`、`event_from/event_to`、`as_of`、`layers`（narrative / fact_claim 等）、`limit`。

agent 侧 `search_memories` 负责生成 alternates 并组装请求；backend 负责通道、排序和结果状态。

### 5.2 通道

| 通道 | 实现 | 作用 |
| --- | --- | --- |
| dense | Qdrant + BGE-M3 | 语义召回 |
| sparse | Qdrant + BGE-M3 | 词项 / 实体召回 |
| keyword | PostgreSQL（精确词 / 事实） | 精确补充，不替代向量 |
| ledger | canonical 读模型 | 带 evidence 的记忆条目 |
| time | 时间参数 | 只参与加权 / 投票，不作为候选硬过滤 |

### 5.3 排序不变量

1. **RRF k=60**；每个 alternate 是独立一票，不合并成单次查询。
2. **双列分开**：原文列 `S1..`、摘要列 `W1..` 独立排序、独立截断，不混成一个分数。
3. **时间只加权**：问「三月」不把一月的事实直接过滤掉；时间窗口参与投票与重排。
4. **空结果三态**：`grounded` / `partial` / `empty`；只有原文列确实查过才允许报 `empty`。
5. **通道失败显式**：dense / sparse / keyword 任一失败 → `partial` + gap code，不伪装成"没记录"。
6. **溯源**：每条命中带 `evidence_id`、channel、原文片段，模型回答可回指。

### 5.4 接线落点

- `backend/app/ports/search.py`：`SearchQuery.time_from/time_to` 保持 payload filter 语义；Recall Kernel 内部把它转为权重，不做 `WHERE` 硬过滤。
- `backend/app/domain/search/pg_fallback.py` 与 `backend/app/domain/search/rewrite.py`：移除 `WHERE taken_at` 形式的硬过滤，改造成重排阶段的时间权重。
- `backend/app/domain/search/` 新增 RRF 合并器：实现 k=60、alternates 独立投票、双列截断、三态与 gap code。
- `agent/src/tools/memory_tools.py::search_memories`：本地 `ilike` 从主路径移除；保留为 backend 不可用时的显式降级分支，返回时标记 degraded，不静默用本地结果冒充召回结果。

---

## 6. 后台 Fact Job

- **运行位置**：backend worker / queue，不在聊天请求路径上。
- **输入**：person + day + 3000 字窗口。
- **幂等**：内容 hash + `batch_hash`（确定性）；同一输入重跑是 no-op，不产生双份。
- **输出**：`memory_drafts` / `memory_batches` / 待 commit 的 proposals；不直接改聊天上下文。
- **失败**：窗口失败留 gap，下次重试；不静默丢弃。
- **模型调用**：Fact Job 内的模型调用同样经 Lingqu，用 `purpose="digest"` 路由到对应 profile；与聊天主链共享 catalog 与凭证，但不共享 `create_agent` 的工具循环。
- **边界**：Fact Job 是单任务的后台加工，不承担对话编排职责。

---

## 7. backend 业务域 B1–B9 与 Agent harness 的对应

本章对应的是 **backend 业务域那套编号**（核心 B｜记忆资产内核）：B1 接入、B2 事件、B3 检索、B4 回响、B5 记忆、B6 信任、B7 有人味、B8 家庭、B9 评测。六个业务域 + 三个切域，策略收口下沉 L1、入口适配在 L3。**这套编号与 2026-08 深度设计 01–05e 不是一回事，后者按文件序号编号，本章不涉及。**

**连接点判定**：只有当一个业务域的**输出物被 Agent 的某个组成部分消费**，才算与 harness 有连接。组成部分限于五类：① `model=` 的 Lingqu 出口；② 12 个工具（尤其 6 个记忆工具）；③ system prompt（`config/agent_llm_config.json` 的 `sp`）；④ checkpointer/SSE；⑤ backend 经 `ChatRequest` 注入的 `persona` / `response_brief` 字段。层面分三层：**backend 进程**（L3 入口适配）、**agent 进程**（消费侧）、**端侧**（不进 harness）。状态口径以代码为准：图中"已过/半通/目标态"只是业务侧自评，不等于 Agent 侧接线完成。

| 业务域 | 图中能力 | 与 harness 的连接点（组成部分） | 层面 | 程序 | 实际状态 |
| --- | --- | --- | --- | --- | --- |
| **B1 接入 Ingest** | 批量导入 / 语音速记 / 微信转发；L0–L3 分级、折叠不删 | 无直接连接；入口适配在 L3，产出 `content_id` 供检索与事实抽取 | backend L3 + 端侧 | `backend/app/api/contents/`、`backend/app/api/wechat.py`、`client/utils/*.uts` | **半通**（业务侧）：入口在 backend，不经 `create_agent` |
| **B2 事件 Event** | 四层聚合 / 事件卡 / 故事线；人工拆并永不覆盖 | `event_id` 作为 evidence 与 `SearchHit` 字段，被 `search_memories` 的工具结果带回 | backend 为主，agent 间接 | `backend/app/services/event_aggregation/`、`backend/app/services/events/`；`SearchHit.event_id` | **已过**（业务侧）；agent 只见 id，不参与聚合 |
| **B3 检索 Retrieval** | 单次归一 / 三通道一致；三级降级 · trace · clarify | **`search_memories` 工具** → backend Recall Kernel；这是 harness 与业务域最硬的连接点 | agent 工具 → backend L3 | `agent/src/tools/memory_tools.py::search_memories` → `backend/app/api/search.py:136`；`backend/app/services/rag/` | **半通**：当前本地 `ilike` 仍在主路径，本次 P2 改走 Recall Kernel 后才算接通 |
| **B4 回响 Echo** | 资费计算 / 省区 / 静默；成长对比 / 分享 / 回忆册 | 无直接连接；回响由 backend 调度与推送，不走对话工具循环 | backend L3 + worker | `backend/app/api/echo.py`、`backend/app/infra/echo.py`、`backend/app/infra/echo_port.py`、`backend/app/db/models/echo.py` | **已过**（业务侧）；agent 进程无回响工具 |
| **B5 记忆 Memory** | 四层记忆 / 双时序事实；投影 600 字 / 修正优先 | ① 6 个记忆工具 → Memory API；② `ChatRequest.persona` 与 system prompt（画像投影 600 字）；③ checkpointer 落 PG | agent 工具 + prompt ← backend L3 | `agent/src/tools/memory_tools.py` ×6 → `POST/GET/DELETE /api/v1/memory/agent`；`backend/app/domain/memory/read_model.py`；`backend/app/services/profile_digest.py:13`（`DIGEST_MAX_CHARS=600`）；`backend/app/db/models/memory.py`（`valid_from/valid_to/recorded_at`） | **设计已拍板、表与端点已就位、Agent 接线未完成**（P1/P2）；图上"B5已过"是业务侧自评，不成立 |
| **B6 信任 Trust** | 用途授权 / 保险箱；删除生命周期 / 导出导入 | 无直接连接；授权与保险箱在 backend 入口校验，agent 不持有密钥 | backend L3 | `backend/app/api/trust.py`、`backend/app/db/models/trust.py`、`backend/app/schemas/trust.py`、`backend/migrations/versions/b6_trust_tables.py` | **已过**（业务侧）；harness 不感知 |
| **B7 有人味 Human** | 共情三轴 / 性格 5 维；情绪契约 / 危机三级 | ① `ChatRequest.persona` / `response_brief` 注入 → system prompt（**当前断链**）；② 共情/危机检查在 backend L3 短路，agent 只接非红线路径 | backend L3 → agent prompt | 发：`backend/app/api/chat.py:120,311`；断：`agent/src/chat_service.py:107` 未收、`agent/src/agents/agent.py` 未消费；检查：`backend/app/domain/guard/empathy.py:64`、`backend/app/domain/human/response_brief.py`、`backend/app/domain/persona/service.py` | **业务侧已过（按 §30.8 新口径），Agent 侧断链**。图上"共情三轴/性格 5 维/情绪契约"是旧文案——性格五维与 EmotionContract 已作废，现为三组关系约定 + `ResponseBrief` 七段 |
| **B8 家庭 Family** | 家庭组 / 权限 / 交接；老人端 · 问答引导 · 术语 | 无直接连接；家庭组与权限在 backend 数据层，agent 经 `persona` 间接看到关系约定 | backend L3，agent 间接 | 家庭组/交接的独立模块在代码中未定位到（`backend/app` 无 family/handover 命名文件）；当前由 `persona` 的关系字段承载 | **目标态**（业务侧）；接线前须先确认落点，不能假设已有端点 |
| **B9 评测 Eval** | 评测集 / 难负例；CI 闸门 / 降级开关 | 无直接连接；评测是门禁设施，不属于 agent 运行时 | CI / 测试 | `research/rag_benchmark/run_eval.py`、`backend/tests/test_eval_suite.py`、`scripts/eval_image_search.py` | **目标态**（业务侧）；与 harness 的 DoD 通过门禁间接相关 |

**归纳**：与 harness **真正有组成部分级连接**的只有 **B3 检索（工具）、B5 记忆（工具 + prompt + checkpointer）、B7 有人味（prompt 注入，当前断链）**。B1/B2/B4/B6 在 backend 或端侧完成，agent 只见它们的产物 id；B8/B9 是目标态，其中 B8 的代码落点尚未确认，接线前必须先定位。图上状态是业务侧自评，不能代替 Agent 侧接线验收——这是 §8 的 P1/P2/P0 要补的事。

### 7.1 语音的归属：主项入 B1，消费侧分挂他域

图里 B1 卡明确写"批量导入 / **语音速记** / 微信转发"，所以**语音录入属于 B1 接入**——按住即录、FunASR 转写、长录音 VAD 分段、录音中断状态机，入口适配在 L3，产出 `content_id` 后进检索与事件聚合，不经 `create_agent`。但"语音"作为 F3 功能（`feature_list.json`）并不整体等于 B1，它按产出物分挂四个域：

| 语音能力 | 归属业务域 | 理由 |
| --- | --- | --- |
| 按住即录 / FunASR 转写 / VAD 分段 / 录音中断 | **B1 接入** | 入口适配，产出内容；图上 B1 明写"语音速记" |
| 转写文本进事件卡 / 故事线 | **B2 事件** | 语音与照片、文字共同聚合到同一事件 |
| 声学情绪（SenseVoice 7 类 + 来源 audio/text/both）→ 画像情绪曲线 | **B5 记忆** | 情绪标签落库、带置信度、进画像；<0.7 只存档案不触发 |
| SAD/ANGRY 关怀追问 / 深夜轻量 / 连续多日递减 | **B7 有人味** | 共情表达与关系约定，不是录入能力 |

所以"语音归入 B1"在**录入层面成立**，在**消费层面要拆**——这也解释了为什么深度设计里语音单列一份（原 B5a）：那份文档把录入和消费写在一起，而业务域编号按产出物重新切分。

### 7.2 九张卡之外的功能（非核心功能清单）

以 `feature_list.json` 的 15 项与 MVP 方案 v4 的 F1–F9 为口径，下列功能**没有独立业务域卡片**，按性质分三类：

| 类别 | 功能 | 归属 / 处理 |
| --- | --- | --- |
| **已并入九卡的入口** | F1 照片自动读取（→B1 批量导入 + B2 事件）、F2 文字碎片（→B1）、F3 语音输入（→B1，见 §7.1）、F6 微信入口（→B1 微信转发）、F5 描述性搜索（→B3）、F8 时间轴展示（→B2）、F7 冷启动三问（→B7 画像初始化） | 不是额外功能，是九卡的内部实现 |
| **横切工程，不是业务域** | M0 工程地基、VERIFY 验证体系、OPS-SECRETS 密钥链路、BACKEND-B1-SCHEMA 漂移修复、BACKEND-B3-PROFILE-CRYPTO 敏感加密 | 门禁 / 运维 / 数据卫生；进入 §8 验收，不建业务卡 |
| **产品能力但无独立卡** | F4 分类纠错（内容分类标签纠错，纠的是 `correction_log.old_label/new_label`；**与 B5 记忆的"修正优先"不是一回事**）、P2-ECHO 回响的追问洞察、F9 Windows 桌面端（二期，已 deprecated）、B2 内部规则与增强 | 完整逐项与 F4/B5 区别见 `docs/harness/业务域卡外功能清单.md` |

**结论**：九张卡覆盖了所有 P0 主链的**入口与核心域**；语音不是"漏项"，它在 B1（消费侧分挂 B2/B5/B7，见 §7.1）。真正需要拍板的是 **F4 分类纠错补不补卡**——它有完整实现和验收门槛，但九张卡无位置，且"纠错"二字与 B5 记忆的修正链不是一回事。完整清单见 `docs/harness/业务域卡外功能清单.md`。

---

## 8. 迁移与验收

### 8.1 分阶段

| 阶段 | 内容 | 完成判据 |
| --- | --- | --- |
| P0 恢复与网关接入 | 恢复 Lingqu 模块与测试；自持契约改造；新增 `LingquChatModel`；切换 `build_agent` 与 `build_agent_no_tools` 的 model 来源；补 `ChatRequest.persona` / `response_brief` 并组装进 prompt（画像与角色卡断链） | `probe` / `doctor` 通过；启动日志显示 `llm_backend=lingqu`；12 工具数与空正文问题验收通过；两用户同进程各自角色卡生效 |
| P1 写入接线 | 6 个记忆工具中 3 写 + 2 读改走 Memory API | `save/update/delete` 不直连存量表；entry 带 evidence；幂等与整批回滚可验证 |
| P2 召回接线 | `search_memories` 改走 Search Kernel | 时间只加权；双列；`partial/gap`；原文列查过才 `empty` |
| P3 后台加工 | Fact Job 接 backend worker，模型调用经 Lingqu | 重跑幂等；batch hash 稳定；失败留 gap |
| P4 数据收口 | 存量 `memories` 数据的投影 / 回填 / 切换点 | 按 §8.3 的拍板结果执行；切换前存量表提供只读兼容 |

### 8.2 DoD

- 12 个工具名和数量不变；6 个记忆工具走 backend，其余 6 个不变。
- `save_memory` 写入的每条 canonical entry 都有 `evidence`、`valid_from`、`recorded_at`。
- 用户修正优先；旧条目关闭并留替代链。
- `search_memories` 在时间范围外仍能召回相关旧事实；失败返回 `partial`，不静默空。
- `get_recent_memories` / `get_memory_stats` 从 canonical read model 取数。
- Fact Job 重跑不产生双份。
- 主链模型调用全部经 Lingqu 单一出口；`AGENT_LLM_BACKEND=direct` 备用通道可用且已验证。
- `ChatRequest` 接收后端注入的 `persona` / `response_brief`，并组装进 prompt；两用户同进程各自角色卡生效（角色卡拍板 §30.4）。
- 全量门禁通过，不以定向测试代替。

### 8.3 需要拍板的开放问题

1. **切换期默认模型**：建议按 §3.6 新增 `qwen/qwen3.8-flash` profile 并把 `LINGQU_PROFILE_CHAT` 指向它，使切换当天模型行为与现状一致；后续再评估切到 catalog 默认的 `deepseek/deepseek-v4.1-flash`。如果用户接受直接切 DeepSeek，则省去 catalog 新增行。
2. **存量 `memories` 与 canonical 记忆账本的关系**：并存只读 / 投影 / 回填 / 明确切换点，四选一。未拍板前存量表只读暂留。
3. **read model 契约**：`GET /api/v1/memory/agent` 当前返回 narrative snapshot；`get_recent_memories` 与 `get_memory_stats` 是在该端点补字段，还是新增专用子路径，需定议。
4. **tool schema 变更**：`memory_id: int → entry_id: str` 是否接受（建议接受）。
5. **流式粒度**：Lingqu 整段返回，适配器按一个 chunk 推出；若产品要求逐 token 视觉体验，需在 Lingqu 侧增加流式引擎接口，属于额外工作量。

---

## 9. 实现落点清单

| 机制 | 当前位置 | 本次动作 |
| --- | --- | --- |
| 服务入口 / SSE / 身份注入 | `agent/src/main.py`、`agent/src/chat_service.py` | 补 `ChatRequest.persona` / `response_brief` 字段（角色卡断链） |
| persona 组装进 prompt | `agent/src/agents/agent.py` + `config/agent_llm_config.json` 的 `sp` | 新增：按请求注入的角色卡与回应说明，不重建卡 |
| 工具循环 / checkpointer / 窗口 | `agent/src/agents/agent.py` | 改 `build_agent()` 与 `build_agent_no_tools()` 的 model 来源；summary 增 `llm_backend` |
| 工具错误处理 / 输出校验 | `agent/src/agents/agent.py::handle_tool_errors`、`agent/src/utils/output_validator.py` | 不动；新增 Lingqu 错误日志沿用同一口径 |
| 模型网关 | `agent/src/adapters/lingqu/`、`agent/config/lingqu-catalog.json` | 从 HEAD 恢复；自持契约改造；补 `messages` / `chat` / `max_tokens` |
| 模型适配器 | `agent/src/lingqu_chat_model.py` | 新增 |
| 直连备用模型 | `agent/src/llm_provider.py` | 保留；由 `AGENT_LLM_BACKEND=direct` 启用 |
| 记忆工具 | `agent/src/tools/memory_tools.py` | 6 个改接线；抽出统一 backend client |
| canonical 写入 | `backend/app/api/agent_profile.py`、`backend/app/domain/memory/` | 端点已存在；工具接上；按需补 stats 视图 |
| canonical 读取 | `backend/app/api/memory.py` | 补 read model 字段（§8.3-3） |
| canonical 六表 | `backend/migrations/versions/f6a7b8c9d0e1_b5_memory_ledger.py` | 迁移已存在；启用 |
| 存量表 | `backend/migrations/versions/a4b5c6d7e8f9_add_agent_memory_tables.py` | 迁移期只读兼容 |
| 搜索契约 | `backend/app/ports/search.py` | 时间参数转权重，移除硬过滤 |
| 搜索实现 | `backend/app/domain/search/pg_fallback.py`、`rewrite.py` | 落地 RRF、双列、三态与 gap |
| 后台加工 | `backend` worker / queue | 新增 Fact Job；模型调用经 Lingqu |
| 依赖声明 | `agent/pyproject.toml` | `litellm` 为运行时依赖 |
| 测试 | `agent/tests/agentv3/lingqu/`、`agent/tests/chat/` | 恢复 Lingqu 测试；新增适配器与工具契约测试 |

---

## 10. 文档与产物

| 路径 | 作用 |
| --- | --- |
| `docs/harness/目标Harness设计_v2.md` | 本文，目标口径文档 |
| `docs/harness/开发计划_多Agent协作.md` | 执行层：P0–P6 阶段、35 条 WBS、4 开发 Agent + 4 审判 Agent 分工与门禁 |
| `docs/harness/业务域卡外功能清单.md` | B1–B9 之外的功能清单、语音归属、F4 与 B5 修正链的区别 |
| `docs/harness/完整功能清单.md` | 完整功能清单（已纳入 B1–B9 + 未纳入单列），一行一个 |
| `docs/harness/assets/目标Harness架构_v2.svg` | 架构图 |
| `docs/harness/tools/gen_目标Harness架构_v2.py` | 架构图生成脚本 |
| `agent/config/lingqu-catalog.json` | 模型目录真源 |
| `agent/src/adapters/lingqu/README.md` | Lingqu 环境变量与命令参考 |

判断实现状态以本文的落点清单加对应代码为准。
