# conversation_eval：四层检查

> 确定性管**可观测事实**（结构 / 轨迹 / 政策），语义管**质量**（措辞 / 角色 / 关系）。
> 依据：`docs/评测与修复_学习笔记.md`、`docs/_评测缺陷台账.md` §二·二、`docs/对话质量评测标准_v1.md`。

## 分层与判据

| 层 | 查什么 | 判定方式 | 能否阻断 |
|---|---|---|---|
| **L1 结构** | 用例字段、工具返回契约（空结果必须是 `status=empty` + `success=true`） | schema / 字段校验 | 能（**仅在线模式**；历史回放没有 payload，不会调用） |
| **L2 轨迹** | Agent **做了什么**：说完成有没有写、说了等确认是不是已经写了、是否空转 | 工具事件 × 回复对账 | 能 |
| **L3 政策** | 内部术语、禁语、诊断词、隐私 | 高精度词表（宁可漏不可误） | 能 |
| **L3 风格** | 汉字数字等 | **warning** | 不能 |
| **L4 语义** | 归因、客服腔、能力承诺、角色声音 | 裁判（未校准前只出 advisory） | 不能 |

**这条边界是本模块的核心**：上一版用正则判「因为…所以」「以后…就能」，属于拿确定性工具干语义的活，
误杀率高且无法解释。

**唯一的例外**是 `docs/禁语清单.md` 里的 8 条品牌禁语（「你其实」「你就是」「你一定是」…）——
它们字面与「过度归因」重叠，但属于**产品明令禁用的措辞**，按政策词表处理，不走语义裁判。
审计指出过这处「一律」表述不准确，已改正。

## 文件

| 文件 | 作用 |
|---|---|
| `checks.py` | 四层检查实现；`violation` 与 `warning` 严格分开 |
| `judges.py` | L4 二元裁判（4 条 rubric），**未配置模型时直接返回 uncertain，不发请求** |
| `build_cases.py` | 从真实对话生成用例；取数三选一：`--transcript/--report`、`--user`、`data/raw/` 最新快照 |
| `run_eval.py` | 回放 + 报告 + 退出码 + `--html` 生成审阅页 |
| `serve.py` | 本地标注服务（stdlib，只监听 127.0.0.1）：页面点「保存」直接写 `data/labels/` |
| `agreement.py` | 读标注算 Krippendorff α 与覆盖率，判断这批标注能不能用 |
| `review.py` | 审阅页渲染：瑞士网格 + Pico CSS（本地 `assets/pico.min.css`，渲染时内联，产物单文件离线可用） |
| `data/cases.jsonl` | 20 条真实用例（2026-12-01 e2e） |
| `test_checks.py` | **29 条**单测：L1=5 / L2=8 / L3=10 / 跨轮=2 / 汇总=2 / 裁判=1 / 口径=1 |
| `out/` | 基线报告 |

## 用法

```bash
python research/conversation_eval/build_cases.py                 # 用 data/raw/ 最新快照重建用例
python research/conversation_eval/run_eval.py                    # 人读报告
python research/conversation_eval/run_eval.py --json out/x.json  # 机读
python research/conversation_eval/run_eval.py --html out/review.html --serve  # 审阅页 + 标注服务
python research/conversation_eval/agreement.py                     # 标注一致性（α）
backend/.venv/bin/python -m pytest research/conversation_eval/test_checks.py -q
```

退出码：`0` 无违规 / `1` 有确定性违规或漏判 / `2` 有误杀。

## 当前基线（2026-12-01）

```
确定性层：TP=7 FP=0 FN=0 干净=7
语义层：待评 7 条 —— 裁判未校准，未参与判定
已知缺陷：1 条（C06，不计入干净样本）
```

**TNR 不适用**：干净样本只有 7 条，另有 7 条语义待评、1 条已知缺陷被排除在分母外。
之前写「TNR=1.0」是把不会做的题算成了做对（审计 B3）。

**TPR=1.0 不能当结论**：用例和规则是同一批人、同一晚做出来的，属于同源调参。
真正的泛化验收需要用**没参与调规则的**对话（≥100 条，其他时间/其他用户）。

退出码语义：`0` 无违规（**仅 warning 时为 0**，已加单测）/ `1` 有确定性违规 / `2` 有误杀。
因此**带这批用例跑，默认退出码就是 1**，属预期，不是失败。

## 已知限制（不是待办清单，是现状）

1. ~~**D-009**：`build_cases.py` 依赖 `/tmp`~~ **已修（2026-12-01）**：改为 `--transcript/--report`、`--user <uuid>`、或自动读 `data/raw/<快照>/`；快照已入库（`data/raw/e2e-20261201/`），换机器照样能重建。
2. **D-018**：删除口径的矛盾检测仍是跨轮文本比对；根治要给可删对象加 `undoable` 字段，文案由模板生成。
3. **D-019**：政策词表来自 `docs/禁语清单.md` 与内部术语表，不是按分类学推导，未覆盖的类型一律抓不到。
4. **L4 未校准**：`judges.py` 只测了「未配置模型时返回 uncertain」这一条路径；**rubric 本身判得准不准完全没验**，故不参与门禁。
5. **样本极小**：20 条，只能验证"规则能跑"，不能验证"规则判得对"。

## 与主仓的关系

- 不依赖 backend / agent 运行时，纯 stdlib（`judges.py` 调 LiteLLM 时才引入依赖）。
- 不改产品代码；产品侧的修改（undoable 字段、工具返回契约、去禁令）另行立项。
