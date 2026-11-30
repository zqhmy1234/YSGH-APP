# D1 预览派生层 · 部署与安全说明（2026-11-28）

> 适用范围：Agent 工具集 D1 `find_file` 的文件卡片预览 —— Office 文档（doc/docx/xls/xlsx/ppt/pptx/csv）
> 经 headless LibreOffice 异步转成 PDF/HTML 派生件，供客户端卡片渲染。
> 需求口径：`find_file` 返回文件卡片（文件名/大小/时间）与可渲染的派生件；Office 文档预览异步转 PDF/HTML，
> 转不出来时降级为原文件下载，不阻塞检索。
> 资源依据：`docs/服务器规格核算_20260921.md` §0/§2/§7。
>
> **状态：本机无 docker / 无 soffice，以下命令均未在本机实测**；语法已用 `yaml.safe_load` 与
> `git diff --check` 静态校验，上机后须按本文 §6 回填实测值。

---

## 1. 组件与文件清单

| 文件 | 作用 |
|---|---|
| `deploy/Dockerfile.preview` | 转换镜像：`python:3.11-slim` + LibreOffice Writer/Calc/Impress + `fonts-noto-cjk` + `fontconfig`，非 root(uid 10001) |
| `deploy/docker-compose.yml` → `preview` 服务 | 编排：profile=`app`、共用 Redis 实例 + 独立 `preview` 队列、不 publish 端口、CPU/内存 limits、日志轮转、只读根 + tmpfs |
| `deploy/.env.production.template` | 无新增必填项；preview 直接复用既有 `REDIS_URL` / `DATABASE_URL` 等 env |

镜像**不烘模型**（无 BGE-M3/SetFit/SenseVoice），因此**不挂** backend 的 `backend/models:ro`
与 HF 缓存卷；它 import 的是同一份 backend 代码基线，转换 worker 属于 backend 侧实现。

---

## 2. 拓扑 A · 容器化（本项目实际采用的部署方式）

前置：宿主已按 `deploy/README.md` 配好 `deploy/.env`（`chmod 600`），且 8核16G/60G/5Mbps。
所有命令在**仓库根**执行（`deploy/.env` 由 compose 自动加载）。

```bash
# 构建（--profile app 才把业务容器纳入）
docker compose -f deploy/docker-compose.yml --profile app build preview

# 启动转换 worker（依赖 redis/postgres 健康后启动）
docker compose -f deploy/docker-compose.yml --profile app up -d preview

# 观察
docker compose -f deploy/docker-compose.yml ps preview
docker compose -f deploy/docker-compose.yml logs -f preview
```

编排要点（与既有 backend/worker/agent 完全同构）：

- `profiles: ["app"]` —— 与业务容器同开关；拓扑 B 下不启用。
- `env_file: *app-envfile` + `environment: *app-env` —— 四个 URL 全用服务名覆写
  （`REDIS_URL=redis://redis:6379/0`、`DATABASE_URL=...@postgres:5432/...`、`QDRANT_URL=http://qdrant:6333`、
  `AGENT_SERVICE_BASE_URL=http://agent:8300`）。**整段照抄 worker，不挑着写**：
  漏覆写就会拿 `.env` 里的 `127.0.0.1` 去连，而容器内 `127.0.0.1` 是自己，属于本项目
  反复踩过的"静默连不上"坑（compose 文件 152–157 行有事故记录）。
- 不挂模型卷、不 publish 端口、`logging: *default-logging`。

---

## 3. 拓扑 B · 宿主 systemd（仓库原作者的方案，可选）

容器只承载 postgres/redis/qdrant；转换 worker 跑在宿主，需要 Python 3.11 venv + 系统级 soffice。
**宿主需自行准备非 root 服务账号**（下文用 `yishu` 举例）：

```bash
# 1) 系统级依赖：只装三件套，不装 libreoffice 全套
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  libreoffice-writer libreoffice-calc libreoffice-impress \
  fonts-noto-cjk fontconfig
sudo fc-cache -fv

# 2) 确认非 root 账号能写自己的 profile 目录
sudo -u yishu env HOME=/tmp SAL_USE_VCLPLUGIN=gen \
  soffice --headless --version

# 3) 转换 worker 由 yishu 账号运行；systemd unit 建议显式声明
#    User=yishu
#    Environment=HOME=/tmp
#    Environment=SAL_USE_VCLPLUGIN=gen
#    Environment=REDIS_URL=redis://127.0.0.1:6379/0
# ⚠️ 关键：宿主拓扑的 127.0.0.1 是对的（redis 端口绑 127.0.0.1），容器内则必须用服务名 —— 不要混用。
```

