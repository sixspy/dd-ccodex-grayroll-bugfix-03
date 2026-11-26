"""发布 / 熔断写路径策略与求值规则。"""
from __future__ import annotations

import hashlib
import time

from fastapi import HTTPException

WRITE_OFFICIAL = "official"
WRITE_SHADOW = "shadow"

H3_PATHS = {
    "release": {
        WRITE_OFFICIAL: "同事务写入正式生效配置并升版本，旧正式规则被新版本覆盖",
        WRITE_SHADOW: "只写影子发布草案；升正时原子写入正式规则与 releases，升正前正式区零改",
    },
    "kill": {
        WRITE_OFFICIAL: "同事务立即将开关置为熔断并写正式关闭规则",
        WRITE_SHADOW: "影子紧急草案确认后原子熔断正式配置",
    },
    "cohort_bind": {
        WRITE_OFFICIAL: "同事务写正式人群规则",
        WRITE_SHADOW: "影子绑定草案升正后落正式规则",
    },
}


def describe_path(kind: str, use_shadow: bool) -> str:
    bucket = H3_PATHS.get(kind, {})
    return bucket.get(WRITE_SHADOW if use_shadow else WRITE_OFFICIAL, "")


VALID_WRITE_PATHS = (WRITE_OFFICIAL, WRITE_SHADOW)


def require_write_path(v: object | None, default: str = WRITE_OFFICIAL) -> str:
    """写路径只准甲乙其一；缺省按端点默认路径。"""
    if v is None or v == "":
        return default
    if v not in VALID_WRITE_PATHS:
        raise HTTPException(400, detail="写路径非法，只准 official/shadow")
    return str(v)


def assert_native_write_path(native: str, declared: object | None) -> str:
    """同一端点只准本端点固定路径；声明另一条即两边混用，偏航拒写。"""
    path = require_write_path(declared, native)
    if path != native:
        raise HTTPException(
            409, detail=f"写路径混用拒写：本端点当班 {native}，不接受 {path} 声明"
        )
    return path


def ensure_on_duty_path(conn, scope: str, scope_id: str | int, requested: str, on_duty: str) -> str:
    """当班写路径封死后，另一条路径一律偏航拒写；未封死则本次写入即当班封死。"""
    path = require_write_path(requested)
    sid = str(scope_id)
    row = conn.execute(
        "SELECT path FROM write_path_seals WHERE scope=? AND scope_id=?", (scope, sid)
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT OR IGNORE INTO write_path_seals(scope, scope_id, path, on_duty, sealed_at) "
            "VALUES(?,?,?,?,?)",
            (scope, sid, path, on_duty, time.time()),
        )
        return path
    if row["path"] != path:
        raise HTTPException(
            409,
            detail=f"当班封死拒写：{scope}#{sid} 已钉 {row['path']}，{path} 偏航",
        )
    return path


def switch_on_duty_path(conn, scope: str, scope_id: str | int, path: str, on_duty: str) -> None:
    """升正后把当班写路径切到正式区。"""
    conn.execute(
        "INSERT INTO write_path_seals(scope, scope_id, path, on_duty, sealed_at) VALUES(?,?,?,?,?) "
        "ON CONFLICT(scope, scope_id) DO UPDATE SET path=excluded.path, "
        "on_duty=excluded.on_duty, sealed_at=excluded.sealed_at",
        (scope, str(scope_id), require_write_path(path), on_duty, time.time()),
    )


def guard_official_member_write(conn, flag_id: int, env_id: int, cohort_id: int | None) -> None:
    """正式命中写路径的封口：当班若钉在乙影子，甲一律偏航拒写。"""
    seal = conn.execute(
        "SELECT path FROM write_path_seals WHERE scope='flag_rule' AND scope_id=?",
        (f"{flag_id}:{env_id}",),
    ).fetchone()
    if seal is not None and seal["path"] != WRITE_OFFICIAL:
        raise HTTPException(
            409,
            detail="当班封死拒写：成员命中走乙影子，正式区零改待升正",
        )
    if cohort_id is None:
        return
    state = member_snapshot_state(conn, flag_id, env_id, cohort_id)
    if state["open_member_shadows"] > 0:
        raise HTTPException(
            409,
            detail="乙当班：成员命中影子草案待升正，正式命中零改拒写",
        )


def member_ledger(conn, cohort_id: int | None) -> dict:
    """成员表实况与人群计数声明是否账实相符。"""
    live = 0
    declared = 0
    if cohort_id is not None:
        live = conn.execute(
            "SELECT COUNT(*) c FROM cohort_members WHERE cohort_id=?", (cohort_id,)
        ).fetchone()["c"]
        row = conn.execute("SELECT member_count FROM cohorts WHERE id=?", (cohort_id,)).fetchone()
        declared = int(row["member_count"]) if row else 0
    return {
        "live_member_count": live,
        "declared_member_count": declared,
        "ledger_consistent": live == declared,
    }


def member_snapshot_state(conn, flag_id: int, env_id: int, cohort_id: int | None) -> dict:
    """账实：正式规则人群列 vs 成员表实况 + 开放成员命中影子 + 当班写路径。"""
    open_shadows = conn.execute(
        "SELECT COUNT(*) c FROM rule_shadows "
        "WHERE flag_id=? AND env_id=? AND cohort_id=? AND member_hit=1 AND status='open'",
        (flag_id, env_id, cohort_id),
    ).fetchone()["c"]
    ledger = member_ledger(conn, cohort_id)
    seal = conn.execute(
        "SELECT path, on_duty FROM write_path_seals WHERE scope='flag_rule' AND scope_id=?",
        (f"{flag_id}:{env_id}",),
    ).fetchone()
    on_duty_path = seal["path"] if seal else None
    consistent = ledger["ledger_consistent"]
    snapshot_valid = open_shadows == 0 and consistent
    if open_shadows:
        readiness = "pending_promote"
    elif consistent:
        readiness = "ready"
    else:
        readiness = "stale_snapshot"
    return {
        **ledger,
        "open_member_shadows": open_shadows,
        "on_duty_path": on_duty_path,
        "snapshot_valid": snapshot_valid,
        "readiness": readiness,
        "ready": readiness == "ready",
    }


def assert_flag_publishable(status: str) -> None:
    if status in ("archived",):
        raise HTTPException(400, detail="已归档开关不可发布")


def assert_not_killed_or_allow_kill(status: str, for_kill: bool = False) -> None:
    if for_kill:
        if status == "archived":
            raise HTTPException(400, detail="已归档不可熔断")
        return
    if status == "killed":
        raise HTTPException(400, detail="已熔断，须先恢复再发布")


def subject_bucket(subject_key: str, salt: str = "") -> int:
    """稳定哈希到 0..99，用于百分比灰度。"""
    dig = hashlib.sha256(f"{salt}:{subject_key}".encode()).hexdigest()
    return int(dig[:8], 16) % 100


def eval_percent(subject_key: str, percent: int, flag_key: str) -> bool:
    if percent <= 0:
        return False
    if percent >= 100:
        return True
    return subject_bucket(subject_key, flag_key) < percent


def combine_rule(kind: str, percent_hit: bool, cohort_hit: bool) -> bool:
    if kind == "percent":
        return percent_hit
    if kind == "cohort":
        return cohort_hit
    if kind == "percent_and_cohort":
        return percent_hit and cohort_hit
    return False
