# Lingqu（灵渠）

模型提供商小模块。名称取自灵渠：连接不同水系的枢纽，对应「多个 provider 之间的路由与统一出口」。

## 结构

- `catalog.py` / `config/lingqu-catalog.json`：五家 profile；默认 `deepseek/deepseek-v4.1-flash`。
- `credentials.py`：`COMPANY_LLM_API_KEY` 统一 Key，`LINGQU_<PROVIDER>_API_KEY` 单家覆盖。
- `engine.py`：唯一 import `litellm` 的地方；`FakeEngine` 供测试。
- `router.py`：按 Agent purpose 选 profile；只在 429/5xx/timeout 时 fallback，**一次调用最多 1 次 fallback**。
- `gateway.py`：模型调用唯一门面；契约与端口异常自持（不再依赖已删除的 `harness` / `ports`）。
- `admin.py` / `cli.py`：`list` / `use` / `probe` / `cache-check` / `doctor` / `catalog-check` / `routes`。
- `../lingqu_chat_model.py`：LangChain `BaseChatModel` 适配器；主链 `purpose=chat`，整段返回 ≥1 chunk。

## 快速命令

CLI 的 Python 模块路径是 `adapters.lingqu.cli`（`agentv3.*` 已随旧编排层删除）：

```bash
cd agent
PYTHONPATH=src .venv/bin/python -m adapters.lingqu.cli catalog-check
PYTHONPATH=src .venv/bin/python -m adapters.lingqu.cli list
PYTHONPATH=src .venv/bin/python -m adapters.lingqu.cli doctor
PYTHONPATH=src .venv/bin/python -m adapters.lingqu.cli routes
LINGQU_LIVE=1 PYTHONPATH=src .venv/bin/python -m adapters.lingqu.cli probe qwen/qwen3.8-flash
PYTHONPATH=src infisical run --env=dev -- .venv/bin/python -m adapters.lingqu.cli cache-check qwen/qwen3.8-flash
```

`cache-check` 在同一路由发送两条共享合成前缀的真实请求。两次请求各报告输入 token 与 `cached_prompt_tokens`。
`null` 表示响应缺少命中字段，`0` 表示上游报告零命中。

## 环境变量

```text
COMPANY_LLM_API_KEY=...            # 公司统一 key
COMPANY_LLM_BASE_URL=...           # 可选，公司 OpenAI 兼容网关
LINGQU_DEEPSEEK_API_KEY=...        # 可选，单家覆盖
LINGQU_QWEN_API_KEY=...
LINGQU_KIMI_API_KEY=...
LINGQU_MINIMAX_API_KEY=...
LINGQU_GLM_API_KEY=...
LINGQU_DEFAULT_PROFILE=deepseek/deepseek-v4.1-flash
LINGQU_PROFILE_CHAT=qwen/qwen3.8-flash    # 主链 purpose=chat；目录 default 仍为 DeepSeek
LINGQU_PROFILE_MUSE=deepseek/deepseek-v4-pro
LINGQU_FALLBACK_CHAIN=qwen/qwen4-max,glm/glm-5.3
AGENT_LLM_BACKEND=lingqu                  # lingqu（默认）| direct（备用，走 llm_provider.py）
AGENT_LLM_MODEL=qwen3.8-flash             # direct 备用通道的模型 id
LINGQU_FALLBACK_ENABLED=0          # 关闭故障 fallback
LINGQU_SELECTION_PATH=...          # 可选，持久化 active profile 的 JSON
LINGQU_CATALOG_PATH=...            # 可选，覆盖目录文件
LINGQU_TIMEOUT_S=30
```

密钥只从环境/Infisical 注入；`doctor` 只显示 `credential_source` 与 sha256 前 8 位。
