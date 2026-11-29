"""RQ Worker 进程入口（P2-02 重构：内容 AI 管线已下沉 services/pipeline.py）

职责：仅进程启动入口（Windows SimpleWorker / Linux Worker 选择）与 RQ 任务注册。

启动命令：
  python -m app.workers.worker [queue...]
（默认队列：high,low——high=P0/P1 语音/照片，low=P2-P4 聚合/批量）

任务函数路径：app.services.pipeline.process_content（RQ pickle 依赖模块路径，
存量队列中旧路径 job 需在低峰期清空/重投，见 refactor-plan P2-02 风险控制）。

A2（P0-2）：启动 with_scheduler=True——RQ Retry 重投的任务先进入
ScheduledJobRegistry，只有 RQ Scheduler 会把到期任务搬回队列；不起 scheduler
则 retry 永不真正重投（配合 pipeline 的 re-raise 语义，缺一不可）。多 worker
部署时按队列 Redis 锁互斥，仅一个进程持有 scheduler 锁，其余自动跳过。
"""
from __future__ import annotations

import logging
import os
import sys

logger = logging.getLogger("yishu.worker")


#: worker 执行模型：`auto`（按平台）/ `simple`（进程内，不 fork）/ `spawn`（posix_spawn）/
#: `fork`（RQ 默认，每 job fork 一个 work horse）。见 get_worker_class 的取舍说明。
WORKER_CLASS_CHOICES = ("auto", "simple", "spawn", "fork")


def get_concurrency() -> int:
    """并发消费者数（`YISHU_WORKER_CONCURRENCY`，默认 1）。

    2026-11-29 吞吐实测：整条管线约 0.5s/条，其中嵌入只占 126ms——剩下 ~370ms
    是文本抽取/写 PG/写 Qdrant 的**串行往返**，不是算力。所以提速杠杆是并发，
    不是批量（批量实测在本机反而更慢：8 条 146ms/条、16 条 156ms/条）。

    ## 为什么用多进程而不是线程池
    RQ 3.0.1 的 `Worker.work()` 会**无条件**调用 `signal.signal(...)`
    （`rq/worker/base.py:603-606`），在非主线程里直接抛
    `ValueError: signal only works in main thread`。故并发只能靠多进程：
    每个子进程一个独立 Worker + 独立 Redis 连接。

    ## 为什么多进程现在很便宜
    嵌入已外置到常驻服务（`EMBEDDING_SERVICE_URL`），worker 子进程**不再持有
    BGE-M3/SetFit 权重** ⇒ 每个子进程只占几十 MB，不像以前那样一份模型几 GB。
    """
    raw = (os.environ.get("YISHU_WORKER_CONCURRENCY") or "1").strip()
    try:
        n = int(raw)
    except ValueError:
        logger.warning("YISHU_WORKER_CONCURRENCY=%r 非法，回落 1", raw)
        return 1
    if n < 1:
        logger.warning("YISHU_WORKER_CONCURRENCY=%r < 1，回落 1", raw)
        return 1
    # 上限保守：单机再高也压不出线性收益，反而放大 DB/Redis 连接数与抖动
    if n > 16:
        logger.warning("YISHU_WORKER_CONCURRENCY=%r 超过上限 16，按 16 处理", raw)
        return 16
    return n


