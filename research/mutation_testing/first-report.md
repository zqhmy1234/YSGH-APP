# 变异测试首份报告（试点：RRF 纯函数）

日期：2026-11-25 ｜ 执行人：mutation-agent ｜ 工具：**mutmut 3.8.1** ｜ 试点模块：`backend/app/domain/search/rrf.py`

## 0. 一句话结论

**修 bug 前基线：174 个变异体中 127 被杀死、47 存活，变异分数 72.99%；47 条存活逐条分类为 35 条非等价存活（33 条测试缺口 + 2 条 NEEDS_HUMAN）、12 条等价变异体、0 条超时/不可判。** 逐条核查过程中发现 **2 个真产品缺陷（P0 TypeError + 亚天/上界衰减错误）**，已转 C 链；按主理人指令，**补测与重跑分数全部暂停，留待产品代码修复后的第二轮**。

## 1. 工具选择与环境

| 项 | 结果 |
| --- | --- |
| 首选工具 | `mutmut 3.8.1`（Python 生态主流、libcst AST 改写、原生支持 pytest） |
| 安装命令 | `uv pip install --python backend/.venv312/bin/python mutmut` |
| 安装结果 | **成功**。连带安装 `libcst==1.9.0`、`linkify-it-py==2.2.0`、`mdit-py-plugins==0.7.0`、`setproctitle==1.3.8`、`textual==8.2.8` |
| 关于网络 | 首次前台调用因 120s 工具超时被 SIGTERM，误以为被沙箱阻断；用 `UV_HTTP_TIMEOUT=8` 重试后 25ms 完成安装。**不是网络阻断，无需退方案**，未使用 cosmic-ray 或自研脚本 |
| 验证 | `backend/.venv312/bin/python -c "import mutmut"` 正常；`mutmut --version` = 3.8.1 |

## 2. 试点范围与复现方式

- **被测模块**：`backend/app/domain/search/rrf.py`（RRF k=60、alternates 独立投票、双列截断、列内精排、时间软权重；纯函数、无 DB/LLM）。
- **测试选择**：`backend/tests/test_recall_kernel.py`（基线 `17 passed`，约 30s，其中 6 条直接调用 rrf.py 的纯函数）。
- **未选 `test_rrf_parameterization.py` 的原因**：该文件测的是 `app.infra.vector_store.VectorStore._rrf_fuse`，是另一份 RRF 实现，导入路径不经过本次试点模块；纳入它不会提高本模块的真实变异分数（已作为扩展建议列出）。
- **不排除难杀变异体**：配置 `mutate_only_covered_lines = false`，174 个变异体全部参跑；未加任何 `# mutmut: skip` 之类的豁免。
- **工作目录**：`research/mutation_testing/mutmut-run/`，其中 `pyproject.toml` 的 `[tool.mutmut]` 配置指向 `app/domain/search/rrf.py`；`app/`、`tests/`、`conftest.py` 用 symlink 指向 backend 真身，mutmut 运行时复制到 `mutants/` 下，不改产品代码。

复现命令：

```bash
cd research/mutation_testing/mutmut-run
../../../backend/.venv312/bin/python -m mutmut run
../../../backend/.venv312/bin/python ../summarize.py mutants/app/domain/search/rrf.py.meta
../../../backend/.venv312/bin/python -m mutmut show <mutant-name>
```

## 3. 首份分数

| 指标 | 数值 |
| --- | --- |
| 变异体总数 | 174 |
| killed | 127 |
| survived | 47 |
| suspicious / timeout / not_checked | 0 / 0 / 0 |
| **变异分数（修 bug 前基线）** | **127 / (127 + 47) = 72.99%** |
| 生成耗时 | 30.2s |
| 全轮耗时 | 约 3m45s（1.22 mutations/s） |
| 失败模式 | 无环境性超时；存活均可复现 |

原始产物：`mutmut-run/summary-before.txt`、`mutmut-run/survivors-before.diff`（47 条完整 diff）、`mutmut-run/run-before.log`、`mutants/app/domain/search/rrf.py.meta`。

