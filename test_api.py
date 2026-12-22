"""DB에 2023~2026 시즌이 적재된 상태에서 돈다: docker compose up -d && python etl.py"""
import pandas as pd
import psycopg
import pytest
from fastapi.testclient import TestClient

import api
import etl

c = TestClient(api.app)
GOOD = dict(release_speed_kmh=145.0, vx0=0.0, vy0=-132.0, vz0=0.0, az=-15.0, sz_top=3.4, sz_bot=1.6, plate_x=0.1)


@pytest.mark.parametrize("change, want", [
    ({}, "ok"), ({"release_speed_kmh": 0.0}, "error"), ({"az": 3.0}, "error"), ({"sz_top": 0.3}, "error"),
    ({"release_speed_kmh": 120.0}, "error"),  # 궤적은 145km/h인데 구속은 120
    ({k: None for k in ("vx0", "vy0", "vz0", "az", "sz_top", "sz_bot", "plate_x")}, "missing")])
def test_tracking_status(change, want):
    d = pd.DataFrame([GOOD | change]).astype(float)
    assert etl.tracking_status(d)[0] == want


def test_standings_match_official():
    s = {t["team"]: t for t in c.get("/standings", params={"season": 2025}).json()}
    assert (s["KT"]["win"], s["KT"]["draw"], s["KT"]["loss"]) == (71, 5, 68)  # 언론에 보도된 최종 성적
    assert sum(t["win"] for t in s.values()) == sum(t["loss"] for t in s.values())


def test_quality_recorded():
    q = {r["season"]: r["checks"] for r in c.get("/quality").json()}
    assert set(q) == {2023, 2024, 2025, 2026}
    for checks in q.values():
        assert checks["team_games_not_144"] == checks["score_decrease"] == checks["game_without_pitches"] == 0
        assert checks["tracking_error"] > 0


def test_zero_speed_pitches_flagged():
    rows = api.query("SELECT tracking FROM pitches WHERE speed_kmh = 0")
    assert len(rows) == 11 and {r["tracking"] for r in rows} == {"error"}  # 2024-05-04 두산-LG


def test_pitchers_and_report():
    r = c.get("/pitchers", params={"team": "두산", "season": 2026}).json()
    kwak = next(x for x in r if x["pitcher"] == "곽빈" and x["pitch_type"] == "직구")
    assert 150 < kwak["avg_kmh"] < 157
    assert "곽빈" in c.get("/report").text
    assert c.get("/pitchers", params={"team": "없는팀"}).status_code == 404


def test_reload_is_idempotent():
    count = "SELECT count(*) n FROM pitches"
    before = api.query(count)
    with psycopg.connect(etl.DSN) as conn:
        etl.load(2026, conn)
    assert api.query(count) == before


def test_failed_load_keeps_data_and_is_recorded(monkeypatch):
    before = api.query("SELECT count(*) n FROM pitches")
    monkeypatch.setitem(etl.CHECKS, "broken", "SELECT * FROM no_such_table")  # 적재 뒤 검사에서 실패시킨다
    with psycopg.connect(etl.DSN) as conn:
        with pytest.raises(psycopg.Error):
            etl.load(2026, conn)
        run = conn.execute("SELECT id, status FROM etl_runs ORDER BY id DESC LIMIT 1").fetchone()
        conn.execute("DELETE FROM etl_runs WHERE id = %s", (run[0],))
    assert run[1] == "failed" and api.query("SELECT count(*) n FROM pitches") == before
