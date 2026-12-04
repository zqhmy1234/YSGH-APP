# 忆述光华 Harness 初始化（Windows PowerShell 版，等价于 init.sh）
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "=== 忆述光华 Harness 初始化 ==="

# 1. Harness 文件检查（当前状态唯一来源 = STATE.md）
$missing = $false
Write-Host "--- 检查 harness 文件 ---"
foreach ($f in @(
    "AGENTS.md", "STATE.md", "feature_list.json", "progress.md", "session-handoff.md",
    "init.sh", "init.ps1"
  )) {
  if (Test-Path -LiteralPath $f -PathType Leaf) { Write-Host "  OK  $f" }
  else { Write-Host "  MISSING  $f"; $missing = $true }
}

# 2.5 STATE.md 新鲜度（**软告警，不阻断**）——2026-10-11 新增：
# 状态文件漂移是本项目最大的文档债（AGENTS.md 的「当前状态」曾停在 43 天前）。
# 这里只提示，不阻断：漂移要靠"每次启动都看得见"来治，而不是靠拦人。
Write-Host "--- STATE.md 新鲜度 ---"
if (Test-Path STATE.md) {
  $sm = Select-String -Path STATE.md -Pattern "最后更新[^0-9]*([0-9]{4}-[0-9]{2}-[0-9]{2})" | Select-Object -First 1
  $headDate = (git log -1 --format=%cs 2>$null)
  if ($sm) {
    $stateDate = $sm.Matches[0].Groups[1].Value
    if ($headDate -and $stateDate -lt $headDate) {
      Write-Host "  WARN   STATE.md 最后更新 $stateDate 早于最新提交 $headDate —— 状态可能已漂移，请更新 STATE.md" -ForegroundColor Yellow
    } else {
      Write-Host "  OK  STATE.md 最后更新 $stateDate"
    }
  } else {
    Write-Host "  WARN   STATE.md 缺『最后更新: YYYY-MM-DD』行" -ForegroundColor Yellow
  }
} else {
  Write-Host "  WARN   STATE.md 不存在（当前状态无唯一载体）" -ForegroundColor Yellow
}

# 3. Git 状态
Write-Host "--- Git 状态 ---"
if (Test-Path .git) {
  git status --short
  Write-Host "  Git 仓库存在"
} else {
  Write-Host "  WARN: 非 Git 仓库"
}

if ($missing) {
  Write-Host "!!! 初始化失败：存在缺失文件" -ForegroundColor Red
  exit 1
}

Write-Host "=== 初始化通过 ==="
Write-Host ""
Write-Host "下一步："
Write-Host "1. 读 STATE.md —— 唯一「当前状态」（正在做什么 / 下一步 / 阻塞 / 关键数字）"
Write-Host "2. 改 Agent 前读 docs/harness/目标Harness设计_v2.md"
Write-Host "3. 读 feature_list.json 看特性状态（允许并行 in-progress，但每条须交代余项）"
Write-Host "4. 完成前重跑本脚本 + python scripts/review_agent.py --full 验证"
