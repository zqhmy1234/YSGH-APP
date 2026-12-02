#!/bin/bash
# 一键起"应用层"：embedding → backend → agent → worker（复用已存在的 postgres/redis/qdrant/minio）。
#
# 为什么需要这个脚本（2026-11-30 逐项踩坑后固化）：
#   1) 运行栈原本来自 `deploy/compose.agent-v3.yml`，该文件已在 a233616 删除 ⇒ 容器成了孤儿，
#      `docker compose up` 无法重建。
#   2) 手敲 `docker run` 每漏一个参数都会崩，本轮各崩过一次：
#      · --add-host host.docker.internal:host-gateway → agent 连不上 LLM 网关
#      · AGENT_BACKEND_BASE_URL → 客户端回落 127.0.0.1:8010（容器内指向自己）
#      · AGENT_SERVICE_TOKEN → 内部调用全 401
#      · --network-alias agent-v3 → 后端按旧服务名解析不到 agent
#      · 漏起 embedding → 后端自己加载 BGE-M3，在 6GB 的 Colima 里被 OOM 杀掉（Exited 137）
#   3) **顺序**也重要：embedding 预热约 10s，后端在它 ready 之前收到搜索请求会"回退本地模型"，
#      一样撑爆内存。所以必须等 embedding /health 200 再起 backend。
#
# 用法：
#   ./deploy/up-app-tier.sh            # 用现有镜像起
#   ./deploy/up-app-tier.sh --build    # 先增量构建再起
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NET="${YISHU_NET:-yishu-v3_default}"
BE_IMG="${YISHU_BE_IMAGE:-yishu-backend:new}"
AG_IMG="${YISHU_AG_IMAGE:-yishu-agent:new}"

need() { command -v "$1" >/dev/null || { echo "缺少命令：$1" >&2; exit 1; }; }
need docker

wait_http() {  # wait_http <url> <秒> <名字>
  local url="$1" limit="${2:-60}" name="$3" i code
  for ((i = 0; i < limit; i += 2)); do
    sleep 2
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "$url" || true)"
    [ "$code" = "200" ] && { echo "  $name 就绪（$((i + 2))s）"; return 0; }
  done
  echo "  $name 超时未就绪：$url" >&2
  return 1
}

# ── 构建（可选）：以当前镜像为底座覆盖源码，不依赖外网拉基础镜像 ──────────
if [ "${1:-}" = "--build" ]; then
  echo "[0/6] 增量构建 backend / agent"
  cat > "$REPO/deploy/.tmp-backend.Dockerfile" <<'DOCKER'
FROM yishu-backend:new
USER root
WORKDIR /app
RUN rm -rf /app/app
COPY backend/ ./
COPY scripts/init_db.py /app/init_db.py
RUN chmod -R a+rX /app/app /app/init_db.py
USER appuser
DOCKER
  cat > "$REPO/deploy/.tmp-agent.Dockerfile" <<'DOCKER'
FROM yishu-agent:new
USER root
WORKDIR /app
COPY agent/src/ ./src/
COPY agent/config/ ./config/
RUN chmod -R a+rX /app/src /app/config
USER appuser
DOCKER
  docker build -q -f "$REPO/deploy/.tmp-backend.Dockerfile" -t "$BE_IMG" "$REPO"
  docker build -q -f "$REPO/deploy/.tmp-agent.Dockerfile" -t "$AG_IMG" "$REPO"
  rm -f "$REPO/deploy/.tmp-backend.Dockerfile" "$REPO/deploy/.tmp-agent.Dockerfile"
fi

# ── 共享密钥：环境变量 > /tmp/be.env > 运行中的 backend 容器 ──────────────
SHARED_TOKEN="${AGENT_SERVICE_TOKEN:-}"
if [ -z "$SHARED_TOKEN" ] && [ -f /tmp/be.env ]; then
  SHARED_TOKEN="$(grep '^AGENT_SERVICE_TOKEN=' /tmp/be.env | tail -1 | cut -d= -f2- || true)"
