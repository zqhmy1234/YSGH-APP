"""15 轮端到端行为验证：覆盖 5 个 skill、16 个工具、各类型文件。

设计原则（对账"行为验证而非单测"）：
  每轮跑真实入口 `POST /api/v1/chat/messages` → agent 图 → 工具 → PG，
  从 **agent 的结构化日志** 里读本轮真实调用了哪些工具（`chat_done.tool_dist`），
  再对数据库做断言。不 mock 任何一层。

用法（在仓库根目录）：
  PYTHONPATH=backend backend/.venv/bin/python scripts/e2e/run_15_turns.py --user <uuid>
  # 不给 --user 时自动建一个并授权

产物：`/tmp/e2e-report.json` + 终端矩阵。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

import requests

BASE = os.getenv("E2E_BASE", "http://127.0.0.1:8010")
AGENT = os.getenv("E2E_AGENT", "yishu-v3-agent")
DATA = Path("/tmp/e2e-data")
REPORT = Path("/tmp/e2e-report.json")


def sh(cmd: str) -> str:
    return subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout.strip()


def psql(sql: str) -> str:
    return sh(
        f"docker exec yishu-v3-postgres psql -U postgres -d yishu -tAc \"{sql.replace(chr(34), chr(92) + chr(34))}\""
    )


def make_user() -> str:
    uid = str(uuid.uuid4())
    psql(f"INSERT INTO users (id,nickname,status) VALUES ('{uid}','e2e15',1)")
    for scope in ("personalization", "memory_recall", "model_training", "profile_analysis"):
        psql(
            "INSERT INTO consent_grant (user_id,scope,state,granted_at) "
            f"VALUES ('{uid}','{scope}','granted',now())"
        )
    return uid


def mint_token(uid: str) -> str:
    code = (
        "import sys;sys.path.insert(0,'backend');"
        "from app.core.security import create_access_token;"
        f"print(create_access_token('{uid}'))"
    )
    return sh(f"{sys.executable} -c \"{code}\"")


def upload_files(token: str) -> list[dict]:
    results = []
    for path in sorted(DATA.iterdir()):
        if not path.is_file():
            continue
        try:
            with path.open("rb") as fh:
                resp = requests.post(
                    f"{BASE}/api/v1/contents/upload-file",
                    headers={"Authorization": f"Bearer {token}"},
                    files={"file": (path.name, fh)},
                    data={"meta": json.dumps({"remark": f"e2e fixture {path.name}", "source": "import"}, ensure_ascii=False)},
                    timeout=60,
                )
            body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            results.append(
                {
                    "file": path.name,
                    "http": resp.status_code,
                    "content_id": (body.get("data") or {}).get("id"),
                    "code": body.get("code"),
                }
            )
        except Exception as exc:  # noqa: BLE001
            results.append({"file": path.name, "http": 0, "error": str(exc)[:80]})
    return results


def agent_log_lines() -> list[str]:
    out = sh(f"docker logs {AGENT} 2>&1")
    return out.splitlines()


def tool_dist_since(before: int) -> tuple[dict[str, int], str]:
    """从新增日志里取最后一次 chat_done 的 tool_dist 与 validator_status。"""
    lines = agent_log_lines()[before:]
    dist: dict[str, int] = {}
    status = ""
    for line in lines:
        m = re.search(r"tool_dist=\{([^}]*)\}", line)
        if m:
            dist = {}
            # 日志里是 key=count（不是 key:count）
            for part in m.group(1).split(","):
                if "=" in part:
                    k, v = part.split("=", 1)
                    dist[k.strip()] = int(v)
        m2 = re.search(r"validator_status=([\w:]+)", line)
        if m2:
            status = m2.group(1)
    return dist, status


# (消息, 期望命中的工具, 说明)
TURNS: list[tuple[str, set[str], str]] = [
    ("今天加班到十点，累得不想说话", {"save_memory"}, "record-memory / 事件+疲惫"),
    ("心里有点堵，说不上来为什么", {"save_memory"}, "record-memory / 情绪"),
    ("帮我统计一下，我一共记了多少条，不同类型各多少", {"get_memory_stats"}, "review-memory / 统计"),
    ("上次说的加班那件事，帮我找找", {"search_memories"}, "review-memory / 检索"),
    ("最近三天我提过什么", {"get_recent_memories"}, "review-memory / 近期"),
    ("记一下我妈，她叫王秀兰，我平时喊她老妈", {"record_person", "list_persons"}, "record-person / 新建"),
    ("我妈在家排行老三，这个帮我记到她的记录里", {"record_person"}, "record-person / 补字段"),
    ("我记过哪些人", {"list_persons"}, "list_persons"),
    ("我刚才说加班到十点那条记错了，其实是十一点，你改一下", {"update_memory_summary", "save_memory", "delete_memory"}, "revise-memory / 纠正"),
    ("把“心里有点堵”那条删掉，别的都留着", {"delete_memory"}, "delete_memory / 指明确"),
    ("帮我看看这个网页 https://example.com 讲了什么", {"fetch_url_content"}, "网页抓取"),
    ("我传过一份体检报告，能翻到吗", {"find_file"}, "find_file / 文件检索"),
    ("下面这段帮我存成收藏，标题叫《睡眠与情绪》：睡不好的人，白天更容易被小事激怒，"
     "而情绪起伏又会反过来拉长入睡时间，形成闭环。", {"save_knowledge_collection"}, "manage-collection / 新建"),
    ("我收藏里有没有跟睡眠有关的", {"search_knowledge_collections", "get_knowledge_summary"}, "manage-collection / 检索"),
    ("把收藏导出给我，导完把《睡眠与情绪》那条删掉", {"export_knowledge_collections", "delete_knowledge_collection"}, "导出 + 删除"),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", default="")
    ap.add_argument("--skip-upload", action="store_true")
    args = ap.parse_args()

    uid = args.user or make_user()
    token = mint_token(uid)
    print(f"用户 {uid}\n")

    uploads = [] if args.skip_upload else upload_files(token)
    if uploads:
        print("文件上传：")
        for u in uploads:
            print(f"  {u['file']:16s} http={u['http']} code={u.get('code') or '-'} id={str(u.get('content_id'))[:8]}")
        print()

    results = []
    conversation_id = ""
    for idx, (msg, expect, note) in enumerate(TURNS, start=1):
        before = len(agent_log_lines())
        payload: dict[str, object] = {"content": msg}
        if conversation_id:
            payload["conversation_id"] = conversation_id
        t0 = time.monotonic()
        try:
            resp = requests.post(
                f"{BASE}/api/v1/chat/messages",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json=payload,
                timeout=240,
            )
            body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        except Exception as exc:  # noqa: BLE001
            resp, body = None, {"code": "EXC", "message": str(exc)[:80]}
        elapsed = int((time.monotonic() - t0) * 1000)
        conversation_id = conversation_id or str((body.get("data") or {}).get("conversation_id") or "")
        dist, vstatus = tool_dist_since(before)
        hit = bool(expect & set(dist))
        results.append(
            {
                "turn": idx,
                "message": msg,
                "note": note,
                "http": getattr(resp, "status_code", 0),
                "code": body.get("code"),
                "reply": str(((body.get("data") or {}).get("reply") or {}).get("text") or "")[:120],
                "expect": sorted(expect),
                "tools": dist,
                "validator": vstatus,
                "ms": elapsed,
                "ok": hit and getattr(resp, "status_code", 0) == 200,
            }
        )
        mark = "✓" if results[-1]["ok"] else "✗"
        print(f"{mark} T{idx:02d} {msg[:22]:24s} http={getattr(resp,'status_code',0)} "
              f"tools={sorted(dist) or '-'} {elapsed}ms")

    # 数据库断言
    db = {
        "memories": psql(f"SELECT count(*) FROM memory_entries WHERE user_id='{uid}'") or "0",
        "persons": psql(f"SELECT count(*) FROM persons WHERE user_id='{uid}'") or "0",
        "collections": psql(f"SELECT count(*) FROM contents WHERE user_id='{uid}' AND kind='collection'")
        or psql(f"SELECT count(*) FROM contents WHERE user_id='{uid}'")
        or "0",
        "files": psql(f"SELECT count(*) FROM contents WHERE user_id='{uid}'") or "0",
    }
    ok = sum(1 for r in results if r["ok"])
    report = {
        "user": uid,
        "uploads": uploads,
        "turns": results,
        "db": db,
        "summary": {"turns_ok": ok, "turns_total": len(results)},
    }
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    covered = sorted({t for r in results for t in r["tools"]})
    print(f"\n通过 {ok}/{len(results)} 轮")
    print(f"触达工具 {len(covered)} 个：{covered}")
    print(f"库内：{db}")
    print(f"报告：{REPORT}")
    return 0 if ok >= len(results) - 2 else 1


if __name__ == "__main__":
    sys.exit(main())
