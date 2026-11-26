"""人群圈选：成员写入与成员表账实同事务，同人群互斥，当班写路径封死。"""
from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from audit_svc import write_audit, write_history
from auth import current_user, require_writer
from db import connect
from locks import acquire, release
from policies import WRITE_OFFICIAL, assert_native_write_path, ensure_on_duty_path, member_ledger
from validators import require_str

router = APIRouter(prefix="/api/cohorts", tags=["cohorts"])


class CohortIn(BaseModel):
    code: str
    title: str
    note: str = ""


class MemberIn(BaseModel):
    subject_key: str
    write_path: str | None = None


@router.get("")
def list_cohorts(authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM cohorts ORDER BY id").fetchall()]
    return {"items": rows}


@router.get("/{cohort_id}/members")
def list_members(cohort_id: int, authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM cohort_members WHERE cohort_id=? ORDER BY id", (cohort_id,)
            ).fetchall()
        ]
        ledger = member_ledger(conn, cohort_id)
    return {"items": rows, "ledger": ledger}


@router.post("")
def create_cohort(body: CohortIn, authorization: str | None = Header(default=None)):
    user = current_user(authorization)
    require_writer(user)
    code = require_str(body.code, "人群码", 2)
    title = require_str(body.title, "标题", 2)
    with connect() as conn:
        if conn.execute("SELECT 1 FROM cohorts WHERE code=?", (code,)).fetchone():
            raise HTTPException(400, detail="人群码已存在")
        cur = conn.execute(
            "INSERT INTO cohorts(code, title, member_count, note) VALUES(?,?,0,?)",
            (code, title, body.note or ""),
        )
        cid = cur.lastrowid
        write_audit(conn, user["username"], "create_cohort", "cohort", cid, code)
        conn.commit()
    return {"id": cid, "code": code}


@router.post("/{cohort_id}/members")
def add_member(cohort_id: int, body: MemberIn, authorization: str | None = Header(default=None)):
    """甲路径：同人群成员写入互斥；成员行与 member_count 同事务落库，求值侧联查即见。"""
    user = current_user(authorization)
    require_writer(user)
    sk = require_str(body.subject_key, "主体键", 2)
    scope_id = f"{cohort_id}"
    key = f"cohort-members:{cohort_id}"
    # 本端点固定甲路径；声明乙影子即两边混用，在任何落库前偏航拒写。
    assert_native_write_path(WRITE_OFFICIAL, body.write_path)
    with connect() as conn:
        acquire(conn, key, user["username"], reason="duel_member_snapshot_stale")
        try:
            if not conn.execute("SELECT 1 FROM cohorts WHERE id=?", (cohort_id,)).fetchone():
                raise HTTPException(404, detail="人群不存在")
            ensure_on_duty_path(conn, "cohort_member", cohort_id, WRITE_OFFICIAL, user["username"])
            if conn.execute(
                "SELECT 1 FROM cohort_members WHERE cohort_id=? AND subject_key=?", (cohort_id, sk)
            ).fetchone():
                raise HTTPException(400, detail="主体已在人群中")
            cur = conn.execute(
                "INSERT INTO cohort_members(cohort_id, subject_key) VALUES(?,?)", (cohort_id, sk)
            )
            # 同事务跨表账实：成员行落库与计数同行提交，不得只改其一。
            conn.execute(
                "UPDATE cohorts SET member_count = member_count + 1 WHERE id=?", (cohort_id,)
            )
            state = member_ledger(conn, cohort_id)
            if not state["ledger_consistent"]:
                raise HTTPException(409, detail="成员表与人数账实不符，拒写回滚")
            write_history(conn, user["username"], "cohort_add", f"人群{cohort_id} 加入 {sk}（求值联查成员表）")
            write_audit(conn, user["username"], "cohort_add", "cohort_member", cur.lastrowid, sk)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            release(conn, key, user["username"])
            conn.commit()
    return {
        "cohort_id": cohort_id,
        "subject_key": sk,
        "path": WRITE_OFFICIAL,
        "scope": scope_id,
        "ledger": state,
    }
