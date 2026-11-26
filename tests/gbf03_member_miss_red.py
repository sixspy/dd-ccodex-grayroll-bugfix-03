"""GBF03 甲路径红测：成员已写入成员表，正式命中仍读昨夜快照判否。

夹具「成员已写入但命中仍否」：
- 通过 API 建人群、建开关、走甲路径发布 cohort 规则；
- 成员入册后，求值必须联查 cohort_members 并命中；
- 未联查到的新成员不得命中，且正式规则零增；
- 甲路径封死后，显式声明正式路径却调用影子草案接口属偏航，必须拒写且零影子落库。
"""
from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app import app


def _login(client: TestClient, user: str = "writer", password: str = "writer123") -> dict[str, str]:
    r = client.post("/api/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _seed_cohort_rule(client: TestClient, h: dict[str, str], tag: str) -> tuple[int, int, str]:
    cid = client.post(
        "/api/cohorts",
        headers=h,
        json={"code": f"gbf03a-{tag}", "title": "甲联查人群", "note": "成员入册联查夹具"},
    ).json()["id"]
    fid = client.post(
        "/api/flags",
        headers=h,
        json={"key": f"gbf03a.{tag}", "title": "甲联查开关", "owner": "writer"},
    ).json()["id"]
    pub = client.post(
        "/api/releases/publish",
        headers=h,
        json={
            "flag_id": fid,
            "env_id": 1,
            "kind": "cohort",
            "percent": 0,
            "cohort_id": cid,
            "summary": "甲路径联查成员表验证",
            "use_shadow": False,
        },
    )
    assert pub.status_code == 200, pub.text
    assert pub.json()["mode"] == "official"
    return cid, fid, f"gbf03a.{tag}"


def _rule_version(client: TestClient, h: dict[str, str], fid: int, eid: int) -> int:
    official = client.get("/api/rules", headers=h).json()["official"]
    return next(
        r["version"] for r in official if r["flag_id"] == fid and r["env_id"] == eid
    )


def test_member_enrolled_official_hit_must_join_member_table() -> None:
    """甲断言：成员已在册，正式命中仍否即红。"""
    with TestClient(app) as client:
        h = _login(client)
        tag = uuid.uuid4().hex[:8]
        cid, fid, flag_key = _seed_cohort_rule(client, h, tag)
        subject = f"s-new-{tag}"

        add = client.post(
            f"/api/cohorts/{cid}/members", headers=h, json={"subject_key": subject}
        )
        assert add.status_code == 200, add.text

        members = client.get(f"/api/cohorts/{cid}/members", headers=h).json()["items"]
        assert any(m["subject_key"] == subject for m in members), "夹具前置：成员须已在册"

        version_before = _rule_version(client, h, fid, 1)
        ev = client.post(
            "/api/evaluate",
            headers=h,
            json={"flag_key": flag_key, "env_code": "dev", "subject_key": subject},
        )
        assert ev.status_code == 200, ev.text
        body = ev.json()
        assert body.get("cohort_hit") is True, "成员已在册，命中链路必须联查 cohort_members"
        assert body.get("enabled") is True, body
        assert body.get("member_source") == "cohort_members"
        assert _rule_version(client, h, fid, 1) == version_before, "命中求值不得增改正式规则（零增）"

        miss = client.post(
            "/api/evaluate",
            headers=h,
            json={
                "flag_key": flag_key,
                "env_code": "dev",
                "subject_key": f"s-miss-{tag}",
            },
        ).json()
        assert miss.get("cohort_hit") is False, "未联查到的新成员不得命中"
        assert miss.get("enabled") is False
        assert _rule_version(client, h, fid, 1) == version_before, "未联查到须正式零增拒写"

        # 甲路径封死：显式声明走正式路径却调用影子草案接口，属两边混用偏航，必须拒写。
        shadows_before = len(client.get("/api/rules", headers=h).json()["shadows"])
        sealed = client.post(
            "/api/rules/shadow-bind",
            headers=h,
            json={
                "flag_id": fid,
                "env_id": 1,
                "kind": "cohort",
                "percent": 0,
                "cohort_id": cid,
                "write_path": "official",
            },
        )
        assert sealed.status_code == 409, sealed.text
        shadows_after = len(client.get("/api/rules", headers=h).json()["shadows"])
        assert shadows_after == shadows_before, "偏航拒写不得落影子草案"