## 4. 存活变异体逐条分析（47 条）

分类口径：**缺口** = 变异后语义与契约不同且当前 17 条测试无法发现；**等价** = 所有合法输入下输出不变，无需补测；**不可判** = 环境原因。表中"建议测试"是待补测试名与关键断言（尚未写入代码，等主理人裁决）。

### 4.1 normalize_alternates（5 条，全部为缺口）

| 变异体 | 变异内容 | 判定 | 理由 / 建议测试 |
| --- | --- | --- | --- |
| `x_normalize_alternates__mutmut_1` | `max_count < 0 or > 6` → `and` | 缺口 | 越界值永远不触发校验。`test_max_count_validation`：`pytest.raises(ValueError)` 覆盖 `max_count=-1` 与 `7` |
| `__mutmut_2` | `< 0` → `<= 0` | 缺口 | `max_count=0`（合法上限）被误拒。同一测试断言 `normalize_alternates(["a"], max_count=0) == []` |
| `__mutmut_3` | `< 0` → `< 1` | 缺口 | 同上，0 被误拒。同一测试覆盖 |
| `__mutmut_5` | `ValueError(消息)` → `ValueError(None)` | 缺口（低危） | 错误契约里的诊断信息丢失。断言 `"上限" in str(exc.value)` |
| `__mutmut_11` | `(raw or "")` → `(raw or "XXXX")` | 缺口 | 空串/None 被变成幽灵改写词，破坏"去空"。`test_alternates_strip_and_drop_empty`：`normalize_alternates(["", None, "  ", " x "]) == ["x"]` |

### 4.2 rrf_fuse（15 条，全部为缺口）

| 变异体 | 变异内容 | 判定 | 理由 / 建议测试 |
| --- | --- | --- | --- |
| `x_rrf_fuse__mutmut_1` | `k <= 0` → `k < 0` | 缺口 | `k=0` 不再抛 ValueError 而是除零。`test_rrf_rejects_invalid_k`：`pytest.raises(ValueError)` 覆盖 `k=0,-1` |
| `__mutmut_2` | `k <= 0` → `k <= 1` | 缺口 | 合法 `k=1` 被误拒。同一测试断言 `rrf_fuse([["a"]], k=1)[0].rrf_score == 0.5` |
| `__mutmut_3` | `ValueError(消息)` → `ValueError(None)` | 缺口（低危） | 断言 `"k" in str(exc.value)` |
| `__mutmut_6` | `len(weights) != len(rankings)` → `==` | 缺口 | 长度一致反而抛错、不一致被放行。`test_weights_length_contract`：一致时正常返回、不一致时 `pytest.raises(ValueError)` |
| `__mutmut_7` | `ValueError(消息)` → `ValueError(None)` | 缺口（低危） | 断言 `"weights" in str(exc.value)`（源码消息用的是英文 weights） |
| `__mutmut_14` | `weights is None` → `(weights is None) or True` | 缺口（高危） | 传入 weights 被完全忽略，融合分不再受权重控制。`test_weights_change_fusion_score`：两票 `[["a"],["b"]]` 配 `weights=[0.0,1.0]`，断言 `b` 排第一且 `a.score == 0`、`b.score == 1/61` |
| `__mutmut_17` | `float(weights[i])` → `float(None)` | 缺口（高危） | 一旦传 weights 就 TypeError。同一 `test_weights_change_fusion_score` 即可杀死 |
| `__mutmut_26` | 重复 id 时 `continue` → `break` | 缺口（高危） | 票内重复导致后续候选被整段丢弃。`test_duplicate_id_in_one_vote_is_counted_once`：`rrf_fuse([["a","a","b"]])` 必须仍含 `b`，且 `b.rrf_rank == 2` |
| `__mutmut_27` | `seen_in_vote.add(cid)` → `add(None)` | 缺口（高危） | 去重失效，同一 id 可在一票内投两次。同一测试断言 `a.votes == 1`、`a.ranks == (1,)` |
| `__mutmut_30` | `scores.get(cid, 0.0)` → `get(None, 0.0)` | 缺口（高危） | 重复票的第二次贡献归零。同一测试断言 `a.rrf_score == round(1/61, 8)`而非 `1/61+1/62` |
| `__mutmut_52` | 同分 tie-break 从 `kv[0]`(id) 改成 `kv[1]`(score) | 缺口 | 破坏"同分按 id 排序保证确定性"契约。`test_equal_score_tie_breaks_by_id`：用**插入顺序与 id 顺序相反**的票 `rrf_fuse([["b"], ["a"]])`，断言 id 顺序为 `["a","b"]`（若用 `[["a"],["b"]]` 稳定排序恰好与 id 序一致，杀不死该变异体） |
| `__mutmut_59` | `max(0, limit)` → `max(1, limit)` | 缺口 | `limit<=0` 应返回空列表。`test_nonpositive_limit_returns_empty`：`limit=0/-1` 都为 `[]` |
| `__mutmut_74` | `round(score, 8)` → `round(score, 9)` | 缺口（低危精度） | 冻结精度被改。断言 `rrf_fuse([["a"]])[0].rrf_score == round(1/61, 8)` |
| `__mutmut_82` | 外层 `enumerate(ordered, 1)` → `enumerate(ordered, )`（start=0） | 缺口 | `rrf_rank` 变 0-based；现有精排测试只比较"冻结前后相等"，未断言绝对值。`test_rrf_rank_is_one_based`：`[x.rrf_rank for x in rrf_fuse([["a"],["b"]])] == [1,2]` |
| `__mutmut_83` | 外层 start 1 → 2 | 缺口 | 同上，同一测试覆盖 |

