"""L0 adapter for EchoPort — split from infra/echo.py to keep files < 600 lines.

The service functions (eight-gate selection, profile-sensitive screening) live
in infra/echo.py; this module only binds the request session to the L2 port.
"""
from __future__ import annotations

from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import EchoHistory, EchoPreference
from app.db.session import get_db
from app.infra.echo import (
    _fingerprint,
    _load_preference,
    dismiss_echo,
    get_today_echo,
    peek_today_echo,
)
from app.ports.echo import EchoPort


# --- L2 adapter ----------------------------------------------------------- #
class DbEchoAdapter:
    """Persistence-backed EchoPort. Session-bound per request via DI.

    ``set_preference`` takes an already-validated patch: HTTP input validation
    (null rejection, HH:MM range, field whitelist) stays in L3, because it
    produces HTTP-specific 422 errors rather than domain failures.
    """
    def __init__(self, db: Session) -> None:
        self._db = db

    def today(self, user_id: str, *, role: str = "owner") -> dict | None:
        # 闸4 role_visibility 是 B8 预留占位，本期实现忽略（不假装做权限判定）
        del role
        return get_today_echo(self._db, user_id)

    def peek(self, user_id: str, *, role: str = "owner") -> dict | None:
        del role
        return peek_today_echo(self._db, user_id)

    def dismiss(self, user_id: str, content_id: str) -> bool:
        """幂等：同内容重复划掉不加记录（审判 P1：幂等属于 port 承诺，不在 L3）。

        幂等键 = (user_id, fingerprint)；DB 部分唯一索引兜并发。
        返回 True=本次写入，False=已划过（调用方无需区分）。
        """

        fp = _fingerprint(content_id)
        already = self._db.scalar(
            select(func.count())
            .select_from(EchoHistory)
            .where(
                EchoHistory.user_id == user_id,
                EchoHistory.action == "dismiss",
                EchoHistory.fingerprint == fp,
            )
        )
        if already:
            return False
        try:
            dismiss_echo(self._db, user_id, content_id)
        except IntegrityError:  # 并发双请求：唯一索引兜底，后到者视为已划掉
            self._db.rollback()
            return False
        return True

    def get_preference(self, user_id: str) -> dict:
        return _load_preference(self._db, user_id)

    def set_preference(self, user_id: str, patch: dict) -> dict:
        """字段白名单 + 时间合法性是域校验（不是 HTTP 校验）——独立入口也必须挡。

        审判 P1：原实现只在 L3 校验，绕过 HTTP 直接调 port 会写 99:99 脏数据，
        导致闸2 静默失效。校验下沉，L3 只把 ValueError 转成 422。
        """
        allowed = {"enabled", "quiet_start", "quiet_end", "max_per_day"}
        unknown = set(patch) - allowed
        if unknown:
            raise ValueError(f"未知字段：{', '.join(sorted(unknown))}")
        for key in ("quiet_start", "quiet_end"):
            val = patch.get(key)
            if val is not None:
                try:
                    h, m = (int(x) for x in str(val).split(":"))
                    if not (0 <= h <= 23 and 0 <= m <= 59):
                        raise ValueError
                except (ValueError, AttributeError) as exc:
                    raise ValueError(f"{key} 非法：{val!r}，须为 00:00–23:59 的 HH:MM") from exc
        row = self._db.get(EchoPreference, user_id)
        if row is None:
            row = EchoPreference(user_id=user_id)
            self._db.add(row)
        for key, value in patch.items():
            setattr(row, key, value)
        self._db.commit()
        self._db.refresh(row)
        return _load_preference(self._db, user_id)


def get_echo_port(db: Session = Depends(get_db)) -> EchoPort:
    """FastAPI dependency provider — binds the request session to the port."""

    return DbEchoAdapter(db)
