"""变更历史：成员账实与争用痕同源呈现（正式命中与影子草案分列）。"""
from __future__ import annotations

from fastapi import APIRouter, Header

from auth import current_user
from db import connect

router = APIRouter(prefix="/api/history", tags=["history"])


@router.get("")
def list_history(authorization: str | None = Header(default=None), limit: int = 100):
    current_user(authorization)
    with connect() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT h.*, f.key AS flag_key, e.code AS env_code
                FROM change_history h
                LEFT JOIN flags f ON f.id=h.flag_id
                LEFT JOIN environments e ON e.id=h.env_id
                ORDER BY h.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        ]
        contentions = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM contention_marks ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        ]
        seals = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM write_path_seals ORDER BY sealed_at DESC"
            ).fetchall()
        ]
    # 争用与取舍分开写：争用=败方记痕，取舍=当班写路径封死。
    return {"items": rows, "contention": contentions, "write_path_seals": seals}
