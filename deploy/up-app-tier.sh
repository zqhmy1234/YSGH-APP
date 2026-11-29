#!/bin/bash
# 一键起"应用层"三件套：backend / agent / worker（复用已存在的 postgres/redis/qdrant/minio）。
#
# 为什么需要这个脚本（2026-11-30 实测踩坑）：
#   1) 运行栈原本来自 `deploy/compose.agent-v3.yml`，该文件已在 a233616 删除 ⇒ 容器成了孤儿，
#      `docker compose up` 无法重建。
#   2) 手敲 `docker run` 会漏参数，本轮就因为漏掉下面每一项各崩一次：
#      · --add-host host.docker.internal:host-gateway → agent 连不上 LLM 网关（Name or service not known）
#      · AGENT_BACKEND_BASE_URL → 客户端回落 127.0.0.1:8010，容器内指向自己，所有记忆工具 network 失败
#      · AGENT_SERVICE_TOKEN → 内部调用全 401
#      · --network-alias agent-v3 → 后端按旧服务名解析不到 agent
#   3) 镜像构建受 Docker 守护进程代理限制（详见 docs/lessons.md），这里支持"增量构建"。
#
# 用法：
#   ./deploy/up-app-tier.sh            # 用现有镜像直接起
#   ./deploy/up-app-tier.sh --build    # 先增量构建再起
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NET="${YISHU_NET:-yishu-v3_default}"
PG="${YISHU_PG:-yishu-v3-postgres}"
BE_IMG="${YISHU_BE_IMAGE:-yishu-backend:new}"
AG_IMG="${YISHU_AG_IMAGE:-yishu-agent:new}"

need() { command -v "$1" >/dev/null || { echo "缺少命令：$1" >&2; exit 1; }; }
need docker

# ── 构建（可选）：以当前镜像为底座覆盖源码，不依赖外网拉基础镜像 ──────────
if [ "${1:-}" = "--build" ]; then
  echo "[1/4] 增量构建 backend / agent"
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

# ── 环境：后端共享密钥即 agent 的入站/出站密钥 ──────────────────────────
# 共享密钥来源优先级：环境变量 > 已导出的 env 文件 > 正在运行的 backend 容器。
# 不能只依赖容器：脚本本身就要用来"把 backend 起来"，那时容器还不存在（本轮实测踩到）。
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

echo "[2/4] 起 backend"
docker rm -f yishu-v3-backend >/dev/null 2>&1 || true
docker run -d --name yishu-v3-backend --network "$NET" --network-alias backend \
  -p 127.0.0.1:8010:8010 \
  --env-file /tmp/be.env \
  -e "AGENT_SERVICE_TOKEN=$SHARED_TOKEN" \
  -v "$REPO/backend/models:/app/models:ro" \
  "$BE_IMG" >/dev/null

echo "[3/4] 起 agent"
docker rm -f yishu-v3-agent >/dev/null 2>&1 || true
docker run -d --name yishu-v3-agent --network "$NET" \
  --network-alias agent --network-alias agent-v3 \
  --add-host host.docker.internal:host-gateway \
  -p 127.0.0.1:8300:8300 \
  --env-file /tmp/ag.env \
  -e "AGENT_SERVICE_TOKEN=$SHARED_TOKEN" \
  -e "AGENT_BACKEND_TOKEN=$SHARED_TOKEN" \
  -e "AGENT_BACKEND_BASE_URL=http://backend:8010" \
  -v "$REPO/deploy/data/agent-v3/agent:/data" \
  "$AG_IMG" /app/.venv/bin/uvicorn main:app --app-dir src --host 0.0.0.0 --port 8300 >/dev/null

echo "[4/4] 起 worker（注意：镜像里只有 python3，没有 python）"
docker rm -f yishu-v3-worker >/dev/null 2>&1 || true
docker run -d --name yishu-v3-worker --network "$NET" --env-file /tmp/be.env \
  -v "$REPO/backend/models:/app/models:ro" \
  "$BE_IMG" python3 -m app.workers.worker high low >/dev/null

echo "[5/5] 等健康检查"
for i in $(seq 1 30); do
  sleep 2
  be=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 http://127.0.0.1:8010/healthz || true)
  ag=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 http://127.0.0.1:8300/health || true)
  [ "$be" = "200" ] && [ "$ag" = "200" ] && { echo "backend=$be agent=$ag 就绪"; exit 0; }
done
echo "超时：backend=$be agent=$ag（看 docker logs yishu-v3-backend / yishu-v3-agent）" >&2
exit 1
