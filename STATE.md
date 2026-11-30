# STATE — 忆述光华 · 当前状态（唯一来源）

> **规则**：本文件只回答「现在我们到哪了」。流水账进 `progress.md`，决策进 `docs/决策台账.md`，踩坑进 `docs/lessons.md`。
> 历史长文不堆在这里；考古用 `git log`。

**最后更新**：2026-11-29
**分支**：`develop` ｜ **HEAD**：`42f8dc6`（以 `git rev-parse HEAD` 为准）
**工作树**：干净（无未提交改动）；但有一个 stash 待处理：`stash@{0}` = `us12-time-suspect-port-paused-20261129`（时间存疑移植版，被叫停后暂存，含 `events.py` / `event.py` / `audit_harness_baseline.json`）
**远端**：本地 `develop` 从未推送；`origin/develop` **另有 8 个提交**且架构不同 —— 见下「远端分叉」一节，动手前必读

---

## 正在做什么

**2026-11-29：真实环境验证收口 + 三处性能返工。**

上一轮留下四个"只在测试里绿、真环境没验过"的缺口，本轮全部用真数据库 / 真向量库 /
真模型 / 真二进制跑了一遍，过程中挖出 5 个真缺陷并修掉。

已完成（都有可复跑证据）：

| 事项 | 结论 |
|---|---|
| 内容入库链路（D1） | 空队列下 `tests/test_file_intake.py` **65 passed**；有积压时必红（见下"环境陷阱"） |
| 对象存储签名 | MinIO 真链路：签发 → HTTP 200 且字节一致 → 篡改签名 403 |
| 预览派生真转换 | 正式镜像产出 `%PDF-1.7`、中文可提取（此前**生产上永远转不出来**） |
| 保险箱/授权/导出 | 真 HTTP + 真 JWT **18 步全通过**（授权→加锁→取票→解锁→导出 json/zip→审计） |
| ASR 真转写 | SenseVoiceSmall-ONNX（231MB）真音频：热态 0.18~0.20s/5s 语音，5 倍实时以上 |
| 长音频 VAD | 360s 音频 55 段、覆盖率 100%、13.01s（27.7× 实时） |

## 今天修掉的缺陷（按影响排序）

| 缺陷 | 影响 | 提交 |
|---|---|---|
| `load_owned_entity` 无条件按 UUID 校验 | messages 主键是 BIGINT ⇒ `POST /messages/{id}/read` **恒 404，已读功能线上不可用** | `afcf58b` |
| 共情守卫缺适用性闸门 | 任务型回复被判"缺共情" ⇒ `CHAT_004`，6~9 条对话/回响用例长期红 | `a9c8e60` |
| `Dockerfile.preview` 缺无头渲染 | Debian 13 的 LibreOffice 没有 svp 插件 ⇒ **生产预览永远转不出来**，且以"降级"静默通过全部测试 | `a9c8e60` |
| RQ worker 每条任务 fork 且重载模型 | 30~40s/条；macOS 上直接 SIGABRT | `21fa4c8` |
| dense/sparse 各跑一遍前向 | 单条 725ms 里 718ms 在向量化，同一句算两遍 | `6eecf88` |
| VAD 三个阈值互相打架 | 按 2~4 分钟硬切 ⇒ 漏字 8%、5.2× 实时 | `6eecf88` |

## 性能现状（8 核 / 16G，120 条真实内容，可复跑 `backend/scripts/bench_worker_concurrency.py`）

| 配置 | 数字 |
|---|---|
| 单条入库 | **292 ms**（此前 990 ms） |
| 并发 1 / 4 / 8 | 1.85 / **3.28** / 1.85 条/秒 —— **拐点在 4**（8 核，9 个进程会饿死嵌入服务） |
| 120 条批量 | **36.6 s**（此前 118.4 s） |
| 长录音转写 | 27.7× 实时（此前 5.2×） |
| 全量后端测试 | **2274 passed / 2 failed / 6 分 02 秒** |

并发 4 的天花板已不在业务代码，而在**嵌入服务的单推理线程**（一次只跑一个前向）。

---

## 当前事实（容易读错的点）

