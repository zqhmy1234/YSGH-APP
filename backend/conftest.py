"""pytest 根配置（P3 顺手清理：消除 23 个测试文件的 sys.path 样板）

conftest.py 所在目录（backend/）会被 pytest 自动加入 sys.path，
因此 tests/ 下的测试可直接 `import app.*`，无需手写
`sys.path.insert(0, str(Path(__file__).resolve().parent.parent))`。
存量测试的样板保留（无害），新测试不再需要。

⚠️ 仓库根（`../`）**追加**在 sys.path 末尾（2026-11-29）：`research/` 下的
benchmark（如 `research/guard_benchmark/`，来自 PR `#6` 同批的 eval 分支）在仓库根，
不在 backend 内。必须用 `append` 而不是 `insert`：仓库根也有一个 `scripts/` 目录，
插到前面会让 `import scripts.backfill_profile_sensitive` 解析到错误的包。
"""
import sys
from pathlib import Path

import pytest

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.append(_REPO_ROOT)


@pytest.fixture(autouse=True)
def _force_test_env(monkeypatch):
    """测试隔离：强制 mock 外部 AI + storage_backend=fake + 重置 fake 单例（2026-08-26）

    背景：本地 .env 可配 MOCK_EXTERNAL_AI=false / STORAGE_BACKEND=fs（开发真实通道），
    手动跑 pytest 若不覆盖会真实调用百炼/腾讯云（烧 key 额度 + 慢）；
    test_agent.py 虽在 run_pytest 里覆盖了 env，但手动 pytest 仍会走真实通道——
    此处 autouse 固化（2026-08-26 系统性审查修复），与 test_agent 双保险。
    真实验证请走独立流程（scripts/api_smoke_cases.py 显式设 MOCK_EXTERNAL_AI=false）。
    """
    from app.core.config import settings
    from app.services.external.storage import reset_storage_backend

    monkeypatch.setattr(settings, "mock_external_ai", True)
    monkeypatch.setattr(settings, "storage_backend", "fake")
    reset_storage_backend()
