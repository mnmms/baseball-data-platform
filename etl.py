"""KBO 투구 기록 → PostgreSQL 적재 + 품질 검사.

사용: python etl.py 2023 2024 2025 2026
한 시즌은 한 트랜잭션: 기존 시즌 데이터를 지우고 다시 넣으므로 여러 번 돌려도 결과가 같다.
"""
import io
import os
import sys
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg

DSN = os.environ.get("DATABASE_URL", "postgresql://baseball:baseball@127.0.0.1:5433/baseball")
DATA = Path(__file__).with_name("data")
# 원본이 갱신돼도 결과가 바뀌지 않게 버전을 고정한다
URL = ("https://huggingface.co/datasets/slothman3878/kbo_playbyplay/resolve/"
       "e2cd82b064902a4d42de128de6bf9043e62c6d80/v0/kbo_pbp_{y}.parquet")
ORDER = ["game_pk", "at_bat_number", "pitch_number"]

# 검사 이름 → 걸린 건수를 세는 SQL. 0건이면 통과.
CHECKS = {
    # 정규시즌 경기 수가 144가 아닌 팀
    "team_games_not_144": """
        SELECT count(*) FROM (
            SELECT t.code FROM teams t LEFT JOIN games g
              ON g.season = %(s)s AND t.code IN (g.away_team, g.home_team)
            GROUP BY t.code HAVING count(g.game_id) <> 144) x""",
    # 투구 기록이 하나도 없는 경기
    "game_without_pitches": """
        SELECT count(*) FROM games g WHERE season = %(s)s
          AND NOT EXISTS (SELECT 1 FROM pitches p WHERE p.game_id = g.game_id)""",
    # 앞 투구보다 점수가 줄어든 투구 (점수는 늘기만 해야 한다)
    "score_decrease": """
        SELECT count(*) FROM (
            SELECT p.away_score - lag(p.away_score) OVER w da, p.home_score - lag(p.home_score) OVER w dh
            FROM pitches p JOIN games g USING (game_id) WHERE g.season = %(s)s
            WINDOW w AS (PARTITION BY game_id ORDER BY at_bat, pitch_no)) x
        WHERE da < 0 OR dh < 0""",
    # 궤적이 측정되지 않은 투구
    "tracking_missing": """
        SELECT count(*) FROM pitches JOIN games USING (game_id) WHERE season = %(s)s AND tracking = 'missing'""",
    # 측정값이 물리적으로 말이 안 되는 투구 (구속 계산에서 제외)
    "tracking_error": """
        SELECT count(*) FROM pitches JOIN games USING (game_id) WHERE season = %(s)s AND tracking = 'error'""",
}


def extract(season):
    """시즌 파일을 한 번만 받아 data/에 두고 읽는다."""
    DATA.mkdir(exist_ok=True)
    f = DATA / f"kbo_pbp_{season}.parquet"
    if not f.exists():
        tmp = f.with_suffix(".part")  # 받다가 끊긴 파일을 완성본으로 착각하지 않게 한다
        urllib.request.urlretrieve(URL.format(y=season), tmp)
        tmp.replace(f)
    return pd.read_parquet(f)


def tracking_status(d):
    """투구마다 측정 상태를 정한다: ok, missing(궤적 없음), error(말이 안 되는 값)."""
    # 궤적의 속도(피트/초)를 km/h로 바꿔 기록된 구속과 비교한다
    v = np.sqrt(d.vx0**2 + d.vy0**2 + d.vz0**2) * 1.09728
    error = (~d.release_speed_kmh.between(60, 170)     # 구속 0 등
             | (d.az > 0)                              # 중력을 거슬러 위로 가속하는 공
             | (d.sz_top <= d.sz_bot)                  # 스트라이크존 위아래가 뒤집힘
             | ((d.release_speed_kmh - v).abs() > 10))  # 구속과 궤적이 서로 안 맞음
    return np.select([error, d.plate_x.isna()], ["error", "missing"], "ok")


