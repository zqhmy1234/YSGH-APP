# STATE — 忆述光华 · 当前状态（唯一来源）

> **规则**：本文件是「现在我们到哪了」的唯一来源。历史流水不另存台账——过去的取舍只从 `git log` 回看。
> 历史长文不堆在这里；考古用 `git log`。

**最后更新**：2026-12-06
**集成分支**：`codex/context-engineering` ｜ **集成基线**：`origin/develop@7750a2df`（实际 HEAD 以 `git rev-parse HEAD` 为准）

---

## 正在做什么

**2026-12-06 · C-09 约定状态层**：已合并入 `codex/context-engineering` 并完成三轮复审返修。统一约定状态层（`chat_commitment_states` + `chat_unfinished_hooks` 用户更正权威字段 `user_edited`/`user_edited_at`/`previous_dedupe_keys`/`version`）提供 `/api/v1/chat/commitments` 与 `/items` 可查可改接口及客户端「我们的约定」页面（聊天顶条与设置页双入口）。明确区分 C-11（常驻承诺）、C-12（当下焦点）、C-10（单源未完成事项，`<= 300` 字）与 C-09（用户确认共同约定与状态备注，`<= 400` 字整条投影，去重 C-11 常驻承诺、不复制 C-10 事项正文）。三轮返修已落定：① `previous_dedupe_keys` 保留 `v1|target|summary|date` 更正前特征并在迟到回合严格按每条历史记录实际保存的 `(summary, target, due_date)` 匹配，同时兼容初版 C-09 混合旧格式行（仅在无 `v1|` 条目时把未覆盖的 `previous_due_dates` 绑定旧键匹配，绝不套用更正后日期，零新增迁移）；② 客户端首次成功加载前禁用保存（`loaded` 守卫），首次加载返回时把加载期间新增的草稿合并到服务端已有约定之后（`mergePreloadAgreements`），且后续加载/保存迟到响应仅在字段未被继续编辑时回填表单、事项增改关仅刷新事项列表；③ `CommitmentStateUpdateIn`/`CommitmentStatePatchIn` 约束单条约定 `<= 80` 字（超长返回 422 并在 `docs/openapi.json` 声明 `maxLength: 80`）；④ 移除 Agent `CommitmentStateInjection` 的 `le=500` 计数上限与后端对齐。Alembic 唯一 head 保持 `c09a1b2c3d4e`（父迁移 `c10b2c3d4e5f`），隔离临时 PostgreSQL 上 `alembic upgrade head`、`alembic check` 与 103 项后端定向回归全过，离线 Agent Prompt 层 33 项（含 C-09 2 项）全过。客户端 HBuilderX CLI 编译/真机、依赖 `langchain_core` 的 2 项 Agent 集成测试及真实模型跨天遵循待隔离环境补测；通知调度（C-13）另计。

**2026-12-04 · OpenAPI 门禁修复**：用固定的后端 Web 框架版本重导契约快照，补齐 FastAPI 为 7 个上传字段生成的 `format: binary`。OpenAPI 字节级校验、本地静态门禁及隔离环境全量门禁通过。GitHub Actions 结果待集成分支触发核验。

**2026-12-04 · C-10 未完成钩子账**：`codex/context-c10` 的返修通过独立定向复审。账本按事项保护入站顺序，保留晚完成轮次中的独立待办，明确取消可拦住尚未落库的同一旧事项。疑问和假设不改账，预约与完成日期分别解析，助手承诺逐项匹配。三类事项、同步与流式、两用户隔离和每轮至多 300 字整条注入继续适用。Alembic 唯一 head 为 `c10b2c3d4e5f`，沿 `c12a3b4c5d6e` → `c10a1b2c3d4e` 升级，旧 C-10 库保留数据。独立定向 93 项及额外竞态探针通过，本轮未跑全量门禁。客户端 HBuilderX 编译与真实模型跨天遵循效果待隔离环境补测，通知调度与 C-09 单列。

**2026-12-04 · C-11 不变量表**：`e8a1e543` 经独立复审通过，已纳入 `codex/context-engineering`。授权撤回、禁忌加密、注销清理与导出、长称呼和并发修改已验证。真实模型遵循效果待隔离环境补测。