systemd 侧不复用 `deploy/systemd/` 下既有 unit（那是 api/worker/agent 的）；转换 worker 的
unit 由使用方按本节的 `User=` / `Environment=` 口径新增，并纳入既有日志轮转策略。

> 拓扑 B 的宿主加固责任：以 `sudo -u yishu` 或 unit 的 `User=` 确保非 root；不要把
> `HOME` 指向 `/root`；不得开放任何转换侧监听端口。

---

## 4. 验证命令（上机后逐条执行）

### 4.1 镜像内 soffice 可用

```bash
# --no-deps 仅为验证二进制，不必等 redis/postgres 起来
docker compose -f deploy/docker-compose.yml --profile app run --rm --no-deps \
  preview soffice --version
```

期望输出 `LibreOffice x.y.z ...`，且进程用户为 `uid 10001`（可在镜像内追加 `id` 验证）。

### 4.2 实际转换一页文档（含中文，验证字体）

```bash
# 把样例放进宿主临时目录并挂进容器（--no-deps 避免依赖未起时阻塞）
mkdir -p /tmp/preview-verify
cp /path/to/样例.docx /tmp/preview-verify/sample.docx
docker compose -f deploy/docker-compose.yml --profile app run --rm --no-deps \
  -v /tmp/preview-verify:/work \
  preview \
  sh -c 'soffice --headless --norestore --nodefault --nolockcheck \
    -env:UserInstallation=file:///tmp/lo_verify \
    --convert-to pdf --outdir /work /work/sample.docx && ls -l /work/sample.pdf'
```

验收：`sample.pdf` 生成且中文不乱码（CJK 字体生效）。若容器因 `read_only: true` 拒写
`/work`，检查挂载是否为读写挂载（挂载卷不受只读根影响）。

### 4.3 队列连通性

```bash
docker compose -f deploy/docker-compose.yml --profile app exec preview \
  python -c 'import os; from redis import Redis; r=Redis.from_url(os.environ["REDIS_URL"]); print(r.ping())'
```

期望 `True`。若为 `False`，九成是 env 漏覆写成 `127.0.0.1`（见 §2 铁律）。

### 4.4 中文与字体缓存

```bash
docker compose -f deploy/docker-compose.yml --profile app run --rm --no-deps \
  preview fc-list :lang=zh | head -5
```

---

## 5. 缓存 key 规则、失败降级与安全边界分工

### 5.1 缓存 key（产物命名）

设计口径（设计稿 304/314/328 行）：派生件落对象存储**独立 key**，按
`sha256(文件内容 + 转换引擎版本)` 命名缓存。

- 输入 = 原件字节 + LibreOffice 版本号（`soffice --version` 输出串，随镜像升级而变化）；
- 命中 = 同内容且同引擎版本 → 直接返回既有派生件 URL，**不重复转换**；
- 引擎版本升级 → key 自然变化 → 自动重转一次，旧产物由对象存储生命周期策略回收；
- **失败不写缓存**：空产物/半成品不得落 key（避免污染命中、把坏预览永久缓存）；
- 派生件 key 与原件 `contents.cos_key` 分命名空间，防止误删原件。

### 5.2 失败降级行为

| 失败场景 | 行为 |
|---|---|
| soffice 转换报错 / 超时 / OOM 被 cgroup 掐断 | worker 捕获异常，**不写派生件 key**；文件卡片降级为"仅下载"（只有 15 分钟 TTL 的下载 URL，无预览 URL） |
| 临时文件超 `/tmp` 512m tmpfs | 转换失败 → 同上降级；不落宿主盘 |
| Redis 不可用 | RQ 任务留在队列（`--maxmemory-policy noeviction` 保证不被逐出）；恢复后继续消费，不静默丢任务 |
| 签票失败 / 存储故障 | 返回 `unavailable`，不给空 URL、不编造（设计稿 282/320 行） |
| 非本人 / 已软删 / 找不到 | 分别返回 `rejected` / `not_found`，不给卡片（设计稿 282/320 行） |

> 降级的核心原则：**宁可没有预览，也不给半成品或伪造 URL**。所有失败态对用户说得清是哪一种。

### 5.3 安全边界：谁负责什么

