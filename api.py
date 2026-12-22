"""야구 데이터 조회 API.

실행: uvicorn api:app --reload   →  http://127.0.0.1:8000/docs
"""
import html
import os
import re

import pandas as pd
import psycopg
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from psycopg.rows import dict_row
from pydantic import BaseModel

import winprob

DSN = os.environ.get("DATABASE_URL", "postgresql://baseball:baseball@127.0.0.1:5433/baseball")
READER_DSN = os.environ.get("READER_DATABASE_URL", "postgresql://reader:reader@127.0.0.1:5433/baseball")
app = FastAPI(title="Baseball Data Platform",
              description="The information used here was obtained free of charge from and is copyrighted by "
                          "Retrosheet. Interested parties may contact Retrosheet at www.retrosheet.org.")


def query(sql, params=(), dsn=DSN):
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return conn.execute(sql, params).fetchall()


@app.get("/standings")
def standings(season: int = 2025):
    """정규시즌 순위: 승·패·승률·득실차, 리그 전체 순위."""
    return query("""
        WITH r AS (
            SELECT home_team team, (home_runs > vis_runs)::int w, home_runs - vis_runs rd FROM games
            WHERE season = %(s)s AND gametype = 'regular'
            UNION ALL
            SELECT vis_team, (vis_runs > home_runs)::int, vis_runs - home_runs FROM games
            WHERE season = %(s)s AND gametype = 'regular')
        SELECT team, sum(w) wins, count(*) - sum(w) losses, round(avg(w), 3) pct, sum(rd) run_diff,
               rank() OVER (ORDER BY avg(w) DESC) rank
        FROM r GROUP BY team ORDER BY rank, team""", {"s": season})


@app.get("/games")
def games(date: str, team: str | None = None):
    """날짜(YYYY-MM-DD)의 경기 목록. team을 주면 그 팀 경기만."""
    return query("""
        SELECT gid, game_date, gametype, vis_team, vis_runs, home_team, home_runs, innings, attendance
        FROM games WHERE game_date = %s AND (%s::text IS NULL OR %s IN (vis_team, home_team)) ORDER BY gid""",
                 (date, team, team))


def game_wp(gid):
    rows = query("""
        SELECT p.seq, p.inning, p.top_bot, p.outs_pre, p.bases_pre, p.score_v, p.score_h, p.runs, p.batter,
               p.event, p.score_h - p.score_v AS diff, g.vis_team, g.home_team, g.vis_runs, g.home_runs,
               coalesce(pl.first || ' ' || pl.last, p.batter) AS batter_name
        FROM plays p JOIN games g USING (gid) LEFT JOIN players pl ON pl.id = p.batter WHERE gid = %s AND p.outs_pre BETWEEN 0 AND 2 ORDER BY seq""", (gid,))
    if not rows:
        raise HTTPException(404, f"경기 없음: {gid}")
    df = pd.DataFrame(rows)
    df["wp"] = winprob.predict(df).round(3)
    # 다음 플레이 직전 확률 - 이번 플레이 직전 확률 = 이번 플레이가 바꾼 확률(WPA). 마지막 플레이는 최종 결과(0/1)와 비교
    final = float(df.home_runs[0] > df.vis_runs[0])
    df["wpa"] = (df.wp.shift(-1).fillna(final) - df.wp).round(3)
    return df


@app.get("/games/{gid}/winprob")
def game_winprob(gid: str):
    """플레이마다 홈팀 승리 확률과, 확률을 가장 크게 바꾼 플레이 3개."""
    df = game_wp(gid)
    cols = ["seq", "inning", "top_bot", "outs_pre", "bases_pre", "score_v", "score_h", "batter", "batter_name", "event",
            "wp", "wpa"]
    swings = df.loc[df.wpa.abs().nlargest(3).index, cols]
    return {"gid": gid, "vis_team": df.vis_team[0], "home_team": df.home_team[0],
            "final": [int(df.vis_runs[0]), int(df.home_runs[0])],
            "biggest_swings": swings.to_dict("records"), "plays": df[cols].to_dict("records")}


