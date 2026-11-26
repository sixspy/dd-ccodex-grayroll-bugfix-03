"""GBF03 争用红测：双修者争「同人群成员写入互斥」，败方零正式改只记痕。

并发双请求 duel_member_snapshot_stale 同人群成员写入：
- 两路不得无锁双成（两条写入都成功即红）；
- 败方须 409 拒写，零正式改，只在 contention_marks 记痕；
- 成方成员入册后，求值命中须联查成员表并命中。
"""
from __future__ import annotations

import threading
import uuid

from fastapi.testclient import TestClient

from app import app


def _login(client: TestClient, user: str) -> dict[str, str]:
    r = client.post("/api/login", json={"username": user, "password": "admin123" if user == "admin" else "writer123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_duel_member_write_must_be_mutually_exclusive() -> None:
    """争用断言：两路「同人群成员写入互斥」无锁双成即红。"""
    tag = uuid.uuid4().hex[:8]
    with TestClient(app) as ca, TestClient(app) as cb:
        ha = _login(ca, "admin")
        hb = _login(cb, "writer")
        cid = ca.post(
            "/api/cohorts",
            headers=ha,
            json={"code": f"gbf03c-{tag}", "title": "争用人群", "note": "双修者互斥夹具"},
        ).json()["id"]
        fid = ca.post(
            "/api/flags",
            headers=ha,
            json={"key": f"gbf03c.{tag}", "title": "争用开关", "owner": "admin"},
        ).json()["id"]
        pub = ca.post(
            "/api/releases/publish",
            headers=ha,
            json={
                "flag_id": fid,
                "env_id": 1,
                "kind": "cohort",
                "percent": 0,
                "cohort_id": cid,
                "summary": "争用基线正式规则",
                "use_shadow": False,
            },
        )
        assert pub.status_code == 200, pub.text

        a_subject, b_subject = f"duel-a-{tag}", f"duel-b-{tag}"
        results: dict[str, int] = {}
        barrier = threading.Barrier(2)
        # 争用窗口在成员写入事务内开合：两路必须都在同一人群写入上争锁。

        def write(actor: str, client: TestClient, headers: dict[str, str], subject: str) -> None:
            barrier.wait(timeout=10)
            r = client.post(
                f"/api/cohorts/{cid}/members",
                headers=headers,
                json={"subject_key": subject},
            )
            results[actor] = r.status_code

        ta = threading.Thread(target=write, args=("admin", ca, ha, a_subject))
        tb = threading.Thread(target=write, args=("writer", cb, hb, b_subject))
        ta.start()
        tb.start()
        ta.join(timeout=30)
        tb.join(timeout=30)

        assert sorted(results.values()).count(200) == 1, f"同人群成员写入必须互斥：{results}"
        assert sorted(results.values()).count(409) == 1, f"败方须拒写：{results}"

        members = ca.get(f"/api/cohorts/{cid}/members", headers=ha).json()["items"]
        assert len([m for m in members if m["subject_key"] in (a_subject, b_subject)]) == 1

        marks = ca.get("/api/locks/contention", headers=ha).json()["items"]
        assert any(
            m["lock_key"] == f"cohort-members:{cid}"
            and "duel_member_snapshot_stale" in m.get("reason", "")
            for m in marks
        ), marks

        official = ca.get("/api/rules", headers=ha).json()["official"]
        fid_rules = [r for r in official if r["flag_id"] == fid and r["env_id"] == 1]
        assert len(fid_rules) == 1 and fid_rules[0]["version"] == 1, "争用不得改动正式规则"

        winner = next(s for s, code in results.items() if code == 200)
        subject = a_subject if winner == "admin" else b_subject
        ev = ca.post(
            "/api/evaluate",
            headers=ha,
            json={"flag_key": f"gbf03c.{tag}", "env_code": "dev", "subject_key": subject},
        ).json()
        assert ev["cohort_hit"] is True, ev
        assert ev["enabled"] is True, ev