### 4.3 rerank_within_column（1 条）

| 变异体 | 变异内容 | 判定 | 理由 |
| --- | --- | --- | --- |
| `x_rerank_within_column__mutmut_12` | `return out[:limit] if limit is not None else out` → `if (limit is not None) or True` | **等价** | `limit=None` 时 `out[:None]` 与 `out` 是同一个列表切片（内容相同）；`limit` 非 None 时两分支条件同为真。任何输入下结果一致，不需补测。 |

### 4.4 time_proximity_weight（26 条：13 缺口 + 2 NEEDS_HUMAN + 11 等价）

关键判定依据：`datetime` 是 `date` 的子类，且 `value` 经归一化后必为 `date`/`datetime`，因此源码里 `isinstance(value, date)` **恒为 True**——`total_seconds()/86400` 的 else 分支是死分支；同时 `.days` 会对 datetime 的亚天距离截断取整。这两点决定了下面多条变异体的归类。

| 变异体 | 变异内容 | 判定 | 理由 / 建议测试 |
| --- | --- | --- | --- |
| `x_time_proximity_weight__mutmut_1` | 默认 `decay_days=730.0` → `731.0` | 缺口（低危） | 衰减常数是拍板值。精确断言 `time_proximity_weight(old, lo, hi) == round(exp(-365/730), 6)` |
| `__mutmut_2` | `from is None and to is None` → `or` | 缺口（高危） | 单边时间窗被误判成"无提示"，永远返回 1.0。`test_one_sided_time_window_still_decays` 同时覆盖 from-only 与 to-only |
| `__mutmut_3` | `from is None` → `from is not None` | 缺口（高危） | from-only 被当成中性。同一测试：`old` 权重必须 < 1.0 |
| `__mutmut_4` | `to is None` → `to is not None` | 缺口（高危） | to-only 被当成中性。同一测试：`future` 权重必须 < 1.0 |
| `__mutmut_7` | `taken_at is None` 返回 `1.0` → `2.0` | 缺口（高危） | 违反"权重 ∈ (0,1]"。`test_unknown_candidate_time_is_neutral`：断言 `== 1.0` |
| `__mutmut_12` | `value = value.date()` → `value = None` | 缺口 | datetime 候选 + date 边界时抛 TypeError。`test_datetime_candidate_with_date_bounds` 断言正常返回 (0,1] |
| `__mutmut_13` | `from is not None and value < from` → `or` | 缺口 | 单边 to-only 时比较 `value < None` 抛 TypeError。`test_one_sided_time_window_still_decays` 覆盖 |
| `__mutmut_15` | `value < from` → `value <= from` | **等价** | `value == from` 时 `(from - value).days == 0`，distance 仍为 0、权重仍为 1.0；其他区间不变 |
| `__mutmut_16` | `isinstance(value, date)` → `... and False`（from 侧恒走秒数分支） | **NEEDS_HUMAN** | 源码对 datetime/datetime 输入走 `.days`（亚天截断），变异后走秒数（保留小数），窗外 12 小时的权重由 1.0 变成 `exp(-0.5/730)`；设计文档未规定亚天精度，**不写测试固化**，已报主理人 |
| `__mutmut_17` | from 侧恒走 `.days`（`... or True`） | **等价** | `value` 必为 `date` 或其子类 `datetime`，源码本来就拿 `.days` 分支，恒等 |
| `__mutmut_19` | from 侧 else 分支 `/ 86400` → `* 86400` | **等价（死分支）** | else 分支在合法输入类型下不可达，改它不改变任何输出 |
| `__mutmut_20` | from 侧 else 分支 `from - value` → `from + value` | **等价（死分支）** | 同上 |
| `__mutmut_21` | from 侧 else 分支 `/ 86400` → `/ 86401` | **等价（死分支）** | 同上 |
| `__mutmut_22` | `to is not None and value > to` → `or` | 缺口 | 单边 from-only 时 `value > None` 抛 TypeError。`test_one_sided_time_window_still_decays` 覆盖 |
| `__mutmut_23` | `to is not None` → `to is None` | 缺口（高危） | to-only 窗口被忽略。同一单边测试覆盖 |
| `__mutmut_24` | `value > to` → `value >= to` | **等价** | `value == to` 时距离 0，两分支都返回 1.0 |
| `__mutmut_25` | to 侧恒走秒数分支（`and False`） | **NEEDS_HUMAN** | 同 `__mutmut_16`，只是发生在窗口之后一侧；不写测试固化 |
| `__mutmut_26` | to 侧恒走 `.days`（`or True`） | **等价** | 同 `__mutmut_17`，源码本来就拿 `.days` 分支 |
| `__mutmut_28` | to 侧 else 分支 `* 86400` | **等价（死分支）** | else 分支在合法输入类型下不可达 |
| `__mutmut_29` | to 侧 else 分支 `value + to` | **等价（死分支）** | 同上 |
| `__mutmut_30` | to 侧 else 分支 `/ 86401` | **等价（死分支）** | 同上 |
| `__mutmut_39` | `distance == 0.0` → `== 1.0` | 缺口（低危） | 恰好窗外 1 天时误返回 1.0。`test_exact_one_day_outside_window`：`== round(exp(-1/730), 6)` |
| `__mutmut_43` | `exp(-distance / max(...))` → `exp(-distance * max(...))` | 缺口（高危） | 衰减方向反转，权重趋 0。`test_exact_decay_formula` 覆盖 |
| `__mutmut_49` | `max(1.0, decay_days)` → `max(2.0, ...)` | 缺口 | 显式 `decay_days=0.5` 时行为不同。断言显式参数下的精确权重 |
| `__mutmut_62` | `min(1.0, weight)` → `min(2.0, weight)` | **等价** | `weight = exp(-distance / max(1.0, decay_days))`，distance ≥ 0 且分母 ≥ 1 ⇒ weight ≤ 1，两个 min 恒等 |
| `__mutmut_63` | `round(..., 6)` → `round(..., 7)` | 缺口（低危精度） | 精确 6 位断言覆盖 |