@app.get("/games/{gid}/chart", response_class=HTMLResponse)
def game_chart(gid: str):
    """승리 확률 흐름 그래프 (SVG 한 장)."""
    df = game_wp(gid)
    w, h, n = 900, 320, len(df)
    # 플레이 직전 확률 n개 + 경기 종료 결과(0 또는 1) 1개를 이어 그린다
    wp = list(df.wp) + [float(df.home_runs[0] > df.vis_runs[0])]
    xs = [i * w / n for i in range(n + 1)]
    pts = " ".join(f"{x:.1f},{(1 - p) * h:.1f}" for x, p in zip(xs, wp))
    ticks = "".join(f'<line x1="{xs[i]:.1f}" y1="0" x2="{xs[i]:.1f}" y2="{h}" stroke="#e5e7eb"/>'
                    f'<text x="{xs[i] + 3:.1f}" y="{h + 16}" font-size="11" fill="#6b7280">{inn}회</text>'
                    for i, inn in df.groupby("inning").head(1)[["inning"]].itertuples())
    # 확률을 가장 크게 바꾼 플레이 3개: 그 플레이가 끝난 지점(다음 점)에 표시
    marks = ""
    for i in df.wpa.abs().nlargest(3).index:
        x, y = xs[i + 1], (1 - wp[i + 1]) * h
        label = f"{df.inning[i]}회{'말' if df.top_bot[i] else '초'} {df.batter_name[i]} {df.wpa[i] * 100:+.0f}%p"
        marks += (f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="#dc2626"/>'
                  f'<text x="{x - 8:.1f}" y="{y + (20 if y < h / 2 else -12):.1f}" font-size="12" text-anchor="end" '
                  f'fill="#dc2626" stroke="#fff" stroke-width="4" paint-order="stroke">{html.escape(label)}</text>')
    v, hm = df.vis_team[0], df.home_team[0]
    return f"""<!doctype html><meta charset="utf-8"><title>{gid} 승리 확률</title>
<body style="font-family:sans-serif;margin:24px"><h2>{v} {df.vis_runs[0]} : {df.home_runs[0]} {hm} · 홈팀({hm}) 승리 확률</h2>
<svg width="{w + 50}" height="{h + 30}" style="overflow:visible"><g transform="translate(30,0)">{ticks}
<line x1="0" y1="{h / 2}" x2="{w}" y2="{h / 2}" stroke="#9ca3af" stroke-dasharray="4"/>
<text x="-28" y="10" font-size="11">100%</text><text x="-24" y="{h / 2 + 4}" font-size="11">50%</text>
<text x="-18" y="{h}" font-size="11">0%</text>
<polyline points="{pts}" fill="none" stroke="#4338ca" stroke-width="2"/>{marks}</g></svg>
<p style="color:#374151;font-size:13px">빨간 점: 홈팀 승리 확률을 가장 크게 바꾼 플레이 3개 (그 플레이로 바뀐 확률)</p>
<p style="color:#6b7280;font-size:12px">Data: Retrosheet (www.retrosheet.org)</p></body>"""


@app.get("/quality")
def quality():
    """시즌별 마지막 적재 실행과 품질 검사 결과."""
    return query("""
        SELECT r.season, r.id run_id, r.finished_at, r.games, r.plays, r.status,
               json_object_agg(q.check_name, q.failed) checks
        FROM etl_runs r JOIN quality_results q ON q.run_id = r.id
        WHERE r.id IN (SELECT max(id) FROM etl_runs GROUP BY season)
        GROUP BY r.id ORDER BY r.season""")


# --- 자연어 질문 → SQL ---------------------------------------------------------------
SCHEMA_HINT = """PostgreSQL 테이블 (MLB 2024~2025 시즌):
games(gid, season, game_date, gametype['regular','wildcard','divisionseries','lcs','worldseries','allstar'],
      site, vis_team, home_team, vis_runs, home_runs, innings, attendance, minutes)
plays(gid, seq, inning, top_bot[0=초 원정 공격,1=말 홈 공격], outs_pre, bases_pre[1루=1,2루=2,3루=4 비트],
      score_v, score_h, runs, batter, pitcher, event, pa, hr, k, walk)
players(id, first, last)  -- plays.batter·pitcher = players.id
팀 코드는 Retrosheet 3글자(NYA=양키스, LAN=다저스, BOS=레드삭스 ...). 선수 ID는 'ohtas001' 같은 형식."""
FORBIDDEN = re.compile(r"\b(insert|update|delete|drop|alter|create|grant|revoke|truncate|copy|call|do|"
                       r"pg_sleep|pg_read|set|reset|vacuum|lock)\b", re.I)


def safe_sql(sql):
    """LLM이 만든 SQL을 한 문장짜리 조회(SELECT/WITH)로만 받는다. 실제 방어는 읽기 전용 계정·트랜잭션이 맡고, 이건 1차 거름망."""
    s = re.sub(r"^```(?:sql)?|```$", "", sql.strip(), flags=re.I).strip().rstrip(";").strip()
    if ";" in s or not re.match(r"(select|with)\b", s, re.I) or FORBIDDEN.search(s):
        raise HTTPException(400, f"조회 문장만 실행할 수 있어요: {s[:200]}")
    return s


def to_sql(question):
    from openai import OpenAI  # 키가 없어도 나머지 API는 돌도록 여기서 불러온다
    r = OpenAI().chat.completions.create(model=os.environ.get("OPENAI_MODEL", "gpt-4o-mini"), temperature=0, messages=[
        {"role": "system", "content": SCHEMA_HINT + "\n질문에 답하는 PostgreSQL SELECT 문 하나만 출력한다. 설명·코드블록 없이."},
        {"role": "user", "content": question}])
    return r.choices[0].message.content


class Ask(BaseModel):
    question: str


@app.post("/ask")
def ask(body: Ask):
    """자연어 질문 → LLM이 SQL 생성 → 읽기 전용 계정으로 실행(3초 제한, 최대 100줄)."""
    sql = safe_sql(to_sql(body.question))
    with psycopg.connect(READER_DSN, row_factory=dict_row) as conn:
        conn.read_only = True
        conn.execute("SET statement_timeout = '3s'")
        try:
            rows = conn.execute(f"SELECT * FROM ({sql}) q LIMIT 100").fetchall()
        except psycopg.Error as e:
            raise HTTPException(400, f"SQL 실행 실패: {e.diag.message_primary or e}") from e
    return {"question": body.question, "sql": sql, "rows": rows}
