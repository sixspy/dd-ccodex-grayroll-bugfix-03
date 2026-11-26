"""GBF03 乙路径假绿红测：总览把旧快照否决当成已齐套假绿。

乙路径：成员变更先落影子命中草案，正式命中零改待升正。
- 影子草案未升正前，总览不得把 cohort 规则宣称为已齐套；
- 旧快照否决（cohort_hit=False）必须暴露为未齐套 / 待升正；
- 升正后才可显示齐套，且正式规则版本前进。
"""
from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app import app


def _login(client: TestClient) -> dict[str, str]:
    r = client.post("/api/login", json={"username": "writer", "password": "writer123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _board_row(client: TestClient, h: dict[str, str], fid: int, env: str = "dev") -> dict:
    rows = client.get("/api/evaluate/board", headers=h).json()["rules"]
    hits = [r for r in rows if r.get("flag_id") == fid and r.get("env_code") == env]
    assert len(hits) == 1, f"总览须按 flag_id/env_code 定位规则行，实际：{rows}"
    row = hits[0]
    for field in ("readiness", "ready", "snapshot_valid", "open_member_shadows"):
        assert field in row, f"总览缺账实字段 {field}，无法判定旧快照否决：{row}"
    return row


def test_board_must_not_report_stale_snapshot_as_ready() -> None:
    """乙断言：总览把旧快照否决当成已齐套即红。"""
    with TestClient(app) as client:
        h = _login(client)
        tag = uuid.uuid4().hex[:8]
        cid = client.post(
            "/api/cohorts",
            headers=h,
            json={"code": f"gbf03b-{tag}", "title": "乙影子人群", "note": "影子命中草案夹具"},
        ).json()["id"]
        fid = client.post(
            "/api/flags",
            headers=h,
            json={"key": f"gbf03b.{tag}", "title": "乙影子开关", "owner": "writer"},
        ).json()["id"]
        base = client.post(
            "/api/releases/publish",
            headers=h,
            json={
                "flag_id": fid,
                "env_id": 1,
                "kind": "cohort",
                "percent": 0,
                "cohort_id": cid,
                "summary": "乙路径基线正式规则",
                "use_shadow": False,
            },
        )
        assert base.status_code == 200, base.text

        # 成员变更走乙路径：成员先入册，再落影子命中草案，正式规则零改。
        subject = f"s-b-{tag}"
        add = client.post(
            f"/api/cohorts/{cid}/members", headers=h, json={"subject_key": subject}
        )
        assert add.status_code == 200, add.text
        draft = client.post(
            "/api/rules/shadow-bind",
            headers=h,
            json={
                "flag_id": fid,
                "env_id": 1,
                "kind": "cohort",
                "percent": 0,
                "cohort_id": cid,
                "member_hit": True,
                "subject_key": subject,
            },
        )
        assert draft.status_code == 200, draft.text
        assert draft.json()["mode"] == "shadow"
        base_version = _board_row(client, h, fid)["version"]

        # 总览：有开放影子命中草案时，旧快照否决不得被当成已齐套。
        board = _board_row(client, h, fid)
        assert board["readiness"] == "pending_promote", board
        assert board["ready"] is False, board
        assert board["snapshot_valid"] is False, board
        assert board["open_member_shadows"] >= 1, board
        assert board["version"] == base_version, "影子草案阶段正式命中零改"

        # 乙当班封死：成员命中影子待升正期间，正式发布偏航拒写。
        sealed = client.post(
            "/api/releases/publish",
            headers=h,
            json={
                "flag_id": fid,
                "env_id": 1,
                "kind": "cohort",
                "percent": 0,
                "cohort_id": cid,
                "summary": "影子待升正期间偏航正式发布",
                "use_shadow": False,
            },
        )
        assert sealed.status_code == 409, sealed.text
        assert _board_row(client, h, fid)["version"] == base_version, "偏航拒写不得改正式规则"

        # 升正：正式规则前进一个版本，总览才可报齐套。
        promote = client.post(
            f"/api/rules/shadow/{draft.json()['id']}/promote", headers=h, json={}
        )
        assert promote.status_code == 200, promote.text
        board = _board_row(client, h, fid)
        assert board["readiness"] == "ready", board
        assert board["ready"] is True, board
        assert board["snapshot_valid"] is True, board
        assert board["open_member_shadows"] == 0, board
        assert board["version"] == base_version + 1
