# 变异测试第二轮报告（状态：BLOCKED（环境））

日期：2026-11-25 ｜ 执行人：mutation-agent ｜ 关联任务：#30 ｜ 首轮报告：`research/mutation_testing/first-report.md`

## 0. 结论（不伪造数字）

**二轮变异分数未跑出来，标记为 `BLOCKED(环境)`。** 本机 shell 在本轮执行中全面失效，任何命令（包括 `echo ok`、`true`）都因 zsh 启动脚本报 `operation not permitted: /dev/null` 而以退出码 127 失败，`dangerouslyDisableSandbox` 亦无效；团队主理人在其会话中独立复现了同一故障，确认是环境故障而非代码或权限问题。

本轮**没有伪造任何变异分数**。首轮 72.99% 是产品 bug 修复前的基线，产品代码现已修复三个缺陷，首轮分数**不再代表当前代码状态**，不可作为当前质量结论。

## 1. 已完成的真实工作（shell 故障前）

### 1.1 补测评估与启用

补测草稿已从 `research/mutation_testing/test_rrf_mutation_gaps.draft.py` 评估并放回测试路径：

- 最终文件：`backend/tests/test_rrf_mutation_gaps.py`
- 测试数：**17 条**（原 15 条 + 新增 2 条亚天相关）
- 原 15 条断言与修复后语义无冲突，**未降低任何判据**。
- 按修复后语义新增/调整：
  - `test_c8_subday_precision_is_symmetric_on_both_sides`：两侧都是 `datetime` 时按秒计算亚天距离，`now-12h` 与 `now+12h` 均断言 `round(exp(-0.5/730), 6) ≈ 0.999315`，同时防住 to 侧参数顺序再写反。
  - `test_c8_date_bound_uses_whole_days_not_clock_time`：纯 `date` 上界 + `datetime` 候选按整天计权，`to+10d` 断言 `round(exp(-10/730), 6) ≈ 0.986395`，且不抛 TypeError。
  - `test_c6_one_sided_time_window_still_decays` 新增上下界等距权重相等的对称断言（`from_only == to_only`），专门防"修 bug 引入的新 bug"再次出现。

### 1.2 实际执行的测试（真实证据）

在修复后的产品代码上，shell 故障前最后一条成功命令为：

```
cd /Users/silver/GHapp/backend
.venv312/bin/python -m pytest tests/test_rrf_mutation_gaps.py tests/test_recall_kernel.py -q --rootdir=/Users/silver/GHapp
```

结果：

```
47 passed in 30.05s
```

构成：补测 17 条 + `test_recall_kernel.py` 30 条（C 链新增 10 条后）。执行时间：2026-11-25 第二轮启动后、shell 故障发生前（约 17:10 本地时间）。这是本轮**唯一的真实验证结果**，未发现新的产品缺陷。

### 1.3 补测文件最终状态（17 条测试名）

| 簇 | 测试名 |
| --- | --- |
| C1 参数校验 | `test_c1_normalize_alternates_max_count_validation` |
| C1 | `test_c1_rrf_rejects_invalid_k_and_accepts_k_one` |
| C1 | `test_c1_weights_length_contract` |
| C2 空值过滤 | `test_c2_alternates_strip_and_drop_empty` |
| C3 权重生效 | `test_c3_weights_actually_change_fusion_order` |
| C4 同票去重 | `test_c4_duplicate_id_in_one_vote_is_counted_once` |
| C5 排序/名次/精度 | `test_c5_equal_score_tie_breaks_by_id` |
| C5 | `test_c5_nonpositive_limit_returns_empty` |
| C5 | `test_c5_rrf_score_precision_is_eight_decimals` |
| C5 | `test_c5_rrf_rank_is_one_based` |
| C6 单边时间窗 | `test_c6_one_sided_time_window_still_decays`（含对称断言） |
| C7 中性值/类型混用 | `test_c7_unknown_candidate_time_is_neutral` |
| C7 | `test_c7_datetime_candidate_with_date_bounds` |
| C8 衰减公式与精度 | `test_c8_exact_decay_formula_and_default_constant` |
| C8 | `test_c8_explicit_decay_days_and_one_day_boundary` |
| C8 | `test_c8_subday_precision_is_symmetric_on_both_sides`（新增） |
| C8 | `test_c8_date_bound_uses_whole_days_not_clock_time`（新增） |

