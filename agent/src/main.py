"""忆光 Agent 服务入口。

本地：``uvicorn main:app --port 8400``；staging：端口 8300。

运行时是团队自己的 LangGraph Agent（``chat_service``）：
HTTP 面、SSE、限流、身份注入由它承载；工具循环、checkpointer、流式与输出校验在 ``agents/agent.py``。
模型出口经 Lingqu，记忆读写经 backend 契约；两者都不在本模块内直连存储。
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI

ROOT = Path(__file__).resolve().parent


def _load_dotenv() -> None:
    """Load ``agent/.env`` without overriding process env (containers win)."""
    env_path = ROOT.parent / ".env"
    if not env_path.is_file():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(env_path, override=False)
    except Exception:  # noqa: BLE001 - env loading is best effort
        return


def app_from_env() -> FastAPI:
    _load_dotenv()
    from chat_service import app as chat_app

    return chat_app


# ``uvicorn main:app`` requires a module-level object, not only a factory.
app = app_from_env()


if __name__ == "__main__":  # pragma: no cover - operator convenience
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("AGENT_PORT", "8400")))
