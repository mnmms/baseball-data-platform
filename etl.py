"""Retrosheet 시즌 CSV → PostgreSQL 적재 + 품질 검사.

사용: python etl.py 2024 2025
한 시즌은 한 트랜잭션: 기존 시즌 데이터를 지우고 다시 넣으므로 여러 번 돌려도 결과가 같다.
"""
import io
import os
import sys
import urllib.request
import zipfile
from pathlib import Path

import pandas as pd
import psycopg

DSN = os.environ.get("DATABASE_URL", "postgresql://baseball:baseball@127.0.0.1:5433/baseball")
DATA = Path(__file__).with_name("data")
URL = "https://www.retrosheet.org/downloads/{y}/{y}csvs.zip"

GAME_COLS = ["gid", "season", "game_date", "gametype", "site", "vis_team", "home_team",
             "vis_runs", "home_runs", "innings", "attendance", "minutes"]
PLAY_COLS = ["gid", "seq", "inning", "top_bot", "outs_pre", "outs_post", "bases_pre", "score_v", "score_h",
             "runs", "batter", "pitcher", "event", "pa", "hr", "k", "walk"]

# 검사 이름 → 실패 건수를 세는 SQL. 0건이면 통과.
CHECKS = {
    # 경기 정보 파일의 최종 점수와 플레이 기록을 더한 점수가 다른 경기
    "final_score_mismatch": """
        SELECT count(*) FROM games g JOIN (
            SELECT gid, max(score_v + CASE WHEN top_bot = 0 THEN runs ELSE 0 END) v,
                        max(score_h + CASE WHEN top_bot = 1 THEN runs ELSE 0 END) h
            FROM plays GROUP BY gid) p USING (gid)
        WHERE g.season = %(s)s AND (g.vis_runs <> p.v OR g.home_runs <> p.h)""",
    # 앞 플레이보다 점수가 줄어든 플레이 (점수는 늘기만 해야 한다)
    "score_decrease": """
        SELECT count(*) FROM (
            SELECT score_v - lag(score_v) OVER w dv, score_h - lag(score_h) OVER w dh
            FROM plays JOIN games USING (gid) WHERE season = %(s)s
            WINDOW w AS (PARTITION BY gid ORDER BY seq)) t
        WHERE dv < 0 OR dh < 0""",
    # 아웃 카운트가 0~2가 아닌 상태에서 시작한 플레이
    "outs_out_of_range": """
        SELECT count(*) FROM plays JOIN games USING (gid) WHERE season = %(s)s AND outs_pre NOT BETWEEN 0 AND 2""",
    # 플레이 기록이 하나도 없는 경기
    "game_without_plays": """
        SELECT count(*) FROM games g WHERE season = %(s)s AND NOT EXISTS (SELECT 1 FROM plays p WHERE p.gid = g.gid)""",
    # 정규시즌 경기 수가 162가 아닌 팀 (우천 취소 미편성 등으로 생길 수 있어 경고만)
    "team_games_not_162": """
        SELECT count(*) FROM (
            SELECT t, count(*) n FROM (
                SELECT vis_team t FROM games WHERE season = %(s)s AND gametype = 'regular'
                UNION ALL SELECT home_team FROM games WHERE season = %(s)s AND gametype = 'regular') x
            GROUP BY t) c WHERE n <> 162""",
}


def extract(season):
    """시즌 zip을 한 번만 받아 data/에 두고, 경기·플레이 CSV를 읽는다."""
    DATA.mkdir(exist_ok=True)
    z = DATA / f"{season}csvs.zip"
    if not z.exists():
        urllib.request.urlretrieve(URL.format(y=season), z)
    with zipfile.ZipFile(z) as f:
        games = pd.read_csv(f.open(f"{season}gameinfo.csv"), low_memory=False)
        plays = pd.read_csv(f.open(f"{season}plays.csv"), low_memory=False, usecols=[
            "gid", "inning", "top_bot", "outs_pre", "outs_post", "br1_pre", "br2_pre", "br3_pre", "score_v",
            "score_h", "runs", "batter", "pitcher", "event", "pa", "hr", "k", "walk"])
        players = pd.read_csv(f.open(f"{season}allplayers.csv"), usecols=["id", "first", "last"])
    return games, plays, players.drop_duplicates("id")  # 시즌 중 이적한 선수는 팀마다 한 줄씩 있다


