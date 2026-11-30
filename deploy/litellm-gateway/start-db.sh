#!/usr/bin/env bash
# 起 LiteLLM 网关（数据库模式，支持虚拟 key）。
#
# 为什么不用本地 pip 版：本地 litellm 1.89.7 开库模式会缺 prisma 客户端
# （`prisma.builder` 不存在），只能用官方镜像。详见 README.virtual-keys.md。
#
# 两个关键环境变量：
#   DATABASE_URL                  —— 虚拟 key 必须落库，没有它只能有一把 master key
#   LITELLM_LOCAL_MODEL_COST_MAP  —— 用镜像内置的价格表，**禁止启动时去 GitHub 拉**。
#       实测：不设它，启动会去 raw.githubusercontent.com 拉 model_prices_and_context_window.json，
#       超时重试 3 次（每次 4~10s），首个 LLM 请求因此从 4s 变成 11~16s。
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="$REPO/deploy/litellm-gateway/.env"
[[ -f "$ENV_FILE" ]] || { echo "缺少 $ENV_FILE" >&2; exit 1; }

set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

: "${LITELLM_MASTER_KEY:?缺少 LITELLM_MASTER_KEY}"
: "${DEEPSEEK_API_KEY:?缺少 DEEPSEEK_API_KEY}"

docker rm -f yishu-litellm >/dev/null 2>&1 || true
docker run -d --name yishu-litellm \
  --network yishu-v3_default --restart unless-stopped \
  -p 4001:4001 \
  -e "LITELLM_MASTER_KEY=$LITELLM_MASTER_KEY" \
  -e "DEEPSEEK_API_KEY=$DEEPSEEK_API_KEY" \
  -e "DASHSCOPE_API_KEY=${DASHSCOPE_API_KEY:-}" \
  -e "DASHSCOPE_BASE_URL=${DASHSCOPE_BASE_URL:-}" \
  -e "DATABASE_URL=postgresql://postgres:${POSTGRES_PASSWORD:-local-v3-only}@postgres:5432/litellm?schema=public" \
  -e "REDIS_URL=redis://redis:6379/0" \
  -e "LITELLM_LOCAL_MODEL_COST_MAP=True" \
  -v "$REPO/deploy/litellm-gateway/config.with-db.yaml:/app/config.yaml:ro" \
  ghcr.io/berriai/litellm-database:main-latest \
  --config /app/config.yaml --host 0.0.0.0 --port 4001 >/dev/null

for i in $(seq 1 40); do
  sleep 2
  if [[ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 http://127.0.0.1:4001/health/liveliness || true)" == "200" ]]; then
    echo "网关就绪（$((i * 2))s）"
    exit 0
  fi
done
echo "网关启动超时，看 docker logs yishu-litellm" >&2
exit 1
