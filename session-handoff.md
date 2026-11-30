# Session Handoff — 忆述光华（交接说明）

> **版本**：2026-11-30 交接版 ｜ **分支**：`develop` ｜ **HEAD**：`eeae23a`
> ⚠️ **本文件不承担「当前状态」**——那是 [`STATE.md`](STATE.md)（下一步/阻塞/关键数字的唯一来源）。
> 本文件只回答两件事：**接手前必须知道的纪律红线**（§1，长期有效）、**上一次交接做了什么**（§0）。
> 历史交接全文见 git / `progress.md`；本文件不滚雪球。

## 0. 本次交接（2026-11-30）

**主题**：本地栈重建 + 记忆域行为验证收口。

- 🔴 **本轮三个头号根因**：
  ① **后端被 OOM 杀掉**（`Exited 137`，日志无异常）——Colima 仅 5.77GiB，后端自己加载 BGE-M3（≈1.2GB）
     就撑爆；表现为"搜索超时"。修法：起独立 `embedding` 服务，**等它 `/health` 200（预热 16s）再起后端**，
     否则后端在预热前收到搜索会"回退本地模型"，同样 OOM。
  ② **`AGENT_BACKEND_BASE_URL` 未配**——客户端读这个名字，只配旧的 `BACKEND_BASE_URL` 会静默回落
     `127.0.0.1:8010`（容器内指向自己）⇒ 所有记忆/人物工具 `network` 失败，而模型只会说"服务连不上"。
  ③ **质量校验失败会整轮重跑 agent**——`save_memory` 被重放，一轮 21s。已改为"只改写这一句"；
     应用层不再重试，重试只留网关一层（`num_retries: 2`）。
- **栈**：`yishu-backend:new` / `yishu-agent:new` 运行中；`deploy/up-app-tier.sh` 一键起
  embedding→backend→agent→worker（顺序、内存上限、`--restart` 全固化）；网关为官方
  `litellm-database` 容器 + DB 模式，虚拟 key 可签发/计费（`deploy/litellm-gateway/start-db.sh`）。
- **验**：15 轮真实入口对话 **14/15 通过、触达 13 个业务工具**（`scripts/e2e/run_15_turns.py`）；
  11 种文件样本上传 **10 通过**（json 被魔数白名单拒，`CONTENT_006`）；16 工具逐个真调
  （`agent/scripts/verify_tools.py`）。
- **未做完**（有前置条件，不做无验证的改动）：
  ① 上传文件的**正文对 agent 不可见**（`find_file` 只返回文件名/大小/时间）⇒ 无法总结文档内容；
  ② `update_memory_summary` / `link_memory_to_collection` / `get_knowledge_summary` 在对话里触发不到；
  ③ 15 轮验证尚未接进 CI（当前手动脚本）。
- **未提交**：无（push 留用户）。

## Harness Markers（机器可读 · 双语）

> 供通用 harness 工具（如 harness-creator 的 `validate-harness.mjs`）识别——其判据为英文关键词。
> **实质内容以上文中文为准**；本块只是指针，指向唯一来源，避免第二次漂移。

- Last Updated: 2026-11-30
- Current State: 见 [`STATE.md`](STATE.md)（唯一「当前状态」）
- What: 本地栈重建（embedding 拆分 / 一键起栈 / 虚拟 key）+ 记忆域行为验证收口 + 重试按标准收敛
- Current Objective: 让真环境可复现地跑通，并让"验证"覆盖全部工具而非只跑单测
- Next: 文件正文可读 → 三个工具补对话入口 → 15 轮接进 CI
- Recommended Next Step: 读 `STATE.md`「下一步」+ `docs/harness/目标Harness设计_v2.md` §9 实现落点
- Blockers: 上传文件正文不可读（缺能力）；合规/凭证类非代码阻塞仍在
- Files: `deploy/up-app-tier.sh` · `deploy/litellm-gateway/start-db.sh` · `scripts/e2e/*` · `agent/scripts/verify_tools.py` · `STATE.md`
- Next Session: `./deploy/up-app-tier.sh` → `./deploy/litellm-gateway/start-db.sh` → `python scripts/e2e/run_15_turns.py`

## 1. 🔴 工作区红线（新同学必读）

### 1.1 git-safety 铁律

| 铁律 | 规则 |
|---|---|
| 第零定律 | **git ref 会静默失败**。每次 commit 后必三通道核对：`git rev-parse HEAD` + `git log --oneline -1` + `git for-each-ref refs/heads/<分支>`。不一致即真身未更新。 |
| 工作目录 | 仓库根是 `/Users/silver/GHapp`（macOS）。用绝对路径，不要假设 `cd` 会保持。 |
| ☢️ client/ 地雷 | `client/` 任何 git 写操作可能触发杀软**批量删除工作树文件**。commit 后必 `git status --short -- client` 查 ` D`，发现立即 `git checkout -- client/` 还原。 |
| 禁 `git add -A` | 并行环境会扫入未知文件/密钥。一律**逐路径 add**。 |
| 超时 | 所有 git 操作给足超时（user 铁律，毁了历史担待不起）。 |

### 1.2 pre-commit 门禁（AGENTS.md 强制，禁 `--no-verify`）

`scripts/review_agent.py` 快通模式，检查：Python 语法 / ruff lint / **密钥扫描** / TODO 统计 / **lessons 强制登记**。