**附带发现（不改产品代码）**：`time_proximity_weight` 的 `total_seconds()/86400` 分支在声明的输入类型下不可达，属于产品代码里的死分支；本轮仅记录，未修。

### 4.5 汇总

| 分类 | 条数 |
| --- | --- |
| 非等价存活（测试缺口） | **35** |
| ├ 已独立验证原代码行为正确、属纯测试缺口 | 33 |
| └ NEEDS_HUMAN → 已升级为产品缺陷、转 C 链 | 2 |
| 等价变异体（含 6 条死分支，不需补测） | 12 |
| 超时 / 不可判 | 0 |

**缺口 > 5 → 已按指令停下。发现产品缺陷后，主理人明确要求全部补测暂停**：产品代码修复会改变变异体集合与存活集合，现在补测会白做、甚至固化待修的旧行为。**补测与重跑分数留待第二轮**（C 链修完后再做）。12 条等价变异体不追分。

### 4.6 逐条独立判定（先于补测落盘）

"原代码行为判定"是我实际执行 `rrf.py` 后对照模块文档 / `docs/harness/目标Harness设计_v2.md` §时间只加权 的独立判断；不是"测试没覆盖所以就算对"。diff 原文见 4.1 / 4.2 / 4.4。

| 变异体 | 簇 | 原表达式 → 变异后（摘） | 原代码行为独立判定 | 缺口理由 |
| --- | --- | --- | --- | --- |
| `normalize_alternates__1` | A 参数校验 | `max_count<0 or >6` → `and` | **符合契约**：文档明确"显式校验防止放大票数"，实测 -1/7 抛 ValueError | 越界值从不被拒绝，测试未覆盖 |
| `normalize_alternates__2` | A | `<0` → `<=0` | **符合契约**：0 是合法上限，实测返回 `[]` | 合法 0 被误拒 |
| `normalize_alternates__3` | A | `<0` → `<1` | 同上 | 合法 0 被误拒 |
| `normalize_alternates__5` | A | `ValueError(消息)` → `ValueError(None)` | **符合契约**：消息带"上限"与收到值，可回指 | 错误诊断丢失 |
| `normalize_alternates__11` | B 空值过滤 | `(raw or "")` → `(raw or "XXXX")` | **符合契约**：文档"去空"，实测 `["",None,"  ","  x  "]` → `["x"]` | 空值变成幽灵票 |
| `rrf_fuse__1` | C 参数校验 | `k<=0` → `k<0` | **符合契约**：实测 k=0 抛 ValueError（变异后除零） | 非法 k 未测 |
| `rrf_fuse__2` | C | `k<=0` → `k<=1` | **符合契约**：实测 k=1 合法且 score=0.5 | 合法 k=1 被误拒 |
| `rrf_fuse__3` | C | `ValueError(消息)` → `ValueError(None)` | **符合契约**：消息含 k 值 | 错误诊断丢失 |
| `rrf_fuse__6` | C | `len(w)!=len(r)` → `==` | **符合契约**：文档明确长度必须一致，实测多/少都抛 ValueError | 校验反转未测 |
| `rrf_fuse__7` | C | `ValueError(消息)` → `ValueError(None)` | **符合契约**：消息含两侧长度 | 错误诊断丢失 |
| `rrf_fuse__14` | D 权重 | `weights is None` → `... or True` | **符合契约**：实测 `weights=[0,1]` 时 b 第一、a.score=0，权重真的影响计分与顺序 | 权重被忽略未测 |
| `rrf_fuse__17` | D | `float(weights[i])` → `float(None)` | **符合契约**：weights 须可转 float，类型错误应暴露 | 传 weights 即 TypeError |
| `rrf_fuse__26` | E 同票去重 | `continue` → `break` | **符合契约**：实测 `["a","a","b"]` 中 b 仍在（rank=3），去重不应截断后续 | 票内重复导致后续候选丢失 |
| `rrf_fuse__27` | E | `add(cid)` → `add(None)` | **符合契约**：实测 a.votes=1、ranks=(1,)，一票只投一次 | 去重失效未测 |
| `rrf_fuse__30` | E | `scores.get(cid,0)` → `get(None,0)` | **符合契约**：RRF 分数是各票贡献之和 | 重复贡献被归零 |
| `rrf_fuse__52` | F 排序确定性 | tie-break `kv[0]` → `kv[1]` | **符合契约**：文档"同分按 id 排序保证确定性"，实测 `[[b],[a]]` → `[a,b]` | tie 顺序未测 |
| `rrf_fuse__59` | F | `max(0,limit)` → `max(1,limit)` | **符合契约**：实测 limit=0/-1 返回 `[]` | 非正 limit 未测 |
| `rrf_fuse__74` | F | `round(score,8)` → `round(score,9)` | **符合契约**：冻结 8 位，实测 1/61→0.01639344 | 精度未钉死 |
| `rrf_fuse__82` | F | `enumerate(...,1)` → `enumerate(...,)` | **符合契约**：rank 从 1 起（doc 明确"名次从 1 开始"） | rrf_rank 绝对值未测 |
| `rrf_fuse__83` | F | start 1 → 2 | 同上 | 同上 |
| `time_weight__1` | G 衰减精度 | `decay_days=730` → `731` | **符合契约**：模块常量/文档固定 730 | 默认值未钉死 |
| `time_weight__2` | H 单边窗 | `from is None and to is None` → `or` | **符合拍板 §32**：实测 from-only 365 天权重 0.607362、to-only 0.607362，单边仍加权 | 单边窗被当成中性未测 |
| `time_weight__3` | H | `from is None` → `is not None` | 同上 | 同上 |
| `time_weight__4` | H | `to is None` → `is not None` | 同上 | 同上 |
| `time_weight__7` | I 中性值 | `taken_at is None` 返回 `1.0` → `2.0` | **符合契约**：文档"权重∈(0,1]"且"未知时间不惩罚"，实测 1.0 | 越界值未测 |
| `time_weight__12` | J 类型混用 | `value.date()` → `value=None` | **符合契约**：datetime 候选 + date 边界需归一化后比较 | 混用场景未测 |
| `time_weight__13` | H | `and value<from` → `or` | **符合拍板 §32**：单边 to-only 不应抛 TypeError | 单边窗未测 |
| `time_weight__22` | H | `and value>to` → `or` | **符合拍板 §32**：单边 from-only 不应抛 TypeError | 单边窗未测 |
| `time_weight__23` | H | `to is not None` → `is None` | 同上 | 同上 |
| `time_weight__39` | G | `distance==0.0` → `==1.0` | **符合契约**：窗口内 1.0，窗外 1 天应为 `exp(-1/730)` | 边界未测 |
| `time_weight__43` | G | `/ max(...)` → `* max(...)` | **符合契约**：指数衰减公式 | 公式未钉死 |
| `time_weight__49` | G | `max(1.0,decay)` → `max(2.0,...)` | **符合契约**：显式 decay 参数应生效 | 显式参数未测 |
| `time_weight__63` | G | `round(...,6)` → `round(...,7)` | **符合契约**：实现固定 6 位 | 精度未钉死 |
| `time_weight__16` | — | `isinstance(value,date)` → `... and False`（亚天按秒） | **NEEDS_HUMAN**：实测窗外 12h 权重为 1.0（`.days` 截断），按秒应约 0.999316；设计文档未规定亚天精度 | **不补测**：补测必须选边，会固化可疑行为 |
| `time_weight__25` | — | to 侧同样强制按秒 | **NEEDS_HUMAN**：同上 | **不补测**：同上 |

