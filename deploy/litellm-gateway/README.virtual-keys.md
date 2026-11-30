# LiteLLM 虚拟 Key（本机已启用，2026-11-30）

## 现在是什么状态

本机网关以**数据库模式**运行在 `127.0.0.1:4001`，用官方镜像
`ghcr.io/berriai/litellm-database:main-latest`，数据落在 Postgres 的 `litellm` 库。

- 客户端拿到的是**虚拟 key**（`/key/generate` 签发，可设模型白名单、预算、有效期、别名）
- 上游真实 key（DeepSeek / DashScope）只存在于网关进程环境里，不下发到任何客户端
- 每次调用可在 `/key/info` 查消耗；超预算自动拒绝

已验证：用 `key_alias=yishu-client-2` 的虚拟 key，走「后端 → agent → 网关 → qwen3.8-flash
→ 工具循环 → 落库」，HTTP 200，记忆写入 `事件 / 疲惫 / ["工作"]`。

## 怎么起

```bash
MK=$(grep '^LITELLM_MASTER_KEY=' deploy/litellm-gateway/.env | cut -d= -f2)
docker run -d --name yishu-litellm --network yishu-v3_default -p 4001:4001 \
  -e LITELLM_MASTER_KEY="$MK" \
  -e DEEPSEEK_API_KEY=... -e DASHSCOPE_API_KEY=... -e DASHSCOPE_BASE_URL=... \
  -e DATABASE_URL='postgresql://postgres:<pwd>@postgres:5432/litellm?schema=public' \
  -e REDIS_URL='redis://redis:6379/0' \
  -v "$PWD/deploy/litellm-gateway/config.with-db.yaml:/app/config.yaml:ro" \
  ghcr.io/berriai/litellm-database:main-latest --config /app/config.yaml --host 0.0.0.0 --port 4001
```

签发一把 key：

```bash
curl -X POST http://127.0.0.1:4001/key/generate \
  -H "Authorization: Bearer $MK" -H 'Content-Type: application/json' \
  -d '{"models":["qwen3.8-flash"],"max_budget":2,"user_id":"yishu-app","key_alias":"client-1","duration":"30d"}'
```

## 两个必须知道的坑（都实测过）

1. **不要用本地 pip 版开数据库模式**。本地 `litellm[proxy]` 1.89.7 缺 prisma 客户端：
   先报 `prisma CLI neither on PATH nor importable`，装 `prisma` + `prisma[client]` 生成后
   又报 `ModuleNotFoundError: prisma.builder`（与 litellm 期望的生成布局不匹配）。
   **直接上官方 `litellm-database` 镜像**，它自带可用的 prisma。

2. **官方镜像会丢 `reasoning_content`**。DeepSeek 思考模式要求多轮里把上一轮
   `reasoning_content` 原样回传；官方镜像在工具循环的第二轮把它丢了，DeepSeek 返回
   400 `The reasoning_content in the thinking mode must be passed back`。
   本机 1.89.7 没这个问题 ⇒ 是版本行为差异。

   **当前处置**：agent 走 `qwen3.8-flash`（无此约束），并关掉思考
   （`AGENT_ENABLE_THINKING=false`）。若必须用 DeepSeek 且要思考，需要把 agent 的
   工具循环改成回传 `reasoning_content`，或把网关降回 1.89.x。

3. **`enable_thinking` 的配置优先级**：走环境变量分支时，
   `chat_service.py` 读的是 `AGENT_ENABLE_THINKING`（默认 **true**），
   **不看** `agent_llm_config.json` 里的同名键。改 JSON 无效，必须设环境变量。

## 4. 启动时别让它去 GitHub 拉价格表（本轮踩坑）

不设 `LITELLM_LOCAL_MODEL_COST_MAP=True` 时，网关启动会去
`raw.githubusercontent.com` 拉 `model_prices_and_context_window.json`，**超时重试 3 次**
（每次 4~10s）。表现不是"启动失败"，而是**第一个 LLM 请求莫名其妙变成 11~16 秒**——
很容易误判成模型慢。

```bash
-e LITELLM_LOCAL_MODEL_COST_MAP=True
```

镜像里自带价格表，本地用够了。已固化进 `start-db.sh`。

## 5. 端口必须发布到 0.0.0.0（不是 loopback）

agent 跑在容器里，经 `host.docker.internal` 访问宿主机；在 Colima 下它解析到 VM 侧地址
（如 `192.168.5.2`），该地址在宿主机 `ifconfig` 里并不存在。因此网关若只绑 loopback
（或只发布到 `127.0.0.1`），容器侧会 `Connection refused`——表现为 agent 长期
`degraded_ports: ["llm"]`，而宿主机上 `curl 127.0.0.1:4001` 却是通的。

`start-db.sh` 用 `-p 4001:4001`（等价 0.0.0.0），代价是端口暴露到局域网；所有请求仍需
`LITELLM_MASTER_KEY` 或虚拟 key，无 key 一律 401。