| 层 | 负责的安全措施 | 载体 |
|---|---|---|
| **镜像** | 非 root(uid 10001)；`HOME=/tmp`（LibO profile 可写且随容器销毁）；`SAL_USE_VCLPLUGIN=gen`（禁 X11 fallback）；只装 Writer/Calc/Impress 三件套；构建期 `fc-cache -fv` | `deploy/Dockerfile.preview` |
| **编排** | 不 publish 端口；`read_only: true` + `/tmp` 512m tmpfs；`cap_drop: ALL`；`no-new-privileges:true`；CPU 2 核 / 内存 2G 硬顶；日志 `max-size 10m × 3` | `deploy/docker-compose.yml` |
| **转换代码（backend 侧实现）** | 每次转换独占 `-env:UserInstallation=file:///tmp/lo_<sha8>`（finally 中 rmtree 清理）；`--headless --norestore --nodefault --nolockcheck`；**禁宏**（LibO 默认不执行 VBA，且不开 `--accept`/socket UNO）；**OLE 静态渲染**（不激活嵌入对象、不执行嵌入脚本）；**外链由代码剥离**（清除外部链接/远程模板引用，不依赖容器网络）；产物 sha256 命名、失败不落缓存 | backend 侧 `app/workers/preview_job.py`（已对齐） |
| **签票 / 对象存储** | 预览 URL 5 分钟 TTL、下载 15 分钟 TTL、绑 `ResponseContentDisposition=inline`；端点 `include_in_schema=False`；`agent_service_user` + `X-On-Behalf-Of` 归属校验；现签现发不落库 | backend 服务间端点 |
| **Agent / 客户端** | Agent 不把文件字节读进模型上下文，只传卡片元数据；HTML 产物经 DOMPurify；PDF 走 PDF.js + Range 分片；失败态按 §5.2 文案渲染 | agent 侧 D1 + 客户端 |

> 边界要点：镜像只保证"进程拿不到 root、profile 写不到宿主盘"；**宏/OLE/外链的防御必须由
> 转换代码在解析文档前完成**，容器层无法替代 —— 故两层参数缺一不可，禁止任一侧单独上线。

### 5.4 资源护栏依据

- 核算书 §2：常驻模型账 9–11G，16G 是硬门槛；§7 判据 `free -m` used < 12G。
- 既有容器护栏合计约 12.7g（postgres 768m + redis 384m + qdrant 768m + backend 6g +
  worker 4g + agent 768m）。转换层给 2G 内存硬顶 + 2 核封顶：soffice 失控时由 cgroup
  掐断，不让它挤占 backend/worker 的推理内存（16G 机器曾实测 OOM）。
- `cpus: "2.0"` 取的不是"加速"而是"并行不饿死"：核算书 §0 明确 8 核的价值在并行，
  且 `torch.set_num_threads(4)` 已写死，部署不得放大线程数。

---

## 6. 实测状态 & 上机回填清单

更正（2026-11-28）：此前"本机无 docker/无 PG"是误判——本机 Docker 正常（8 个业务容器在跑），
PG 在 `yishu-v3-postgres` 容器里且映射到宿主 `127.0.0.1:55432`，只有 soffice 原本没装。
PyMuPDF 装不上也是误判：pypi.org 官方源拉 64MB wheel 超时（curl exit 28 → 上层 SIGTERM 137），
换清华镜像 45ms 装好。

**已实测（2026-11-28，真机非 mock）**：

| # | 项 | 实测方式 | 结果 |
|---|---|---|---|
| 1 | apt 装 LibreOffice + CJK 字体 | `debian:12-slim` 容器里 `apt-get install libreoffice-writer fonts-noto-cjk` | ✅ exit 0，`/usr/bin/soffice` 存在 |
| 2 | 中文 docx → PDF 真转换 | 用生产同款参数（`--headless --norestore --nodefault --nolockcheck -env:UserInstallation=file:///tmp/lo_*`）转换含"体检报告/血压 138/86"的 docx | ✅ 14KB PDF，pymupdf 提取中文正确 |
| 3 | PDF 首页缩略图（PyMuPDF） | 真生成中文 PDF → `render_pdf_first_page()` | ✅ 输出 PNG，中文正常 |
| 4 | PG 真库可达 | `docker exec yishu-v3-postgres psql` + 宿主 55432 直连 | ✅ 48 张表，测试可连 |
| 5 | 测试环境换源 | `UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple` | ✅ pypdf/docx/pptx/qdrant/pymupdf 全装上 |