## 5. 局限

1. **试点只覆盖纯函数**：mutmut 对异步任务、DB/ORM 会话、LLM/Qdrant 外部调用的模块覆盖不了——这些模块在变异后测试会因为环境摇摆而非逻辑错误"被杀"，分数不可信。
2. **测试选择偏窄**：本轮只跑 `test_recall_kernel.py`（17 条）。`grep` 显示它是唯一直接 import `rrf.py` 函数的测试文件，但 `RecallKernel` 间接调用可能出现在其他集成测试里；因此 47 条存活是"相对于这 17 条测试"的缺口。已逐条人工确认契约可达，但严格结论需在补测后以全相关测试集复跑一次。
3. **等价判定是人工语义推理**，不是程序化证明；12 条等价的判定基于输入域约束（`datetime` 是 `date` 子类、else 死分支不可达、distance ≥ 0、decay 分母 ≥ 1、边界差值为 0），若将来放宽输入类型或改掉死分支需重新评估。
4. **低危精度类缺口**（消息文本、`round` 位数、常数末位）会拉低分数但业务影响小；报告已标注低危，避免把"追分"误当成"补业务风险"。
5. **mutation score 不等于覆盖率**：72.99% 说明测试对算法变异的敏感度，不能替代分支覆盖率或真库验证。

