"""KBO 데이터 조회 API.

실행: uvicorn api:app   →  http://127.0.0.1:8000/docs
"""
import os
from datetime import date
from html import escape

import psycopg
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from psycopg.rows import dict_row

DSN = os.environ.get("DATABASE_URL", "postgresql://baseball:baseball@127.0.0.1:5433/baseball")
app = FastAPI(title="KBO Data Platform", description="KBO 정규시즌 경기·투구 데이터 조회 (비공식)")


def query(sql, params=()):
    with psycopg.connect(DSN, row_factory=dict_row) as conn:
        return conn.execute(sql, params).fetchall()


@app.get("/standings")
def standings(season: int = 2026):
    """정규시즌 순위. KBO 승률은 무승부를 빼고 승 / (승 + 패)로 계산한다."""
    return query("""
        WITH r AS (
            SELECT home_team team, home_score - away_score diff FROM games WHERE season = %(s)s
            UNION ALL
            SELECT away_team, away_score - home_score FROM games WHERE season = %(s)s),
        t AS (
            SELECT team, count(*) FILTER (WHERE diff > 0) win, count(*) FILTER (WHERE diff = 0) draw,
                   count(*) FILTER (WHERE diff < 0) loss
            FROM r GROUP BY team)
        SELECT rank() OVER (ORDER BY win::numeric / nullif(win + loss, 0) DESC) AS rank, name AS team, win, draw, loss,
               round(win::numeric / nullif(win + loss, 0), 3)::float pct
        FROM t JOIN teams ON code = team ORDER BY rank, name""", {"s": season})


@app.get("/games")
def games(date: date, team: str | None = None):
    """날짜(YYYY-MM-DD)의 경기 결과. team(예: 두산)을 주면 그 팀 경기만."""
    return query("""
        SELECT game_id, a.name away, away_score, home_score, h.name home, innings
        FROM games JOIN teams a ON a.code = away_team JOIN teams h ON h.code = home_team
        WHERE game_date = %s AND (%s::text IS NULL OR %s IN (a.name, h.name)) ORDER BY game_id""", (date, team, team))


@app.get("/pitchers")
def pitchers(team: str = "두산", season: int = 2026):
    """팀 투수들의 구종별 투구 수와 평균·최고 구속. 측정 오류로 표시한 공은 뺀다."""
    if not query("SELECT 1 FROM teams WHERE name = %s", (team,)):
        raise HTTPException(404, f"없는 팀: {team}")
    return query("""
        SELECT pl.name pitcher, pitch_type, count(*) pitches,
               round(avg(speed_kmh)::numeric, 1)::float avg_kmh, max(speed_kmh) max_kmh, p.pitcher pitcher_id
        FROM pitches p JOIN games g USING (game_id) JOIN players pl ON pl.id = p.pitcher
        JOIN teams t ON t.code = CASE WHEN is_top THEN home_team ELSE away_team END  -- 초에는 홈팀이 던진다
        WHERE season = %s AND t.name = %s AND tracking <> 'error' AND pitch_type IS NOT NULL
        GROUP BY p.pitcher, pl.name, pitch_type ORDER BY sum(count(*)) OVER (PARTITION BY p.pitcher) DESC, p.pitcher, pitches DESC""",
                 (season, team))


@app.get("/report", response_class=HTMLResponse)
def report(team: str = "두산", season: int = 2026):
    """투구 수가 많은 투수 10명의 구종별 평균 구속 표."""
    by = {}
    for r in pitchers(team, season):
        by.setdefault((r["pitcher_id"], r["pitcher"]), {})[r["pitch_type"]] = r
    top = list(by.items())[:10]
    kinds = [k for k in ("직구", "투심", "커터", "슬라이더", "스위퍼", "커브", "체인지업", "포크")
             if any(k in v for _, v in top)]
    head = "".join(f"<th>{k}</th>" for k in kinds)
    body = "".join(f"<tr><th>{escape(name)}</th>" + "".join(
        f"<td><b>{v[k]['avg_kmh']}</b><small>{v[k]['pitches']:,}구</small></td>" if k in v else "<td>-</td>" for k in kinds)
        + "</tr>" for (_, name), v in top)
    return f"""<!doctype html><html lang="ko"><meta charset="utf-8"><title>{escape(team)} 투수 구속</title>
<style>body{{font-family:'Malgun Gothic',sans-serif;margin:28px;color:#111827}}table{{border-collapse:collapse}}
th,td{{border:1px solid #d1d5db;padding:9px 14px;text-align:center}}thead th{{background:#131230;color:#fff}}
small{{display:block;color:#4b5563;font-size:12px}}p{{color:#4b5563;font-size:13px}}</style>
<h2>{season} {escape(team)} 투수 구종별 평균 구속 (km/h)</h2>
<table><thead><tr><th>투수</th>{head}</tr></thead><tbody>{body}</tbody></table>
<p>정규시즌, 투구 수가 많은 순서로 10명. 측정 오류로 표시한 공은 뺐다.</p></html>"""


@app.get("/quality")
def quality():
    """시즌별 마지막 적재와 품질 검사 결과 (걸린 건수)."""
    return query("""
        SELECT r.season, r.finished_at, r.games, r.pitches, r.status, json_object_agg(q.check_name, q.failed) checks
        FROM etl_runs r JOIN quality_results q ON q.run_id = r.id
        WHERE r.id IN (SELECT max(id) FROM etl_runs GROUP BY season)
        GROUP BY r.id ORDER BY r.season""")