**仍需上机验证**（本机无法覆盖的部分）：

| # | 未实测项 | 验证方式 | 判据 |
|---|---|---|---|
| 6 | `read_only: true` + `cap_drop: ALL` 下 soffice 是否正常 | compose 起 preview 服务后转换一份文档 | 无 EROFS / EPERM |
| 7 | `/tmp` 512m tmpfs 对 50MB 上限文档是否够用 | 传 50MB docx 转换 | 不达 tmpfs 上限 |
| 8 | 队列连通与 RQ 消费 | `docker compose logs preview` | 任务被消费、extra 回写 |
| 9 | `deploy.resources.limits` 在目标 Compose v2 生效 | `docker stats preview` | MEM 上限 2GiB |
| 10 | COS 生产后端 presigned（非 /media 代理路径）的 Content-Disposition 与分片 | 上 COS 后签票实测 | PDF.js 可翻页 |

> 回填后同步 `docs/服务器规格核算_20260921.md` §7 校验表与 `docs/决策台账.md`。

### 6.1 派生对象的生命周期（exports/ 与 previews/）

对象存储不会自动回收 15 分钟过期的票据 URL 背后的对象——`exports/` 与 `previews/`
前缀下的对象永久留存，必须配生命周期规则。二选一：

**COS（推荐）**：在存储桶控制台配 lifecycle rule，按前缀设过期：

| 前缀 | 过期天数 | 依据 |
|---|---|---|
| `exports/` | 1 天 | 导出票 15 分钟，1 天足够宽限 |
| `previews/` | 30 天 | 缓存命中靠对象存在性；30 天后重转一次，成本可接受 |

**MinIO**：`mc ilm rule add ALIAS/BUCKET --prefix exports/ --expire-days 1`，
再对 `previews/` 加 `--expire-days 30`。

fs/fake 后端仅开发/测试用，不需生命周期规则。当前无 list_objects 接口，
故不用 Python job 扫前缀（COS/minio 全量列举成本高）；生命周期规则是对象存储的原生能力。

---

## 7. 与 backend 侧实现方已对齐的接口（2026-11-28）

已与 backend 侧工程师逐项确认，本部署配置与代码实现口径一致：

- **入口**：`python -m app.workers.preview_job`，worker 在 `if __name__ == "__main__":`
  下常驻，对应仓库路径 `backend/app/workers/preview_job.py`（team-lead 派单写死路径）。
- **队列**：**独立队列 `preview`**，入队端用 `enqueue_unique(..., queue_name="preview")`，
  worker 只监听 `preview`，**不复用 high/low** —— 防止 preview 容器抢走 worker 的面摊任务。
- **env**：`REDIS_URL`（队列）+ `DATABASE_URL`（回写 `contents.extra.preview_key`）必需；
  对象存储沿用 `STORAGE_BACKEND` / `COS_*`。`QDRANT_URL` 本 worker 不用，但整段 `*app-env`
  覆写成服务名无害，保留。
- **临时文件**：全部走 `tempfile` 落 `/tmp`（对应 compose 的 512m tmpfs）；LibO profile 为
  `/tmp/lo_<sha8>`，finally 中 `rmtree` 清理。50MB 文档中间产物可控制在 512m 内。
- **范围裁定（2026-11-28 更正）**：PDF 首页缩略图**已恢复**——PyMuPDF 装不上是 pypi.org
  官方源超时误判，换镜像源后装上且真实中文 PDF 渲染实测通过。转换引擎为 LibreOffice
  + imageio-ffmpeg + PyMuPDF（PDF 首页 PNG）；requirements.txt 已声明 PyMuPDF>=1.24，
  镜像构建须用国内镜像源（见 §4 与 backend/requirements.txt 注释）。

- **上线前守门**：`python -m app.workers.preview_job` 要求该文件末尾存在
  `if __name__ == "__main__":` 常驻 RQ Worker 入口并只监听 `preview` 队列。若缺 main 块，
  模块 import 完即退出（`restart: unless-stopped` 会表现为容器反复重启）；若 worker 实际
  监听 `low`/`high`，独立队列隔离即失效。上线前按 §6 第 8 项核对。

若后续入口或队列名仍需调整，**只改 `deploy/docker-compose.yml` 的 `command` 一行**；
镜像内已拷入完整 backend 代码基线，无需重建镜像。