**2026-12-04 · C-12 状态指针**：已将独立复审通过的 `d6284299` 快进纳入 `codex/context-engineering`。复审确认入站顺序、情绪归属与待答事项逐项关闭三项修复，隔离 PostgreSQL 聊天定向 54 项通过。Alembic 唯一 head 为 `c12a3b4c5d6e`，其父迁移是 `c11b3c4d5e6f`。客户端 HBuilderX 编译、真机及真实模型遵循效果待隔离环境补测。

**2026-12-02 · Context 工程前置**：Lingqu 普通调用、工具历史回放和流式调用现通过消息数组传递完整 system prompt，错误诊断遮蔽 system 正文。定向离线回归 87 项通过，独立复审确认 35 项通过。Windows 初始化、环境模板、OpenAPI 快照和暂存区扫描已校正，快速门禁通过。

**2026-12-02 · C-03 滑窗历史省略**：主 Agent 与无工具重试共用自定义消息 reducer。checkpoint 保存滑窗累计省略量，模型调用时生成一条纳入总预算的系统提示。离线定向回归 167 项通过，2 项 live 未运行。旧 checkpoint 从首次可计量的裁剪开始计数，业务表首次回填的 40 条与 6,000 字裁剪缺少省略元数据，单列待处理。

**2026-12-02 · C-06 输入 token 预算**：Lingqu 和直连 Chat Completions 在出站前分项估算 system prompt、工具定义、对话历史和工具回执。Lingqu 按目录窗口预留本轮输出空间，`AGENT_CONTEXT_INPUT_TOKENS` 可进一步限制输入并为直连启用裁剪。超限时按轮移除最早历史并随请求标注，固定内容和当前轮仍超限时记录告警。现用 UTF-8 字节近似估算，尚无供应商账单校准。离线定向回归 177 项通过，2 项 live 未运行。

**2026-12-02 · C-04 旧工具回执降级**：模型输入从下一轮起将历史工具回执投影为一行，checkpoint 保留原文。服务端标记区分真实用户输入、校验反馈与滚动摘要，Lingqu 和直连共用轮次边界。独立复审通过，隔离 PostgreSQL 复跑 562 项通过、6 项跳过。两个离线多轮样本的会话回执占比分别降至 29.5% 和 25.7%。

**2026-12-03 · C-07 三档输入预算**：在 Context 集成分支纳入 `71ee45d2` 和复修 `fb1a3328`。Lingqu 与直连共用阈值判定，warning 只记日志，error 按旧轮裁剪，裁剪后仍达 blocking 时在出站前返回预算错误。仅使用旧配置时沿用 C-06。隔离 PostgreSQL 独立复跑 572 项通过、6 项跳过，调试日志隐私、旧配置兼容和流式校验重试均通过复审。集成后的仓库全量门禁通过。

**2026-12-03 · C-01 分级压缩**：`fc964f47` 已集成至 `codex/context-engineering`。C-04 回执投影后仍超预算时先摘录旧回复，摘录后仍不足才请求滚动摘要。checkpoint 保存原文。标准 120 轮离线回放末轮完整输入为原文对照的 7.69%，相对原集成基线低 18.58%。两组离线样本的累计输入分别增加 4.04% 和 11.80%。20 轮离线工具与模拟写入逐轮一致，真实模型行为对照待隔离环境。

**2026-12-03 · C-08 摘要自检**：`8becdcb3` 已集成至 `codex/context-engineering`。开启 `AGENT_HISTORY_SUMMARY_CHECK=1` 后，新滚动摘要写入 checkpoint 前增加一次无工具核对。漏项、引句无效或核对不可用时沿用已有历史视图。自检默认关闭，真实模型判定与人工抽检的一致性待隔离环境验证。

**2026-12-03 · C-02 结构化摘要**：`8302a358` 已纳入 `codex/context-engineering`。新摘要固定为已确认事实、约束、否定决策、未完成及当前状态，含标题的出站块最多 1,200 字。旧纯文本 checkpoint 保留全文和游标，超长时仅缩略本轮出站视图。独立复跑 90 项定向用例与 Agent 全量 597 通过、6 跳过。隔离 PostgreSQL 重开测试核验了无效结构回退、最新纠正及 C-08 对实际摘要的核对。仓库全量门禁通过。真实模型压缩后能否稳定回答否定原因待验证。

