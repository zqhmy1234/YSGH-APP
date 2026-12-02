"""T35：旧 ``memories`` 表 → canonical ``memory_entries`` 的确定性幂等回填。

设计口径（主理人 2026-11-25 拍板）：407 条旧数据 / 1 条 canonical，不能选
"并存只读"——切换后 agent 会觉得记忆几乎全丢。故：**回填 + 明确切换点**。

不变量：
  * ``entry_id = m_<sha256('legacy:{user_id}:{id}')[:12]>`` ——确定性，重跑幂等。
  * 双时间分开：``valid_from = created_at.date()``（事实时间），
    ``recorded_at = updated_at or created_at``（记录时间）。
  * evidence 只用真实可追来源 ``legacy_import`` 指向 ``memories:<id>``，
    **绝不编造 message_id**（拍板 §32.1 证据铁律）。
  * 同 entry_id 已存在则跳过；不删旧表、不改旧表结构、不写旧表。
  * tags/mood/location/people/topics/category_id/content_format/importance/
    content_hash/dedup_bucket 没有 canonical 列——不塞进 evidence 造假，
    在报告的"未迁移字段清单"里如实列出。

用法（在 backend/ 下）：
  # 只出计划，不写库（默认）
  .venv312/bin/python scripts/backfill_memories.py --dry-run
  # 指定库 / 用户 / 上限
  DATABASE_URL=... .venv312/bin/python scripts/backfill_memories.py --dry-run --user <uuid> --limit 50
  # 正式回填（需主理人确认后再跑）
  .venv312/bin/python scripts/backfill_memories.py --apply

正式回填的切换点 = 脚本 --apply 执行并提交时刻；之后新写入全走 canonical，
旧 ``memories`` 表只读保留，不再写。
"""
from __future__ import annotations

import argparse
import hashlib
import logging
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import settings  # noqa: E402
from app.db.models.memory import MemoryEntry  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy import text as sa_text
from sqlalchemy.orm import Session  # noqa: E402

logger = logging.getLogger("ghapp.backfill.memories")

# 旧表有、canonical 无列的字段：如实登记，不伪造进 evidence。
UNMIGRATED_FIELDS: tuple[str, ...] = (
    "importance", "category_id", "tags", "mood", "location", "people",
    "content_format", "topics", "content_hash", "dedup_bucket",
)


@dataclass(frozen=True)
class LegacyMemory:
    """回填所需的最小旧行投影（不依赖旧表 ORM 模型）。"""

    id: int
    user_id: str
    content: str
    created_at: datetime
    summary: str | None = None
    updated_at: datetime | None = None


@dataclass
class BackfillPlan:
    """dry-run 计划：条数 / 用户分布 / 冲突，全部可在不写库时审计。"""

    total: int = 0
    to_insert: list[dict] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)     # canonical 已有同 entry_id
    conflicts: list[str] = field(default_factory=list)   # 旧表内映射到同 entry_id
    invalid: list[str] = field(default_factory=list)     # user_id 非法等
    per_user: dict[str, int] = field(default_factory=dict)

    def as_report(self) -> str:
        lines = [
            "=== T35 memories → memory_entries 回填计划 ===",
            f"旧行总数        : {self.total}",
            f"待插入          : {len(self.to_insert)}",
            f"已存在跳过      : {len(self.skipped)}",
            f"映射冲突        : {len(self.conflicts)}",
            f"非法行          : {len(self.invalid)}",
            f"涉及用户数      : {len(self.per_user)}",
            "按用户分布 (top 10):",
        ]
        for uid, count in sorted(self.per_user.items(), key=lambda kv: -kv[1])[:10]:
            lines.append(f"  {uid}  {count}")
        if self.conflicts:
            lines.append("冲突 entry_id: " + ", ".join(self.conflicts[:10]))
        if self.invalid:
            lines.append("非法行: " + ", ".join(self.invalid[:10]))
        lines.append("未迁移字段（canonical 无对应列，未伪造进 evidence）: "
                     + ", ".join(UNMIGRATED_FIELDS))
        lines.append("切换点: --apply 提交时刻；之后新写入全走 canonical，旧表只读保留")
        return "\n".join(lines)


def entry_id_for_legacy(user_id: str, legacy_id: int) -> str:
    """确定性 entry_id：m_<12hex>；同 (user_id, 旧 id) 永远同一把键。"""
    raw = f"legacy:{user_id}:{legacy_id}".encode()
    return "m_" + hashlib.sha256(raw).hexdigest()[:12]


def _as_date(value: datetime | date) -> date:
    return value.date() if isinstance(value, datetime) else value