## 6. 后续扩展建议（按优先级）

| 优先级 | 模块 | 理由 / 前置条件 |
| --- | --- | --- |
| P0 | C 链修复 P0 TypeError + 亚天/上界衰减后，重跑基线并启用补测草稿 | 第二轮任务；本轮 35 条非等价存活、12 条等价的清单可直接复用核对，修复后必须重新分类 |
| P1 | `backend/app/domain/search/recall_kernel.py` 的纯逻辑部分（`detect_ambiguity`、三态状态机、gap code） | 纯函数/小状态机，可用 stub 通道隔离 DB；现有 `test_recall_kernel.py` 已具备 fixture |
| P1 | `app/domain/persona/` 画像投影纯函数 | 已有正式单测，输入确定，适合直接复用 mutmut 配置（在 `[tool.mutmut]` 里加 `source_paths`） |
| P2 | `app/infra/vector_store.py::_rrf_fuse` | 第二份 RRF 实现，当前由 `test_rrf_parameterization.py` 覆盖；变异可检验两份实现是否同构 |
| P3 | DB/异步/LLM 模块 | 需先做"可注入的纯逻辑边界"重构，把 SQL/IO 踢出被测函数后再变异；否则建议维持手工负向探针 + 对抗测试（`test_b5_adversarial.py` / `test_b6_adversarial.py`），不要强行上变异分数 |
| CI | 门禁集成 | 待试点分数稳定后，把 `mutmut run` 作为独立 nightly 任务（不要塞进每次 PR 门禁，3m45s 太慢），阈值先设 90% 并逐季抬升 |