**lessons 强制登记闭环陷阱（亲踩，反复卡了 4 次）**：
- 任一次失败会写 `.cowork-temp/last-failure.json` 记录失败时间戳。
- 之后必须 `python scripts/lessons.py add --error "…" --root-cause "…"` 登记新教训，且**教训时间戳须晚于最后一次失败时间**，否则持续阻断 commit。
- ⚠️ 教训文本本身不得含 `password=` / `secret=` 等密钥正则字面量——否则二次触发密钥门禁；且**每次失败提交会刷新失败时间戳**，把你的教训"变旧" → 再登记一条。正确顺序：**修复到通过 → 登记新教训 → 立即提交**。
- 密钥只走 Infisical（`skills/infisical-secrets/SKILL.md`），永不硬编码/提交。

## 2. 📚 权威信息源（不要凭记忆，先读这些）

| 文件 | 用途 |
|---|---|
| `STATE.md` | 唯一「当前状态」：下一步 / 阻塞 / 关键数字 |
| `docs/决策台账.md` | 术语消歧 + 决策 + **待拍板唯一登记簿** + §7 未关闭缺陷 |
| `docs/harness/目标Harness设计_v2.md` | **唯一目标架构口径**（主链、Lingqu 网关、写/读/召回、实现落点） |
| `progress.md` | 已完成项速查卡（时间线，追加在末尾） |
| `feature_list.json` | 特性状态（允许并行 in-progress，每条须交代余项） |
| `docs/lessons.md` | 踩坑台账（程序化强制登记）；`docs/lessons-主题索引.md` 按根因族复盘 |
| `docs/远期待办总账.md` | A 后端契约缺口 / B 客户端远期 / C 验收悬账 / P 性能 |

**漂移门禁**：`python scripts/audit_harness.py all`（四轴：契约双向对拍 / 客户端漂移 / ORM 模型使用率 / 导出-引用可达性）。

## 3. 🚧 非代码阻塞（按优先级）

1. **凭证**：企微 `WECHAT_TOKEN` / `WECHAT_ENCODING_AES_KEY` 缺失（Infisical dev）；M1 服务器 / M4 证书 / M6 DCloud 签名未齐。
2. **`AGENT_DASHSCOPE_API_KEY`**：独立账号 key 不在 Infisical，网关暂用主账号 key 顶。
3. **数据**：正式真值数据未采集（B/C/D 真值 + A 批负样本 + 正式文案库）。
4. **合规 / 上架前置**：ICP 备案（法定 20 工作日）、软著、企微认证、隐私政策备案号 in-app 展示、算法备案。

## 4. 🧩 代码侧遗留（以 `STATE.md`「下一步」为准）

- **文件正文不可读**：agent 只拿到文件名/大小/时间，无法总结上传文档内容——需新增"读文件正文"能力。
- **三个工具无对话入口**：`update_memory_summary` / `link_memory_to_collection` / `get_knowledge_summary`。
- **`test_b5_adversarial::..._dual_write_converges`**：并发同键撞唯一约束的存量竞态，未修。
- **15 轮验证未接 CI**。

## 5. 📱 真机 / 环境要点

- nova 11 = `DKS9K23526028855`；统一 system **adb v41**（HBuilderX 内嵌 v36 会互杀 server）；每次 cli launch 后必补 `adb reverse`；EMUI **纯净模式**拦 install 且零提示——先关再装。
- 改 `client/` 前先读 `skills/hbuilderx-uniappx-runloop/SKILL.md`；真机验收先读 `skills/android-media-e2e/SKILL.md`。
- **本机容器栈用 Colima**（不是 Docker Desktop）：`colima status` 确认在跑；五件套起法见 `deploy/up-app-tier.sh`。

## 6. 🚀 新会话启动

`AGENTS.md` Startup Workflow → 本文件 → `./init.sh` → `git log --oneline -8`。

## 7. 历史交接存档（一行一届）

- **2026-08-25** ASR/语音会话（FunASR Flash + SenseVoice ONNX 情绪异步两段，状态四态，生产拒 mock）。
- **2026-08-26** 开发 Wave 1→3（pytest 312→420，CI #21 首绿，技术债 P0 八项，Wave 4 J/L/K 落地）。
- **2026-08-27** 收尾 Wave 1（UTS 编译基线修复 + P0-2 搜索性能 + A3/D1 补集成）。
- **2026-08-28** 收尾 Wave 3（真机 7 清单全终态，缺陷 D-01~D-21 + O-1/O-2，4a/4b 收口）。
- **2026-08-29** harness 台账整饬（决策台账 + lessons 主题索引）；R1 波 fix/4b 八枚 + 暗物质审计 O-3。
- **2026-09-01** 跨窗合流波：wrap1 UI 还原 + 5.24 迁移 17 枚合流 `cea5025`。
- **2026-09-02~04** missing-pages 施工窗（W0-W5 画布还原）。
- **2026-09-11** UTS 插件修复工单（D-18/D-19 原生能力对收口推进）。
- **2026-09-13** 交接提交（`713055f` 推送 origin/develop）。
- **2026-10-14** 接线缺口与性能根因修复（坐标系偏移 / 编译门假通过 / 镜像降级静默）。
- **2026-11-30** 本地栈重建 + 记忆域行为验证收口（OOM 根因 / 一键起栈 / 虚拟 key / 重试收敛 / 15 轮验证）。