def get_worker_class():
    """选择 RQ worker 类。

    ## 为什么需要这个开关（2026-11-29 队列吞吐排查，日志实证）

    RQ 3 的 `Worker.execute_job()` 就是 `fork_work_horse`——**每 job fork 一个子进程**。
    这带来两个独立的问题：

    1. **崩溃（macOS 必现）**：Apple 自 High Sierra 起禁止多线程进程 fork 后继续使用
       系统框架，子进程直接自杀：
         objc[pid]: +[NSCharacterSet initialize] may have been in progress in
         another thread when fork() was called. ... Crashing instead.
         Work-horse terminated unexpectedly; waitpid returned 6 (signal 6)
       ⇒ 每条任务 SIGABRT → Retry(10/30/90s) 反复重投 → 队列只增不减、内容永远 processing。
       RQ 官方为这类平台提供 `SpawnWorker`（os.posix_spawn，2.2.0 起）：
         "SpawnWorker uses os.posix_spawn() to avoid unsafe forking on
          platforms such as macOS."

    2. **慢（所有平台都中）**：fork/spawn 出来的子进程内存是全新的 ⇒
       `app/infra/embedding.get_model()` 与 `app/services/classifier._load()` 的
       `lru_cache` **在子进程里永远是空的**。实测：嵌入服务化之后，单条任务仍有
       ≈24s 花在重载 SetFit 分类器底座（`Loading SentenceTransformer from
       models/setfit-classifier`）。只有「进程常驻」才能让这两处缓存真正生效，
       即 `SimpleWorker`（进程内执行）。

    ## 结论（默认值按平台）
      · `YISHU_WORKER_CLASS` 显式指定时优先（simple/spawn/fork）。
      · Windows / macOS → `simple`：Windows 无 posix_spawn；macOS fork 必崩，
        而 dev 机上「进程常驻换缓存命中」的收益远大于隔离性损失。
      · Linux 容器 → 仍默认 `fork`（现网行为不变）；但**重模型部署建议显式设为
        `simple`**，否则每条任务都要重付一次模型加载。compose 的 worker 服务
        已显式设置，见 deploy/docker-compose.yml。

    ## SimpleWorker 的已知代价（官方原话）
      "not recommended for production use unless you fully understand these
       limitations"：无周期心跳（监控上长任务看起来像卡住）、改代码不热载、
      job 崩溃会带走 worker 进程本身（靠 restart policy 兜底）。
    """
    import os
    import platform

    choice = (os.environ.get("YISHU_WORKER_CLASS") or "auto").strip().lower()
    if choice not in WORKER_CLASS_CHOICES:
        logger.warning(
            "YISHU_WORKER_CLASS=%r 非法（可选 %s），回落 auto",
            choice,
            "/".join(WORKER_CLASS_CHOICES),
        )
        choice = "auto"

    if choice == "auto":
        choice = "fork" if platform.system() == "Linux" else "simple"

    if choice == "simple":
        from rq.worker import SimpleWorker

        return SimpleWorker
    if choice == "spawn":
        from rq.worker import SpawnWorker

        return SpawnWorker
    from rq import Worker

    return Worker


def _sweep_orphan_contents() -> None:
    """启动期 + 周期性巡检：把「DB 说 processing、队列里没 job」的残骸关掉。

    ## 为什么必须有（2026-10-31 现场）
    库里 4590 条 `processing` 中 4579 条 >24h（最老两个月前），而 RQ 队列长度是 **0**、
    抽样 200 条在队列里一条 job 都没有 ⇒ 它们是**永远不会被消费的孤儿**：
    既让内容没有打标/向量（搜索永远召回不到），又让「积压」看起来永远清不完。
    根因是入队失败 / job 过期 / worker 崩溃都会留下残骸，而**没有任何回头看的一致性巡检**。

    ⇒ 这里在 worker 启动时跑一次，并每 3 小时再跑一次（守护线程）。
    只处理「早于 30 分钟」的，避免误伤正在跑的任务；判定与清理逻辑复用
    `scripts/close_orphan_contents.py`，保持单一事实源。
    """
    import os
    import threading
    import time

    def _once() -> None:
        try:
            import subprocess
            import sys as _sys
            from pathlib import Path

            backend_dir = Path(__file__).resolve().parents[2]  # backend/
            script = backend_dir / "scripts" / "close_orphan_contents.py"
            if not script.exists():
                logger.warning("孤儿巡检脚本缺失：%s", script)
                return
            # 子进程必须带 PYTHONPATH=backend，否则 `from app.core.config import settings` 直接失败
            env = os.environ.copy()
            env["PYTHONPATH"] = str(backend_dir)
            # 脚本路径来自仓库内固定目录（非外部输入），故豁免 S603；失败由 returncode 判定
            # 而非抛错，故显式 check=False（PLW1510 要求写出来）。
            r = subprocess.run(  # noqa: S603
                [_sys.executable, str(script)],
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
                cwd=str(backend_dir),
                env=env,
            )
            tail = (r.stdout or r.stderr or "").strip().splitlines()[-3:]
            if tail:
                logger.warning("孤儿内容巡检：%s", " | ".join(tail))
        except Exception as exc:  # noqa: BLE001 —— 巡检失败绝不能拖垮 worker
            logger.warning("孤儿内容巡检失败（不影响消费）：%s", exc)

    def _loop() -> None:
        while True:
            time.sleep(3 * 3600)
            _once()

    _once()
    threading.Thread(target=_loop, name="orphan-sweeper", daemon=True).start()


def _configure_logging() -> None:
    """让 app 侧 INFO 日志真正可见（2026-11-29 队列吞吐排查）。

    此前 worker 进程没有配置根 logger，默认 WARNING 级 ⇒ `app.services.pipeline`
    的 JOB_START/JOB_END、`app.infra.embedding` 的模型加载耗时等埋点**全被吞掉**，
    排查队列问题时只能靠 RQ 自身日志猜。级别可用 `YISHU_LOG_LEVEL` 覆盖。
    """
    import os

    level = (os.environ.get("YISHU_LOG_LEVEL") or "INFO").upper()
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("yishu").setLevel(level)