## 7. 交付物清单

- `research/mutation_testing/first-report.md`（本文件）
- `research/mutation_testing/summarize.py`（stdlib-only 结果汇总脚本）
- `research/mutation_testing/mutmut-run/pyproject.toml`（可复现的 mutmut 试点配置）
- `research/mutation_testing/mutmut-run/summary-before.txt`、`survivors-before.diff`、`run-before.log`、`mutants/app/domain/search/rrf.py.meta`（原始证据）
- 补测草稿：`research/mutation_testing/test_rrf_mutation_gaps.draft.py`（15 条，按 8 簇设计）。**已移出 `backend/tests/`，不参与 pytest 发现**；按主理人暂停令，第二轮产品代码修复后再决定启用哪些。
- 未修改任何产品代码 / `scripts/**` / `agent/**`；未 git commit。

## 8. 关键发现：变异测试抓到的产品缺陷（比分数更有价值）

本轮最大的产出不是 72.99% 这个数字，而是**逐条分析存活变异体时定位出 2 个真产品缺陷**——单元测试和 J2 审判都没抓到，且都落在拍板 §32"时间只加权不过滤"的执行路径上。两者已转 C 链，不由测试侧固化。

### 8.1 P0：`datetime` 候选 + `date` 型 `time_to` 直接 TypeError

修复前的 `rrf.py` 类型归一只处理 `time_from`：