| 项 | 事实 |
|---|---|
| 容器栈 | **跑的还是 11-23 构建的旧镜像** ⇒ 今天的并发/合并/VAD 优化在容器里**未生效**；重建 `yishu-backend:local` 会让联调栈中断 |
| 预览镜像 | `yishu-preview:local`（12.6GB，含 xvfb 包装 `soffice-headless`）已重建并验证；Colima VM 仅剩 ~15G，再叠加构建易爆盘 |
| ASR 模型 | `backend/models/SenseVoiceSmall-onnx`（231MB）已就位，来源是仓库自带的 `scripts/prepare_sensevoice.py` |
| LLM 网关 | 本机 **未运行**：agent 依赖 `host.docker.internal:4001` 的 LiteLLM，未起时 agent 降级成兜底话术 ⇒ 对话链路不可用 |
| agent 独立 Key | `AGENT_DASHSCOPE_API_KEY` **不在 Infisical**；网关目前只能用主账号 key 顶（与"agent 用独立账号"的设计不符） |
| 部署密钥缺口 | `deploy/.env` **未配** `PROFILE_FIELD_ENCRYPTION_KEY` / `_HMAC_KEY` ⇒ 取保险箱解锁令牌会 500 |
| 分类器 | 训练集只有 `data/setfit_seed.json` **84 条手写样本**（7 类×12），评估集 14 条 ⇒ **任何"93% 精度"都不成立** |
| 分类公开语料 | 已下载微博情感 11.9 万 / ChnSentiCorp 7,766 / 头条新闻 ~80 万；脚本 `scripts/eval_setfit_corpus.py` 就绪但**按用户指示暂未执行** |

---

## 环境陷阱（会让人白查半天）

1. **全量测试会堆队列**：`test_file_intake` 在容器旧 worker（37s/条）跟不上时必红。判定方法：`docker exec yishu-v3-redis redis-cli -n 0 LLEN rq:queue:high`；清空后复测即绿。
2. **pytest 必须带 `--basetemp=/tmp/<新目录>`**，否则一次报 20 条 `FileExistsError`（不是代码问题）。
3. **`JWT_SECRET` 未配置**：容器用的是 config 里的默认 dev 值（34 字符）。本机造 token 不需要另设。
4. **嵌入服务自己不能带 `EMBEDDING_SERVICE_URL`**，否则启动期连自己（尚未监听）→ 直接退出，worker 退回本地加载模型，基准数字全废。

---

## 2026-11-30：镜像重建 + 行为验证 + 虚拟 key 现状

**镜像**：`yishu-backend:new` / `yishu-agent:new` 已构建并运行（旧 `yishu-agent-v3:local`、
`yishu-preview:local` 已删，镜像占用 27.2GB → 13.8GB）。构建方式是**增量**（以旧镜像为底座
覆盖源码）——因为 Docker 守护进程的代理 `192.168.5.2:54843` 已失效，拉不了 python 基础镜像。

**行为验证（真容器 + 真 PG + 真网关，已通过）**：
| 场景 | 结果 |
|---|---|
| 记一条（真实入口 backend `/api/v1/chat/messages`） | ✅ HTTP 200，落库 `事件 / 疲惫 / ["工作"]` |
| 记人（复述 → 点头 → 写入） | ✅ 落库 `王秀兰 / 老妈 / family`，不追问六维、不要分数 |
| 轨迹 | `validator_status=passed`，`tool_dist={read_skill,list_persons,record_person}` |

**行为验证抓到的真问题（已修）**：技能教模型回"记好了"，与 sp"存完不在话里报"冲突，
且撞共情守卫 `CHAT_004 acknowledge:no_ack`。已改为"先接住他刚说的事，再停"。

**虚拟 key（已启用）**：网关改为官方 `ghcr.io/berriai/litellm-database:main-latest` 容器，
数据落 Postgres `litellm` 库；`/key/generate` 可签发带模型白名单/预算/有效期的虚拟 key，
上游真 key 只在网关侧。已验证：虚拟 key → 后端 → agent → 工具循环 → 落库，HTTP 200。
细节与两个坑（本地 pip 版开库模式会缺 `prisma.builder`；官方镜像会丢 DeepSeek 的
`reasoning_content`）见 `deploy/litellm-gateway/README.virtual-keys.md`。
当前 agent 走 `qwen3.8-flash` + `AGENT_ENABLE_THINKING=false`。

**Docker 代理（已修）**：守护进程原带一个失效代理 `192.168.5.2:54843`，任何 `FROM python:...`
的干净构建都失败。已用无代理环境重启 colima（`env -u HTTP_PROXY ... colima start`），
现在 `docker pull` 正常。

**本轮固化的修复**：`deploy/up-app-tier.sh`（一键起 backend/agent/worker，固化
`AGENT_BACKEND_BASE_URL`、`AGENT_SERVICE_TOKEN`、`--add-host`、双别名 agent/agent-v3）；
`deploy/.env.production.template` 补变量与注释。

---

## 2026-11-30 上午：四项收尾

**① `search_memories` 偶发 `backend_timeout` —— 真因是后端被 OOM 杀掉。**
容器 `Exited (137)`，日志无异常。链路：Colima 仅 5.77GiB → 后端自己加载 BGE-M3（≈1.2GB）
→ 撑爆。compose 本来就有 `embedding` 服务（后端只调不加载），手起容器时漏了。
`up-app-tier.sh` 现在：先起 embedding 并等 `/health` 200（预热约 16s），再起 backend；
否则后端在预热前收到搜索会"回退本地模型"，同样 OOM。各容器加 `--restart unless-stopped`
与内存上限。实测搜索：首条 706ms（含预热），之后 27–31ms。