def transform(games, plays):
    """원본 열 이름·형식을 테이블에 맞춘다. 원본 순서 = 경기 안의 플레이 순서."""
    g = pd.DataFrame({
        "gid": games.gid, "season": games.season,
        "game_date": pd.to_datetime(games.date.astype(str), format="%Y%m%d").dt.date,
        "gametype": games.gametype, "site": games.site, "vis_team": games.visteam, "home_team": games.hometeam,
        "vis_runs": games.vruns, "home_runs": games.hruns,
        "attendance": pd.to_numeric(games.attendance, errors="coerce"),
        "minutes": pd.to_numeric(games.timeofgame, errors="coerce"),
    })
    g.insert(9, "innings", None)
    p = plays[plays.event != "NP"].copy()  # NP(no play)는 교체 표시 줄이라 플레이가 아니다
    p["seq"] = p.groupby("gid").cumcount() + 1
    p["bases_pre"] = (p.br1_pre.notna() * 1 + p.br2_pre.notna() * 2 + p.br3_pre.notna() * 4)
    for c in ("pa", "hr", "k", "walk"):
        p[c] = p[c].fillna(0).astype(int).astype(bool)
    p = p[p.gid.isin(g.gid)]  # 경기 정보가 없는 플레이는 넣지 않는다 (외래 키)
    g["innings"] = g.gid.map(p.groupby("gid").inning.max())  # 경기 정보의 innings는 예정 이닝(9)이라 실제 이닝으로 바꾼다
    return g, p[PLAY_COLS]


def copy(cur, table, df):
    """COPY로 한 번에 넣는다. INSERT를 줄마다 하면 19만 줄에 수 분이 걸린다."""
    buf = io.StringIO()
    df.to_csv(buf, index=False, header=False, na_rep="\\N")
    buf.seek(0)
    with cur.copy(f"COPY {table} ({', '.join(df.columns)}) FROM STDIN WITH (FORMAT csv, NULL '\\N')") as cp:
        cp.write(buf.read())


def check(cur, season):
    """품질 검사를 돌려 {검사: 실패 건수}를 돌려준다."""
    out = {}
    for name, sql in CHECKS.items():
        cur.execute(sql, {"s": season})
        out[name] = cur.fetchone()[0]
    return out


def load(season, conn):
    games, plays, players = extract(season)
    games, plays = transform(games, plays)
    with conn.cursor() as cur:
        cur.execute("INSERT INTO etl_runs (season) VALUES (%s) RETURNING id", (season,))
        run = cur.fetchone()[0]
    conn.commit()  # 실행 기록은 적재가 실패해도 남긴다
    try:
        with conn.transaction(), conn.cursor() as cur:
            cur.executemany("INSERT INTO players VALUES (%s, %s, %s) ON CONFLICT (id) DO UPDATE "
                            "SET first = EXCLUDED.first, last = EXCLUDED.last",
                            players[["id", "first", "last"]].astype(object).where(players.notna(), None).values.tolist())
            cur.execute("DELETE FROM games WHERE season = %s", (season,))  # 플레이는 CASCADE로 같이 지워진다
            copy(cur, "games", games)
            copy(cur, "plays", plays)
            res = check(cur, season)
            for name, n in res.items():
                cur.execute("INSERT INTO quality_results VALUES (%s, %s, %s, %s)", (run, name, n, n == 0))
            status = "ok" if all(n == 0 for n in res.values()) else "warn"
            cur.execute("UPDATE etl_runs SET finished_at = now(), games = %s, plays = %s, status = %s WHERE id = %s",
                        (len(games), len(plays), status, run))
    except Exception as e:
        conn.execute("UPDATE etl_runs SET finished_at = now(), status = 'failed', error = %s WHERE id = %s", (str(e), run))
        conn.commit()
        raise
    return run, len(games), len(plays), res


def main(seasons):
    with psycopg.connect(DSN) as conn:
        conn.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
        conn.commit()
        for s in seasons:
            run, ng, npl, res = load(int(s), conn)
            bad = {k: v for k, v in res.items() if v}
            print(f"{s}: 경기 {ng:,} · 플레이 {npl:,} 적재 (실행 #{run}) · 품질 검사 {'통과' if not bad else bad}")


if __name__ == "__main__":
    main(sys.argv[1:] or ["2025"])