**2026-12-02 · C-05 缓存核验**：Lingqu 已保留上游缓存命中 token，`cache-check` 可对相同合成前缀发两次同路由请求。离线验证区分字段缺失、零命中和正命中，定向回归 182 项通过，2 项 live 未运行。当前机器缺少 Infisical 连接配置和模型凭证，实际命中仍待测，prompt 顺序维持现有布局。

**2026-12-02 · Context 集成**：吸收远端 Harness 提交，并从本地 `codex/context-compaction@6116d7e0` 移植滚动摘要、召回去重、网页预览入库和定向回放测试。压缩与主 Agent 共用状态定义。摘要游标消失后清理旧摘要，以覆盖清空同一会话的路径。定向离线回归 249 项通过，2 项需隔离 PostgreSQL，2 项 live 与 1 项 Windows 权限断言未执行。Windows 权限断言在原始 develop 已复现。

- **集成验证**：PR #8 的 Fast Gate 已通过。Agent Gate 通过 Ruff 后发现开启服务令牌时，缺少用户 ID 的请求可沿用已有上下文身份。Web 入口现只认当前请求显式提供的用户 ID，回归测试覆盖已有上下文且携带有效令牌的场景。GitHub Actions 的最新结果见 PR 检查页。
- **后端并发回归**：隔离环境全量复跑发现同一幂等键的双写可能在旧表触发唯一索引冲突。PostgreSQL 现按条目 ID 持有事务锁，并发请求复用已提交的结果。含并发回归在内的 125 项记忆域测试通过。
- **全量门禁复跑**：GitHub 的 Agent Gate 已通过测试与镜像构建。Full Gate 同样复现了同键双写问题，并发现 Qdrant 清理使用了已迁移的模块路径。测试脚本和 CI 清理已切到现行模块。
- **同步最新 develop**：吸收上游 Agent 门禁、并发落库、真值转换和 RAG 类目路由改动。集成分支保留 Lingqu 输入预算与对话压缩，双写保留上游的冲突重读和同幂等键的事务锁。

**2026-11-25 步骤3观察期已届满（11-20 22:24），复核待执行**：截至本日未见届满复核证据；复核清单见 `docs/步骤3_观察届满复核清单_20261125.md`。在完成密文/hash、API/回响/导出、备份与密钥恢复复核前，**不登记步骤 8、不删除旧 topic 列**。本段只更新状态，不代替实测。

**2026-12-01：台账 25 条缺陷修完 23 条。**

- 确定性违规 11 → 0（同一套 checks.py 回放两段 20 轮对话）；真实入口 20/20 轮、18/18 工具、7/7 技能。
- 技能重写：7 篇禁令 6–14 → 0–3，对话样例 0–2 → 2–4。
- 删除口径改为按 `undoable` 字段说话（记忆软删 30 天 / 收藏硬删），根治 A11/A17 矛盾。
- 剩 D-020（语义裁判未校准）、D-023（用例只有 20 条），都要人工标注。
- 评测工具：`research/conversation_eval/`，42 条单测，`--serve` 起本地标注页。

**2026-11-30：本地栈重建 + 记忆域行为验证收口。**
从"测试里绿、真环境没跑过"推进到"真容器 + 真 PG + 真网关 + 真模型跑通"，并把过程中
暴露的部署与重试问题按标准收敛。所有结论都有可复跑命令。

已完成：

| 事项 | 结论 |
|---|---|
| 镜像重建 | `yishu-backend:new` / `yishu-agent:new` 运行中；旧镜像已删，占用 27.2GB → 13.8GB |
| 一键起栈 | `deploy/up-app-tier.sh`（embedding → backend → agent → worker），固化 5 个曾漏配的参数 |
| LLM 网关 | 官方 `litellm-database` 容器 + DB 模式；虚拟 key 可签发、可计费 |
| 记忆链路 | 真实入口跑通：记一条 `事件/疲惫/["工作"]`、记人 `王秀兰/老妈/family` |
| 20 轮行为验证 | **20/20 轮通过，触达 18/18 个工具、7/7 个技能**（2026-12-01）；脚本 `scripts/e2e/run_15_turns.py` |
| 文件类型 | 11 种样本上传 **10 通过**（json 被魔数白名单拒，`CONTENT_006`） |
| 重试 | 应用层不再重试；只留网关单层 `num_retries: 2` |
| 共情守卫 | 只硬拦安全类（禁语/评判/诊断）；温度类改为「高精度触发 + 局部改写」 |