def map_legacy_row(row: LegacyMemory) -> dict:
    """旧行 → canonical MemoryEntry 字段（纯函数，可单测）。"""
    if not str(row.user_id).strip():
        raise ValueError("legacy user_id is empty")
    return {
        "entry_id": entry_id_for_legacy(str(row.user_id), row.id),
        "user_id": str(row.user_id),
        "layer": "narrative",
        "kind": "episode",
        "text": row.content,
        "summary": (row.summary or "")[:120],
        # 双时间：事实生效时间 vs 记录时间，语义不同，绝不互相顶替。
        "valid_from": _as_date(row.created_at),
        "recorded_at": row.updated_at or row.created_at,
        # 诚实的真实锚点：指向旧表主键，可回查；不编造 message_id。
        "evidence": [{
            "type": "legacy_import",
            "id": f"memories:{row.id}",
            "label": "历史记忆导入",
        }],
        "sensitivity": "normal",
        "confidence": 0.6,
        "created_by": "legacy_backfill",
        "valid_to": None,
    }


def build_plan(rows: list[LegacyMemory], existing_ids: set[str]) -> BackfillPlan:
    """构造计划：新映射 / 已存在跳过 / 同批冲突 / 用户分布。"""
    plan = BackfillPlan(total=len(rows))
    seen: set[str] = set()
    counts: Counter[str] = Counter()
    for row in rows:
        try:
            mapped = map_legacy_row(row)
        except (ValueError, TypeError) as exc:
            plan.invalid.append(f"memories:{getattr(row, 'id', '?')}:{type(exc).__name__}")
            continue
        eid = mapped["entry_id"]
        if eid in existing_ids:
            plan.skipped.append(eid)
            continue
        if eid in seen:
            plan.conflicts.append(eid)
            continue
        seen.add(eid)
        plan.to_insert.append(mapped)
        counts[mapped["user_id"]] += 1
    plan.per_user = dict(counts)
    return plan


def fetch_legacy_rows(db: Session, *, user_id: str | None = None, limit: int | None = None) -> list[LegacyMemory]:
    """只读旧表；SQL 用绑定参数，不拼字符串。"""
    sql = "SELECT id, user_id, content, created_at, summary, updated_at FROM memories"
    params: dict[str, object] = {}
    if user_id:
        sql += " WHERE user_id = :uid"
        params["uid"] = user_id
    sql += " ORDER BY id"
    if limit is not None:
        sql += " LIMIT :lim"
        params["lim"] = limit
    rows = db.execute(sa_text(sql), params).mappings().all()
    return [LegacyMemory(
        id=int(r["id"]), user_id=str(r["user_id"]), content=str(r["content"] or ""),
        created_at=r["created_at"], summary=r["summary"], updated_at=r["updated_at"],
    ) for r in rows]


def load_existing_ids(db: Session, candidate_ids: list[str]) -> set[str]:
    if not candidate_ids:
        return set()
    # 分批，避免 PG 参数上限
    found: set[str] = set()
    for start in range(0, len(candidate_ids), 500):
        chunk = candidate_ids[start:start + 500]
        found.update(db.execute(
            select(MemoryEntry.entry_id).where(MemoryEntry.entry_id.in_(chunk))
        ).scalars())
    return found


def apply_plan(db: Session, plan: BackfillPlan) -> int:
    """在**调用方的事务**内插入；不 commit（便于测试回滚，CLI 才 commit）。"""
    for row in plan.to_insert:
        db.add(MemoryEntry(**row))
    db.flush()
    return len(plan.to_insert)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="T35 旧 memories → canonical memory_entries 回填")
    parser.add_argument("--apply", action="store_true", help="真正写库（默认仅 dry-run）")
    parser.add_argument("--dry-run", action="store_true", help="只出计划（默认行为）")
    parser.add_argument("--database-url", default=None, help="覆盖 settings.database_url")
    parser.add_argument("--user", default=None, help="只处理指定 user_id")
    parser.add_argument("--limit", type=int, default=None, help="最多处理 N 行")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    url = args.database_url or settings.database_url
    engine = create_engine(url)
    try:
        with Session(engine) as db:
            rows = fetch_legacy_rows(db, user_id=args.user, limit=args.limit)
            candidates = [entry_id_for_legacy(r.user_id, r.id) for r in rows]
            plan = build_plan(rows, load_existing_ids(db, candidates))
            print(plan.as_report())
            if args.apply and not args.dry_run:
                written = apply_plan(db, plan)
                db.commit()
                print(f"APPLIED: {written} rows committed to memory_entries")
            else:
                print("DRY-RUN: no writes performed")
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