fi
if [ -z "$SHARED_TOKEN" ]; then
  SHARED_TOKEN="$(docker exec yishu-v3-backend printenv AGENT_SERVICE_TOKEN 2>/dev/null || true)"
fi
if [ -z "$SHARED_TOKEN" ]; then
  echo "拿不到 AGENT_SERVICE_TOKEN：请 export AGENT_SERVICE_TOKEN=... 或提供 /tmp/be.env" >&2
  exit 1
fi

echo "[1/6] 起 embedding（共享嵌入服务；后端不再自己加载 BGE-M3）"
docker rm -f yishu-embedding >/dev/null 2>&1 || true
docker run -d --name yishu-embedding --network "$NET" --network-alias embedding \
  --restart unless-stopped --memory 3g \
  -p 127.0.0.1:8020:8020 \
  --env-file /tmp/be.env \
  -e "EMBEDDING_SERVICE_URL=" \
  -v "$REPO/backend/models:/app/models:ro" \
  --entrypoint python3 "$BE_IMG" -m app.services.embedding_server --host 0.0.0.0 --port 8020 >/dev/null
wait_http "http://127.0.0.1:8020/health" 90 embedding || true

echo "[2/6] 起 backend（等 embedding ready 之后，避免回退本地模型撑爆内存）"
docker rm -f yishu-v3-backend >/dev/null 2>&1 || true
docker run -d --name yishu-v3-backend --network "$NET" --network-alias backend \
  --restart unless-stopped --memory 3g \
  -p 127.0.0.1:8010:8010 \
  --env-file /tmp/be.env \
  -e "AGENT_SERVICE_TOKEN=$SHARED_TOKEN" \
  -e "EMBEDDING_SERVICE_URL=http://embedding:8020" \
  -v "$REPO/backend/models:/app/models:ro" \
  "$BE_IMG" >/dev/null
wait_http "http://127.0.0.1:8010/healthz" 60 backend

echo "[3/6] 起 agent"
docker rm -f yishu-v3-agent >/dev/null 2>&1 || true
docker run -d --name yishu-v3-agent --network "$NET" --restart unless-stopped --memory 1g \
  --network-alias agent --network-alias agent-v3 \
  --add-host host.docker.internal:host-gateway \
  -p 127.0.0.1:8300:8300 \
  --env-file /tmp/ag.env \
  -e "AGENT_SERVICE_TOKEN=$SHARED_TOKEN" \
  -e "AGENT_BACKEND_TOKEN=$SHARED_TOKEN" \
  -e "AGENT_BACKEND_BASE_URL=http://backend:8010" \
  -v "$REPO/deploy/data/agent-v3/agent:/data" \
  "$AG_IMG" /app/.venv/bin/uvicorn main:app --app-dir src --host 0.0.0.0 --port 8300 >/dev/null
wait_http "http://127.0.0.1:8300/health" 60 agent

echo "[4/6] 起 worker（镜像里只有 python3，没有 python）"
docker rm -f yishu-v3-worker >/dev/null 2>&1 || true
docker run -d --name yishu-v3-worker --network "$NET" --restart unless-stopped --memory 1g \
  --env-file /tmp/be.env \
  -v "$REPO/backend/models:/app/models:ro" \
  "$BE_IMG" python3 -m app.workers.worker high low >/dev/null

echo "[5/6] LLM 网关"
if [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 http://127.0.0.1:4001/health/liveliness || true)" = "200" ]; then
  echo "  网关在跑"
else
  echo "  ⚠️ 网关未运行；虚拟 key 需要数据库版镜像，见 deploy/litellm-gateway/README.virtual-keys.md" >&2
fi

echo "[6/6] 汇总"
be="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8010/healthz || true)"
ag="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8300/health || true)"
em="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8020/health || true)"
gw="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:4001/health/liveliness || true)"
echo "  embedding=$em backend=$be agent=$ag gateway=$gw"
[ "$be" = "200" ] && [ "$ag" = "200" ] && [ "$em" = "200" ]