---

## 今天修掉的缺陷（按影响排序）

| 缺陷 | 影响 | 提交 |
|---|---|---|
| 后端容器被 OOM 杀掉（`Exited 137`） | 搜索表现为"超时"，实际是进程没了；根因是后端自己加载 BGE-M3（Colima 仅 5.77GiB） | `4cbd328` |
| `AGENT_BACKEND_BASE_URL` 未配 | 客户端回落 `127.0.0.1:8010`（容器内指向自己）⇒ 所有记忆/人物工具 `network` 失败 | `0de883f` |
| 共情守卫把正常好回复判死 | 「妈住院了——…」被判没点名、「风大的海边…」被判没接住 ⇒ `CHAT_004` 422 | `4cbd328` |
| 质量校验失败会整轮重跑 agent | `save_memory` 被重放（副作用重复），一轮 21s | `eeae23a` |
| 网关启动去 GitHub 拉价格表 | 超时重试 3 次 ⇒ **首个 LLM 请求 11~16s**，看起来像模型慢 | `f2fc829` |
| DeepSeek `reasoning_content` 400 | 多轮工具循环丢字段 ⇒ 直接 400 | `f2fc829` |
| 404 业务错误被说成"功能没上线" | 「收藏不存在」被报成「关联服务不可用」 | `32c01d6` |
| 漏起 embedding 服务 | 后端回退本地加载模型 → 再次 OOM | `4cbd328` |

上一轮（11-29）的六项回归修复仍然有效，见 `progress.md` 速查卡。

---

## 当前事实（容易读错的点）

| 项 | 事实 |
|---|---|
| 容器栈 | **跑的是当前源码构建的新镜像**（backend/agent/worker/embedding/litellm 五件套）；改完代码必须重建，容器不会自动跟源码变 |
| LLM 网关 | 官方 `ghcr.io/berriai/litellm-database:main-latest`，**DB 模式**，`127.0.0.1:4001`；起法见 `deploy/litellm-gateway/start-db.sh` |
| 模型 | `deepseek/deepseek-v4.1-flash` + **思考开启**；`qwen/qwen3.8-flash` 是备用 profile |
| 嵌入服务 | 独立容器 `yishu-embedding`（`/health` 预热约 16s）；**后端不再自己加载模型**，后端 `EMBEDDING_SERVICE_URL=http://embedding:8020` |
| 虚拟 key | 已签发并生效；上游真 key 只在网关侧。签发/用量见 `deploy/litellm-gateway/README.virtual-keys.md` |
| 部署密钥 | 容器内 `PROFILE_FIELD_ENCRYPTION_KEY` / `PROFILE_FIELD_HMAC_KEY` **已配** |
| 共情守卫 | 硬拦只针对禁语/评判/诊断；`name`/`acknowledge` 属温度类，只触发一次改写，不拦用户 |
| 分类器 | 训练集仍只有 `data/setfit_seed.json` **84 条手写样本**（7 类×12）⇒ **任何"93% 精度"都不成立** |
| 分类公开语料 | 微博情感 11.9 万 / ChnSentiCorp 7,766 / 头条新闻 ~80 万已下载；`scripts/eval_setfit_corpus.py` 就绪但**按用户指示暂未执行** |

---

## 性能现状（8 核 / 16G，120 条真实内容，可复跑 `backend/scripts/bench_worker_concurrency.py`）

| 配置 | 数字 |
|---|---|
| 单条入库 | **292 ms**（此前 990 ms） |
| 并发 1 / 4 / 8 | 1.85 / **3.28** / 1.85 条/秒 —— **拐点在 4**（8 核，9 个进程会饿死嵌入服务） |
| 120 条批量 | **36.6 s**（此前 118.4 s） |
| 长录音转写 | 27.7× 实时（此前 5.2×） |
| 搜索接口 | 首条 706ms（含预热），之后 27–31ms |
| 全量后端测试 | **2274 passed / 2 failed / 6 分 02 秒** |

并发 4 的天花板已不在业务代码，而在**嵌入服务的单推理线程**（一次只跑一个前向）。

---

## 环境陷阱（会让人白查半天）