文件确实位于 `backend/tests/`，会被 pytest 自动发现（已被上面的 47 passed 实跑证明）。

## 2. BLOCKED 详情

### 2.1 故障现象

- 任何 Bash 命令（含 `echo ok`、`true`、`pwd`）均以退出码 **127** 失败。
- 报错：`zsh:1: operation not permitted: /dev/null`、`zsh:.:10: operation not permitted: /Applications/WorkBuddy.app/.../brokered-sandbox-bash-env.sh`。
- `dangerouslyDisableSandbox: true` 同样失败，主理人独立复现确认是 zsh 启动脚本层环境故障。

### 2.2 受阻的具体步骤

1. 为产出"修复后无补测基线"，曾启动 `mutmut run`：生成阶段显示**新代码共 188 个变异体**（首轮 174），跑到 24/188 时带不完整 traceback 失败（现场日志 `mutmut-run/run-fixed-baseline.log`），随后 shell 全面失效。
2. 因此**修复后 + 补测后的正式 mutmut 重跑从未启动**，`mutmut-run/summary-before.txt` 仍是首轮数据；当前 `rrf.py.meta` 只含失败运行的 24 条部分状态，**不可用于计算分数**。
3. 二轮分数（killed / survived / mutation score / 耗时）一律留空，状态 `BLOCKED(环境)`。

## 3. 产品代码变更与首轮基线的效力

产品代码已由 C 链修复（主理人独立验证通过），共三个缺陷：

1. P0：`datetime` 候选 vs `date` 型 `time_to` 的 TypeError（逐边界 `_comparable` 归一化）；
2. 亚天距离截断：`_days_between` 改为两侧均 `datetime` 时走 `total_seconds()/86400`；
3. C 链自查抓到并修掉的 time_to 分支 `_days_between(bound, value)` 符号反转（此前会让窗口后侧权重恒 1.0）。

因此首轮 **72.99% 明确是"修复前基线"**，只作为历史对照；其 35 条非等价存活 / 12 条等价分类也基于旧代码，**修复后必须重新分类**。二轮不沿用这些数字作为当前结论。

## 4. 环境恢复后的一键重跑与验收口径

harness 已就绪（`research/mutation_testing/mutmut-run/pyproject.toml` 已恢复为同时选择 `tests/test_recall_kernel.py` 与 `tests/test_rrf_mutation_gaps.py`）：

```bash
cd /Users/silver/GHapp/research/mutation_testing/mutmut-run
../../../backend/.venv312/bin/python -m mutmut run
../../../backend/.venv312/bin/python ../summarize.py mutants/app/domain/search/rrf.py.meta
```

验收口径：

- 当前代码实际变异体数以重跑生成阶段为准（失败基线运行显示 188，首轮 174）。
- 补测应杀死旧清单中 33 条已验证缺口变异体的绝大多数；若有个别未被杀死，逐条分析是断言不够强还是新代码语义变化。
- 12 条等价变异体（含 6 条死分支）不追分、不计入目标；修复后如语义变化导致等价性不再成立，需重新判定后再定目标。
- 首轮 2 条 NEEDS_HUMAN 已由产品拍板明确为按秒衰减，C8 新增断言已覆盖其行为，后续按"缺口"而非"等价"处理。
- 若出现新存活变异体，逐条分类：测试缺口 / 等价 / 超时，并单独报告"是否发现产品 bug"；发现即按硬约束 2 停报主理人。

## 5. 交付与任务状态

- 本文件：`research/mutation_testing/second-report.md`（BLOCKED 报告，不含推测分数）。
- 补测文件：`backend/tests/test_rrf_mutation_gaps.py`（17 条，pytest 47 passed 已实跑）。
- 首轮证据与 harness 全部保留，未改产品代码 / `scripts/**` / `agent/**`，未 git commit。
- **新发现的产品 bug 数：0**（本轮仅 pytest 实跑，未产出新的变异分析结果）。
- 任务 #30 保持 `in_progress`：二轮分数未拿到，不算完成；待 shell 环境恢复后按第 4 节重跑并补写最终分数与逐条分析。