def _run_single(
    queues: list[str], *, run_sweep: bool, run_scheduler: bool, index: int
) -> None:
    """跑一个 RQ worker 直到退出。并发消费者 = 本函数的多个进程实例。

    `queues` 传队列**名**而不是 Queue 对象：spawn 子进程要 pickle 参数，
    传名字让子进程自己 `get_queue()` 重建绑定，避免序列化 Redis 连接。
    """
    _configure_logging()

    from app.core.config import settings as _settings
    from app.core.queue import get_queue, redis

    worker_cls = get_worker_class()
    worker = worker_cls([get_queue(q) for q in queues], connection=redis)
    logger.info(
        "RQ worker 启动：class=%s pid=%s 实例=%s 队列=%s 巡检=%s 调度器=%s | "
        "EMBEDDING_SERVICE_URL=%s redis=%s",
        worker_cls.__name__,
        os.getpid(),
        index,
        queues,
        "on" if run_sweep else "off",
        "on" if run_scheduler else "off",
        getattr(_settings, "embedding_service_url", "") or "<未配置>",
        str(getattr(_settings, "redis_url", "")),
    )
    # 巡检只在其中一个实例里跑（并发时由父进程跑一次，见 main），避免 N 份重复扫描。
    if run_sweep:
        _sweep_orphan_contents()
    # 调度器同理只留一个：多个 scheduler 会重复把 Retry 任务搬回队列。
    worker.work(with_scheduler=run_scheduler)


def main() -> None:
    """启动 RQ worker（python -m app.workers.worker [queue...]）

    并发由 `YISHU_WORKER_CONCURRENCY` 控制（默认 1 = 老行为，逐字不变）。
    """
    import multiprocessing
    import signal
    import time

    _configure_logging()

    from app.core.queue import QUEUE_HIGH, QUEUE_LOW

    queues = sys.argv[1:] or [QUEUE_HIGH, QUEUE_LOW]
    # 预导入任务函数（RQ 从模块路径反序列化，确保可导入）
    from app.services import pipeline  # noqa: F401  —— 注册 process_content
    from app.services.events import run_user_aggregation  # noqa: F401  —— 注册聚合任务（F3）
    from app.services.llm_ops.base import llm_available
    from app.services.pipeline import tag_content  # noqa: F401  —— 注册 BA3 AI 打标任务（low 队列）

    if not llm_available():
        logger.warning(
            "DASHSCOPE_API_KEY 未配置（或 MOCK_EXTERNAL_AI=true）——"
            "AI chips 打标与照片 AI 描述将跳过（配置缺失路径，主内容 done 不受影响）"
        )

    concurrency = get_concurrency()
    if concurrency == 1:
        _run_single(queues, run_sweep=True, run_scheduler=True, index=0)
        return

    # ── 多进程并发 ───────────────────────────────────────────────────
    # 父进程不消费，只做：一次性孤儿巡检 + 起 N 个子 worker + 信号转发/监督。
    _sweep_orphan_contents()
    ctx = multiprocessing.get_context("spawn")  # 显式 spawn：macOS fork 必崩，Linux 也避免继承已加载的 torch
    children: list[multiprocessing.Process] = []
    for i in range(concurrency):
        proc = ctx.Process(
            target=_run_single,
            kwargs={
                "queues": queues,
                "run_sweep": False,          # 父进程已巡检过
                "run_scheduler": i == 0,     # 只留一个 scheduler
                "index": i,
            },
            name=f"yishu-worker-{i}",
        )
        proc.start()
        children.append(proc)
    logger.info(
        "已启动 %d 个并发消费者（父 pid=%s，队列=%s）", concurrency, os.getpid(), queues
    )

    stopping = {"now": False}

    def _stop_all(*_args: object) -> None:
        stopping["now"] = True
        for p in children:
            if p.is_alive():
                p.terminate()

    signal.signal(signal.SIGTERM, _stop_all)
    signal.signal(signal.SIGINT, _stop_all)

    exit_code = 0
    try:
        while not stopping["now"]:
            for p in children:
                if not p.is_alive() and p.exitcode not in (0, None) and not stopping["now"]:
                    logger.error(
                        "子 worker pid=%s 异常退出（code=%s）⇒ 收停全部实例", p.pid, p.exitcode
                    )
                    exit_code = p.exitcode or 1
                    _stop_all()
                    break
            time.sleep(1)
    finally:
        for p in children:
            p.join(timeout=15)
            if p.is_alive():
                p.kill()
        logger.info("并发 worker 已全部退出")
    if exit_code:
        raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