1. **全量测试会堆队列**：`test_file_intake` 在旧 worker（37s/条）跟不上时必红。判定：`docker exec yishu-v3-redis redis-cli -n 0 LLEN rq:queue:high`；清空后复测即绿。
2. **pytest 必须带 `--basetemp=/tmp/<新目录>`**，否则一次报 20 条 `FileExistsError`（不是代码问题）。
3. **`JWT_SECRET` 未配置**：容器用的是 config 里的默认 dev 值，本机造 token 不需要另设。
4. **嵌入服务自己不能带 `EMBEDDING_SERVICE_URL`**，否则启动期连自己（尚未监听）→ 直接退出。
5. **agent 读的是 `AGENT_BACKEND_BASE_URL`**，不是 `BACKEND_BASE_URL`；只配后者会静默回落 `127.0.0.1`。
6. **网关启动会去 GitHub 拉价格表**，不设 `LITELLM_LOCAL_MODEL_COST_MAP=True` 时首个请求慢 3~4 倍。
7. **Colima 只有 5.77GiB**：后端/worker 各自加载 BGE-M3 会 OOM；`--memory` 上限 + 独立 embedding 服务是硬要求。
8. **容器里只有 `python3`，没有 `python`**：`docker run ... python -m ...` 会以 `Created` 状态静默失败。

---

## 本轮固化的脚本与文档

- `deploy/up-app-tier.sh` — 一键起 embedding → backend → agent → worker（含顺序、内存上限、自愈重启）
- `deploy/litellm-gateway/start-db.sh` — DB 模式网关（含本地价格表开关）
- `deploy/litellm-gateway/README.virtual-keys.md` — 虚拟 key 的签发与两个坑
- `agent/scripts/verify_tools.py` — 18 个工具逐个真调（2026-12-01 扩到含 search_favorites / list_recent_events）
- `scripts/e2e/make_fixtures.py` + `scripts/e2e/run_15_turns.py` — 15 轮端到端行为验证

---

## 下一步（按优先级）

**C-10 未完成钩子账**：从本次 C-11/C-12 集成收口提交建立本地 `codex/context-c10`，以本地交接中登记的完整 SHA 为唯一起点。首个新迁移的 `down_revision` 为 `c12a3b4c5d6e`。本轮交付三类未完事项的跨天接续与每轮至多 300 字的完整条目注入。验收涵盖明确关闭、重复输入、同步与流式、两用户隔离及旧库升级。通知调度和 C-09 单列。

Context 第 2 批已完成 C-02 离线验收。C-02 的真实模型摘要与否定原因追问、C-01 的真实 20 轮行为对照、C-08 的人工一致性核验及 C-05 的真实缓存命中分别等待相应测试环境与凭证。

1. **上传文件的正文对 agent 不可见**：`find_file` 只返回文件名/大小/时间，模型无法总结文件内容——缺一个"读文件正文"的能力（15 轮验证 T12/T13 坐实）。
2. **三个工具问不到**：`update_memory_summary` / `link_memory_to_collection` / `get_knowledge_summary` 在对话里触发不到，需要改技能的触发描述（不是改测试）。
3. **补 `AGENT_DASHSCOPE_API_KEY`**（独立账号），当前网关用主账号 key 顶。
4. **分类数据**：跑 `scripts/eval_setfit_corpus.py`（10 分钟，得真实下限），或组织真人标注 300 条。
5. **`test_b5_adversarial::..._dual_write_converges`**：并发同键撞唯一约束的存量竞态，未修。
6. **15 轮验证接进 CI**：目前是手动脚本。

---

## 未通功能（用户视角）

| 功能 | 状态 |
|---|---|
| 家庭组 / 权限 / 交接 / 老人端 | 未实现（后端无 family 模块） |
| 回响"追问一条" | 未做（核心在客户端） |
| 时间错乱"时间存疑"标记 | 未合入主干（代码在归档分支） |
| 微信"收+找" | 生产不可用（卡企微三件套 / AppID） |
| 保险箱 / 授权 / 导出 | 端点齐、真链路已验通过 |
| 语音转写 | 短音频可用；长录音经回炉后可用 |
| 文件正文问答 | **不可用**（见「下一步」1） |

---

## 判断当前状态的入口

1. 本文件（现状）→ 2. `git log --oneline -5`（与上面的 HEAD 对照，不一致即以 git 为准）→ 3. `git status --short`（是否干净）→ 4. `docker ps`（五件套是否都在）。
