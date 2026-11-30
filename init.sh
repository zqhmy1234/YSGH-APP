#!/bin/bash
set -e

echo "=== 忆述光华 Harness 初始化 ==="
SCRIPT_DIR="${BASH_SOURCE[0]%/*}"
if [ "$SCRIPT_DIR" = "${BASH_SOURCE[0]}" ]; then
  SCRIPT_DIR=.
fi
cd "$SCRIPT_DIR"

# 1. Harness 文件检查（当前状态唯一来源 = STATE.md）
echo "--- 检查 harness 文件 ---"
for f in AGENTS.md STATE.md feature_list.json session-handoff.md init.sh; do
  if [ -f "$f" ]; then
    echo "  OK  $f"
  else
    echo "  MISSING  $f"
    MISSING=1
  fi
done

# 2.5 STATE.md 新鲜度（软告警，不阻断）—— 与 init.ps1 对等
echo "--- STATE.md 新鲜度 ---"
if [ -f STATE.md ]; then
  STATE_DATE=$(grep -oE '最后更新[^0-9]*[0-9]{4}-[0-9]{2}-[0-9]{2}' STATE.md | head -1 | grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2}')
  HEAD_DATE=$(git log -1 --format=%cs 2>/dev/null || echo "")
  if [ -z "$STATE_DATE" ]; then
    echo "  WARN   STATE.md 缺『最后更新: YYYY-MM-DD』行"
  elif [ -n "$HEAD_DATE" ] && [ "$STATE_DATE" \< "$HEAD_DATE" ]; then
    echo "  WARN   STATE.md 最后更新 $STATE_DATE 早于最新提交 $HEAD_DATE —— 状态可能已漂移"
  else
    echo "  OK  STATE.md 最后更新 $STATE_DATE"
  fi
else
  echo "  WARN   STATE.md 不存在（当前状态无唯一载体）"
fi

# 3. Git 状态
echo "--- Git 状态 ---"
if [ -d .git ]; then
  git status --short
  echo "  Git 仓库存在（$(git branch --show-current 2>/dev/null || echo 'no branch')）"
else
  echo "  WARN: 非 Git 仓库"
fi

if [ "$MISSING" = "1" ]; then
  echo "!!! 初始化失败：存在缺失文件"
  exit 1
fi

echo "=== 初始化通过 ==="
echo ""
echo "下一步："
echo "1. 读 STATE.md —— 唯一「当前状态」（正在做什么 / 下一步 / 阻塞 / 关键数字）"
echo "2. 读 STATE.md 的「正在做什么 / 下一步 / 环境陷阱」"
echo "3. 读 feature_list.json 看特性状态（允许并行 in-progress，但每条须交代余项）"
echo "4. 完成前重跑本脚本 + python scripts/review_agent.py --full 验证"