**② 共情守卫四处误判（已修，附回归用例）。** 判定 = 禁语/评判/诊断扫描 + 两轴要求型：
`name`（点名）与 `acknowledge`（承认）。改前四条真实好回复全被拦：
- `我妈住院了` / `妈住院了——…` → `name:no_addressee`（整词"妈妈"被"我"字挡掉）
- `昨天去看了海，风很大` / `风大的海边…` → `acknowledge:no_ack`（只比前 12 字的 2–4 字片段）
改后：name 轴接受人物核心字共现与实字重合 ≥3；ack 轴用实义汉字重合 ≥3，并排除时间字
（否则"记好了。今天早点休息。"会靠"今天点"蒙混）。`tests/guard` 13 → 21 passed。
端到端复验：两条原本 422 的输入现在 200。

**③ DeepSeek `reasoning_content` 400**：仍未能稳定复现；已加定向重试（错误文本命中才重发一次）
+ `AGENT_DEBUG_LLM_BODY=1` 抓包开关。

**④ `save_memory` 只能走真实入口**：设计使然（entry_id 由后端注入的 message_id 派生，防伪造）。
16 工具真调脚本已入库：`agent/scripts/verify_tools.py`。

**注意**：改完后端代码必须重建镜像（`--build` 或手工 build），容器不会自动跟着源码变。

---

## 远端分叉（2026-11-29 发现，未解决 —— 动手前必须读）

本机 `develop` 与 `origin/develop` 是**两条架构不同的线**，不能直接 merge：

| | 本机 develop（本地 69 个提交，从未推送） | origin/develop（远端 8 个提交，他人推送） |
|---|---|---|
| 纲领提交 | `a233616`「删旧五角色架构 + 建新单 Agent 工具链」 | `9e59318` 退役 B-3 明文字段、`5e115b3` 消息 ID 按主键校验 |
| `agent/src/` 有 | `chat_service / graphs / skills / storage / tools / web / yishu` | `api / harness / judge / jobs / memory / ports / prompts` |
| `agent/src/` 无 | `api / harness / judge / jobs` | `chat_service / graphs / skills` |

直接 `git merge origin/develop` 的结果：**33 个冲突，20+ 个是"本地删了、远端又改了"的
agent 文件**（`agent/src/adapters/*`、`harness/*`、`judge/*`、`api/routes.py` 等）。

另有两处**同题异解**必须注意：

1. 远端 `5e115b3`（消息 ID 按主键类型 + 并发双写收敛）与本机 `afcf58b` 修的是同一个
   `load_owned_entity` 缺陷 —— 合并时会互撞，不要盲目都留。
2. 远端 `9e59318` 退役 B-3 明文字段，与本机的 backend 改动也可能冲突。

**处置要求**：先把"以哪套 agent 架构为准"拍板，再决定合并方式；在此之前不要 merge、
不要 force push。若只是要把某几项改动带过去，用 cherry-pick 到基于 `origin/develop`
的新分支，不要动本地 69 个提交的结构。

---

## 下一步（按优先级）

1. **决定是否重建容器镜像**：不重建，今天的优化只在源码；重建，联调栈中断十几分钟。
2. **补 `AGENT_DASHSCOPE_API_KEY`**（独立账号）并把 LiteLLM 网关纳入常驻，否则对话链路本机不可用。
3. **补 `PROFILE_FIELD_*` 到 `deploy/.env`**，否则保险箱取票 500。
4. **分类数据**：要么按 `scripts/eval_setfit_corpus.py` 跑 4 类跨源评估（10 分钟，得真实下限），要么直接组织真人标注 300 条（能直接过 M1 门禁 75%）。
5. **`test_b5_adversarial::..._dual_write_converges`**：并发同键撞唯一约束的存量竞态，未修。
6. **`STATE.md` 之外仍待更新**：`progress.md`、`feature_list.json`（13 条 in-progress 违反"只允许 1 条"约定）。

---

## 未通功能（用户视角）
| 功能 | 状态 |
|---|---|
| 家庭组 / 权限 / 交接 / 老人端 | 未实现（后端无 family 模块） |
| 回响"追问一条" | 未做（核心在客户端） |
| 时间错乱"时间存疑"标记 | 未合入主干（代码在归档分支） |
| 微信"收+找" | 生产不可用（卡企微三件套 / AppID） |
| 保险箱 / 授权 / 导出 | **端点齐、真链路已验通过**（此前被误记为"半成品"） |
| 语音转写 | 短音频可用；长录音经本轮回炉后可用 |

---

## 判断当前状态的入口

1. 本文件（现状）→ 2. `git log --oneline -5`（与上面的 HEAD 对照，不一致即以 git 为准）→ 3. `git status --short`（是否干净）→ 4. `docker ps`（容器是否为新镜像）。
