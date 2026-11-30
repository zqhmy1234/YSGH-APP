# LLM 端口与 Lingqu 网关：模型调用只有一条出口

> **读者** 工程师　｜　**覆盖** 模型调用链　｜　**验证时间** 2026-11-30
> **复验** `grep -n "class LingquChatModel" agent/src/lingqu_chat_model.py`；`docker ps | grep litellm`

## 一句话

所有模型调用都从 **Lingqu** 出去：agent 侧是 `LingquChatModel`（BaseChatModel 适配器），进程外是 LiteLLM 网关（4001）。换模型只改 profile，不改业务代码。

## 三层

| 层 | 在哪 | 干什么 |
|---|---|---|
| 适配器 | `agent/src/lingqu_chat_model.py` | 把 LangChain 的调用翻成网关请求，再把响应翻回 `AIMessage` |
| 网关 | 容器 `yishu-litellm`，端口 4001 | 13 个 profile / 5 家 provider、按 purpose 路由、故障转移、消费统计 |
| 上游 | DashScope / DeepSeek / Kimi / MiniMax / GLM | 真 key 只在网关侧 |

## 为什么要这一层

1. **凭据不下放**：agent 只拿虚拟 key，真 key 在网关
2. **换模型不改代码**：`model=` 是配置，不是硬编码
3. **能算钱**：按虚拟 key 记消费（`LiteLLM_SpendLogs`）

## 两个必须知道的参数

- `AGENT_LLM_BACKEND=lingqu|direct`：`direct` 是备用通道（`llm_provider.py`），主路挂了才用
- `LITELLM_LOCAL_MODEL_COST_MAP=True`：不设它，网关启动会去 GitHub 拉价格表，超时重试 3 次，**首个请求慢 3~4 倍**

## 哪里脆

1. **网关是单点**：它挂了整个对话不可用。现在没有本地兜底模型。
2. **重试只能在一层**：网关有 `num_retries`，应用层再重试会放大成 N×M 次。
3. **思考模式默认开**：`reasoning_effort` 默认 high，延迟与成本都按这个算；关掉要显式设。
