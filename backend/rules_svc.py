"""灰度规则只读与影子绑定（乙路径草案）。"""
from __future__ import annotations

import time

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from audit_svc import write_audit, write_history
from auth import current_user, require_writer
from db import connect
from locks import acquire, release
from policies import (
    WRITE_OFFICIAL,
    WRITE_SHADOW,
    assert_flag_publishable,
    assert_native_write_path,
    assert_not_killed_or_allow_kill,
    describe_path,
    ensure_on_duty_path,
    member_snapshot_state,
    switch_on_duty_path,
)
from validators import require_int, require_percent, require_rule_kind

router = APIRouter(prefix="/api/rules", tags=["rules"])


class ShadowBindIn(BaseModel):
    flag_id: int
    env_id: int
    kind: str
    percent: int = 0
    cohort_id: int | None = None
    member_hit: bool = False
    subject_key: str | None = None
    write_path: str | None = None


@router.get("")
def list_rules(authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        official = [
            dict(r)
            for r in conn.execute(
                """
                SELECT r.*, f.key AS flag_key, e.code AS env_code
                FROM flag_rules r
                JOIN flags f ON f.id=r.flag_id
                JOIN environments e ON e.id=r.env_id
                WHERE r.official=1
                ORDER BY r.id
                """
            ).fetchall()
        ]
        shadows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM rule_shadows ORDER BY id DESC"
            ).fetchall()
        ]
    return {"official": official, "shadows": shadows}


@router.post("/shadow-bind")
def shadow_bind(body: ShadowBindIn, authorization: str | None = Header(default=None)):
    """乙路径：成员变更先落影子命中草案，正式命中零改待升正。"""
    user = current_user(authorization)
    require_writer(user)
    fid = require_int(body.flag_id, "开关", 1)
    eid = require_int(body.env_id, "环境", 1)
    kind = require_rule_kind(body.kind)
    pct = require_percent(body.percent)
    # 本端点当班乙路径；显式声明甲路径即两边混用，偏航拒写。
    assert_native_write_path(WRITE_SHADOW, body.write_path)
    key = f"flag-rule:{fid}:{eid}"
    with connect() as conn:
        acquire(conn, key, user["username"], reason="cohort_bind_shadow")
        try:
            fl = conn.execute("SELECT * FROM flags WHERE id=?", (fid,)).fetchone()
            if not fl:
                raise HTTPException(404, detail="开关不存在")
            assert_flag_publishable(fl["status"])
            assert_not_killed_or_allow_kill(fl["status"])
            if not conn.execute("SELECT 1 FROM environments WHERE id=?", (eid,)).fetchone():
                raise HTTPException(404, detail="环境不存在")
            if body.cohort_id and not conn.execute(
                "SELECT 1 FROM cohorts WHERE id=?", (body.cohort_id,)
            ).fetchone():
                raise HTTPException(404, detail="人群不存在")
            subject = (body.subject_key or "").strip()
            if body.member_hit:
                if not body.cohort_id:
                    raise HTTPException(400, detail="成员命中草案须指明人群")
                if len(subject) < 2:
                    raise HTTPException(400, detail="成员命中草案须指明主体键")
                if not conn.execute(
                    "SELECT 1 FROM cohort_members WHERE cohort_id=? AND subject_key=?",
                    (body.cohort_id, subject),
                ).fetchone():
                    raise HTTPException(409, detail="成员未入册，影子命中草案拒写")
            if body.member_hit and conn.execute(
                "SELECT 1 FROM rule_shadows WHERE flag_id=? AND env_id=? AND cohort_id=? AND member_hit=1 AND status='open'",
                (fid, eid, body.cohort_id),
            ).fetchone():
                raise HTTPException(409, detail="同人群已有待升正成员命中草案，零改拒写")
            # 全部校验通过后才落当班封死痕：被拒请求不得留下封死记录。
            ensure_on_duty_path(conn, "flag_rule", f"{fid}:{eid}", WRITE_SHADOW, user["username"])
            now = time.time()
            cur = conn.execute(
                "INSERT INTO rule_shadows(flag_id, env_id, kind, percent, cohort_id, member_hit, "
                "subject_key, write_path, status, created_at, created_by) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    fid,
                    eid,
                    kind,
                    pct,
                    body.cohort_id,
                    int(body.member_hit),
                    subject or None,
                    WRITE_SHADOW,
                    "open",
                    now,
                    user["username"],
                ),
            )
            sid = cur.lastrowid
            write_audit(conn, user["username"], "rule_shadow", "rule_shadow", sid, describe_path("cohort_bind", True))
            write_history(conn, user["username"], "rule_shadow", f"影子绑定 flag={fid} env={eid}", flag_id=fid, env_id=eid)
            conn.commit()
            return {"mode": "shadow", "id": sid, "path": describe_path("cohort_bind", True)}
        finally:
            release(conn, key, user["username"])
            conn.commit()


@router.post("/shadow/{shadow_id}/promote")
def promote_rule_shadow(shadow_id: int, authorization: str | None = Header(default=None)):
    user = current_user(authorization)
    require_writer(user)
    with connect() as conn:
        sh = conn.execute("SELECT * FROM rule_shadows WHERE id=?", (shadow_id,)).fetchone()
        if not sh or sh["status"] != "open":
            raise HTTPException(400, detail="影子绑定不可升正")
        fid, eid = sh["flag_id"], sh["env_id"]
        key = f"flag-rule:{fid}:{eid}"
        acquire(conn, key, user["username"], reason="rule_promote")
        try:
            now = time.time()
            old = conn.execute(
                "SELECT * FROM flag_rules WHERE flag_id=? AND env_id=? AND official=1", (fid, eid)
            ).fetchone()
            ver = (old["version"] + 1) if old else 1
            if old:
                conn.execute("DELETE FROM flag_rules WHERE id=?", (old["id"],))
            cur = conn.execute(
                "INSERT INTO flag_rules(flag_id, env_id, kind, percent, cohort_id, version, official, updated_at) "
                "VALUES(?,?,?,?,?,?,1,?)",
                (fid, eid, sh["kind"], sh["percent"], sh["cohort_id"], ver, now),
            )
            rid = cur.lastrowid
            conn.execute("UPDATE rule_shadows SET status='promoted' WHERE id=?", (shadow_id,))
            switch_on_duty_path(conn, "flag_rule", f"{fid}:{eid}", WRITE_OFFICIAL, user["username"])
            if conn.execute("SELECT status FROM flags WHERE id=?", (fid,)).fetchone()["status"] == "draft":
                conn.execute("UPDATE flags SET status='active' WHERE id=?", (fid,))
            write_history(conn, user["username"], "rule_promote", f"影子规则升正 v{ver}", flag_id=fid, env_id=eid)
            write_audit(conn, user["username"], "rule_promote", "flag_rule", rid, f"from_shadow={shadow_id}")
            conn.commit()
            state = member_snapshot_state(conn, fid, eid, sh["cohort_id"])
            return {"id": rid, "version": ver, "mode": "official", "ledger": state}
        finally:
            release(conn, key, user["username"])
            conn.commit()