def transform(raw, season):
    """원본 한 장을 선수·경기·투구로 나눈다."""
    raw = raw.sort_values(ORDER)
    players = pd.concat([raw[["pitcher", "pitcher_name"]].set_axis(["id", "name"], axis=1),
                         raw[["batter", "batter_name"]].set_axis(["id", "name"], axis=1)])
    players = players.sort_index().drop_duplicates("id", keep="last")
    last = raw.drop_duplicates("game_pk", keep="last")  # 마지막 줄의 점수가 최종 점수
    games = pd.DataFrame({
        "game_id": last.game_pk, "season": season, "game_date": last.game_date,
        "away_team": last.away_team, "home_team": last.home_team,
        "away_score": last.post_away_score, "home_score": last.post_home_score, "innings": last.inning})
    p = raw[raw.pitch_number > 0]  # 0은 공을 던지지 않은 고의사구
    pitches = pd.DataFrame({
        "game_id": p.game_pk, "at_bat": p.at_bat_number, "pitch_no": p.pitch_number, "inning": p.inning,
        "is_top": p.inning_topbot == "top", "pitcher": p.pitcher, "batter": p.batter,
        "pitch_type": p._naver_pitch_name, "speed_kmh": p.release_speed_kmh, "plate_x": p.plate_x,
        "plate_z": p.plate_z, "away_score": p.away_score, "home_score": p.home_score,
        "tracking": tracking_status(p)})
    return players, games, pitches


def copy(cur, table, df):
    """COPY로 한 번에 넣는다. 한 줄씩 INSERT하면 22만 줄에 오래 걸린다."""
    buf = io.StringIO()
    df.to_csv(buf, index=False, header=False, na_rep="\\N")
    with cur.copy(f"COPY {table} ({', '.join(df.columns)}) FROM STDIN WITH (FORMAT csv, NULL '\\N')") as cp:
        cp.write(buf.getvalue())


def load(season, conn):
    run = conn.execute("INSERT INTO etl_runs (season) VALUES (%s) RETURNING id", (season,)).fetchone()[0]
    conn.commit()  # 적재가 실패해도 실행 기록은 남긴다
    try:
        players, games, pitches = transform(extract(season), season)
        with conn.transaction(), conn.cursor() as cur:
            cur.executemany("INSERT INTO players VALUES (%s, %s) ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name",
                            players.values.tolist())
            cur.execute("DELETE FROM games WHERE season = %s", (season,))  # 투구는 CASCADE로 같이 지워진다
            copy(cur, "games", games)
            copy(cur, "pitches", pitches)
            res = {name: cur.execute(sql, {"s": season}).fetchone()[0] for name, sql in CHECKS.items()}
            for name, n in res.items():
                cur.execute("INSERT INTO quality_results VALUES (%s, %s, %s)", (run, name, n))
            cur.execute("UPDATE etl_runs SET finished_at = now(), games = %s, pitches = %s, status = %s WHERE id = %s",
                        (len(games), len(pitches), "warn" if any(res.values()) else "ok", run))
        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.execute("UPDATE etl_runs SET finished_at = now(), status = 'failed', error = %s WHERE id = %s", (str(e), run))
        conn.commit()
        raise
    return len(games), len(pitches), res


def main(seasons):
    with psycopg.connect(DSN) as conn:
        conn.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
        conn.commit()
        for s in sorted(map(int, seasons)):  # 오래된 시즌부터 넣어야 개명한 선수가 최근 이름으로 남는다
            ng, np_, res = load(s, conn)
            print(f"{s}: 경기 {ng:,} · 투구 {np_:,} 적재 · 품질 검사 { {k: v for k, v in res.items() if v} or '통과'}")


if __name__ == "__main__":
    main(sys.argv[1:] or ["2023", "2024", "2025", "2026"])