```python
if isinstance(value, datetime) and isinstance(time_from, date) and not isinstance(time_from, datetime):
    value = value.date()
```

漏了 `time_to`，于是 `_days_to_window()` 里的 `value > time_to` 拿 datetime 和 date 直接比较。复现（backend venv，直调 `time_proximity_weight`）：

```
datetime候选 vs date型time_to:    ERROR TypeError: can't compare datetime.datetime to datetime.date
datetime候选 vs date型time_from:  OK  weight=1.0
datetime候选 vs datetime型time_to: OK  weight=1.0
纯date候选   vs date型time_to:    OK  weight=1.0
```

用户问"到三月底之前的火锅"（`time_to` 是 date）且候选带时刻（datetime，向量库/账本常态）就会直接崩。**P0 级**，已按主理人指令转 C 链修。

### 8.2 亚天距离截断 + 死分支（NEEDS_HUMAN 的 2 条）

修复前 `isinstance(value, date)` 因 `datetime` 是 `date` 子类而**恒为 True**，`total_seconds()/86400` 分支永不可达；距离一律走 `.days`，亚天被截断。实测：

```
taken_at = now - 12h, time_from = now, time_to = None  =>  1.0（完全不衰减）
按秒计算应为                                            ≈ 0.999316
```

这对应 2 条存活变异体 `x_time_proximity_weight__mutmut_16/25`。按硬约束 2 不写测试固化；主理人已裁决按秒衰减，与 8.1 一起转 C 链修复。

### 8.3 三个危险点的正面确认（原代码正确的部分）

按硬约束独立执行 `rrf.py` 逐点核对，**以下三点原代码行为正确，可以放心在后续补测中断言**：

| 危险点 | 实测证据 |
| --- | --- |
| 单边时间窗确实加权（关系到 §32"问三月不藏一月"） | from-only 365 天前权重 **0.607362**；to-only 365 天后权重 **0.607362**（均非 1.0；此结果对应修复前版本） |
| weights 真的影响融合计分与顺序 | `rrf_fuse([["a"],["b"]], weights=[0.0,1.0])` → `b` 第一、\(b.score=1/61\)、\(a.score=0\) |
| 同票重复 id 被去重且不截断后续候选 | `rrf_fuse([["a","a","b"]])` → `a.votes=1`、`a.ranks=(1,)`、`b` 仍在且 rank=3 |

另外确认：`k=0/-1` 抛 ValueError、`k=1` 合法（score=0.5）、`max_count=-1/7` 抛错且 `max_count=0` 合法返回 `[]`、`tie` 按 id、`limit=0/-1` 返回 `[]`、`1/61` 冻结为 8 位小数。均符合拍板/文档语义。

### 8.4 暂停声明与第二轮

- 补测期间 `rrf.py` 被 C 链外部改动（mtime 17:01:49，新实现引入 `_comparable`/`_days_between`，且一度把 to 侧距离符号写反导致未来候选不衰减）；我已实测并立即上报，未改产品代码。
- 主理人随后明确**全部补测暂停**（不止 NEEDS_HUMAN 的 2 条）：C 链修复后变异体集合会变，现在补 33 条白做且可能固化旧行为。
- 已写的 15 条补测草稿移到 `research/mutation_testing/test_rrf_mutation_gaps.draft.py`，**不参与 pytest 发现**；`run-after.log` 保留"原始代码即失败"的现场证据。
- 本报告 **72.99% 明确是修 bug 前基线**；补测启用、基线重跑、前后分数对比、等价/NEEDS_HUMAN 重新分类，全部留待 C 链修复后的第二轮任务。
- harness 保留为可重复资产：在 `research/mutation_testing/mutmut-run/` 下执行 `../../../backend/.venv312/bin/python -m mutmut run`，随后 `../../../backend/.venv312/bin/python ../summarize.py mutants/app/domain/search/rrf.py.meta` 即可一键重跑与汇总；任何人改 `rrf.py` 后都能复用。
