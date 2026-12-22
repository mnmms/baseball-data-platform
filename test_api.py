"""DB가 떠 있고 2024·2025 시즌이 적재된 상태에서 돈다: docker compose up -d && python etl.py 2024 2025 && python winprob.py"""
import pandas as pd
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import api
import etl

c = TestClient(api.app)


def test_transform_bases_seq_and_np():
    games = pd.DataFrame({"gid": ["G1"], "season": [2025], "date": [20250401], "gametype": ["regular"], "site": ["X"],
                          "visteam": ["A"], "hometeam": ["B"], "vruns": [1], "hruns": [0], "innings": [9],
                          "attendance": ["1000"], "timeofgame": ["180"]})
    plays = pd.DataFrame({"gid": ["G1", "G1", "G1", "G2"], "event": ["S7", "NP", "HR", "K"], "inning": 1, "top_bot": 0,
                          "outs_pre": 0, "outs_post": 0, "br1_pre": [None, None, "x", None], "br2_pre": None,
                          "br3_pre": [None, None, "y", None], "score_v": 0, "score_h": 0, "runs": [0, 0, 3, 0],
                          "batter": "b", "pitcher": "p", "pa": 1, "hr": [0, 0, 1, 0], "k": 0, "walk": 0})
    g, p = etl.transform(games, plays)
    assert list(p.event) == ["S7", "HR"]          # NP 줄과 경기 정보 없는 G2는 빠진다
    assert list(p.seq) == [1, 2]
    assert list(p.bases_pre) == [0, 5]            # 1루 + 3루 = 1 + 4
    assert list(g.columns) == etl.GAME_COLS and g.innings[0] == 1  # 예정 이닝(9)이 아니라 플레이 기준 실제 이닝


def test_quality_checks_recorded():
    q = {r["season"]: r for r in c.get("/quality").json()}
    assert q[2025]["status"] == "ok" and set(q[2025]["checks"]) == set(etl.CHECKS)
    assert q[2024]["checks"]["team_games_not_162"] == 2  # 2024 CLE-HOU 최종전 우천 취소(재편성 없음)


def test_standings_sum():
    s = c.get("/standings", params={"season": 2025}).json()
    assert len(s) == 30 and sum(t["wins"] for t in s) == sum(t["losses"] for t in s)


def test_winprob_ends_at_result():
    gid = c.get("/games", params={"date": "2025-09-28"}).json()[0]["gid"]
    r = c.get(f"/games/{gid}/winprob").json()
    wps = [p["wp"] for p in r["plays"]]
    assert all(0 <= w <= 1 for w in wps) and len(r["biggest_swings"]) == 3
    home_won = r["final"][1] > r["final"][0]
    assert (wps[-1] > 0.5) == home_won            # 마지막 플레이 직전엔 이기는 쪽으로 기울어 있어야 한다
    assert "<svg" in c.get(f"/games/{gid}/chart").text


def test_chart_marks_swings():
    page = c.get("/games/TOR202511010/chart").text  # 2025 월드시리즈 7차전
    assert page.count('fill="#dc2626"/>') == 3 and "Alejandro Kirk" in page


def test_extra_innings_counted():
    ws7 = c.get("/games", params={"date": "2025-11-01"}).json()[0]  # 2025 월드시리즈 7차전, 11회 연장
    assert ws7["innings"] == 11


@pytest.mark.parametrize("bad", ["DELETE FROM games", "SELECT 1; DROP TABLE games", "select pg_sleep(10)",
                                 "UPDATE plays SET runs = 0"])
def test_safe_sql_rejects(bad):
    with pytest.raises(HTTPException):
        api.safe_sql(bad)


def test_ask_runs_read_only(monkeypatch):
    monkeypatch.setattr(api, "to_sql", lambda q: "```sql\nSELECT home_team, count(*) n FROM games WHERE season = 2025 "
                                                 "AND gametype = 'regular' GROUP BY 1 ORDER BY 2 DESC;\n```")
    r = c.post("/ask", json={"question": "2025 홈경기 수"}).json()
    assert r["rows"][0]["n"] == 81
    # 거름망을 통과하는 조회라도 관리 테이블은 읽기 전용 계정 권한이 없어 막힌다
    monkeypatch.setattr(api, "to_sql", lambda q: "SELECT * FROM etl_runs")
    assert c.post("/ask", json={"question": "x"}).status_code == 400
