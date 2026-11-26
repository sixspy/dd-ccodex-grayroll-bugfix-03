"""行锁与争用痕（嵌进发布/熔断/成员主写路径）。

互斥用零等待的文件锁仲裁：同机多线程/多进程都生效，拿到独占锁才准写，
否则败方立即 409 拒写、零正式改，只把争用痕登记到 contention_marks。
DB 的 row_locks 只作当班占有取证，不承担仲裁。
"""
from __future__ import annotations

import fcntl
import hashlib
import os
import time
from pathlib import Path
from threading import Lock

from fastapi import APIRouter, Header, HTTPException

from auth import current_user
from db import connect

router = APIRouter(prefix="/api/locks", tags=["locks"])
TTL = 20.0
LOCK_DIR = Path(os.environ.get("GRAYROLL_LOCK_DIR", "/tmp/grayroll-locks"))
_GUARD = Lock()
_HELD: dict[str, int] = {}


def _open_locked(key: str) -> int:
    """按 key 取零等待独占文件锁；已被他处持有时抛 HTTPException(409)。"""
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    dig = hashlib.sha256(key.encode()).hexdigest()[:24]
    fd = os.open(LOCK_DIR / f"{dig}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise HTTPException(409, detail="发布锁争用，请稍后重试")
    return fd


def _mark_contention(conn, key: str, holder: str, reason: str, veto: str) -> None:
    winner = "held"
    try:
        row = conn.execute("SELECT holder FROM row_locks WHERE lock_key=?", (key,)).fetchone()
        if row and row["holder"] != holder:
            winner = row["holder"]
    except Exception:
        conn.rollback()
    try:
        conn.execute(
            "INSERT INTO contention_marks(lock_key, loser, winner, reason, created_at) VALUES(?,?,?,?,?)",
            (key, holder, winner, f"{reason}|veto={veto}", time.time()),
        )
        conn.commit()
    except Exception:
        conn.rollback()


def acquire(conn, key: str, holder: str, reason: str = "") -> None:
    """同人群/同开关写入互斥：拿到零等待独占锁才准写，否则败方拒写只记痕。"""
    with _GUARD:
        if key in _HELD:
            _mark_contention(conn, key, holder, reason, "locale")
            raise HTTPException(409, detail="发布锁争用，请稍后重试")
        try:
            fd = _open_locked(key)
        except HTTPException:
            _mark_contention(conn, key, holder, reason, "flock")
            raise
        _HELD[key] = fd
    try:
        conn.execute(
            "INSERT INTO row_locks(lock_key, holder, expires_at) VALUES(?,?,?) "
            "ON CONFLICT(lock_key) DO UPDATE SET holder=excluded.holder, expires_at=excluded.expires_at",
            (key, holder, time.time() + TTL),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        with _GUARD:
            stuck = _HELD.pop(key, None)
            if stuck is not None:
                fcntl.flock(stuck, fcntl.LOCK_UN)
                os.close(stuck)
        raise


def release(conn, key: str, holder: str) -> None:
    with _GUARD:
        fd = _HELD.pop(key, None)
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
    conn.execute("DELETE FROM row_locks WHERE lock_key=? AND holder=?", (key, holder))


@router.get("/contention")
def list_contention(authorization: str | None = Header(default=None), limit: int = 40):
    current_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM contention_marks ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return {"items": [dict(r) for r in rows]}
