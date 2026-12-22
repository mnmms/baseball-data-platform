-- 경기(gameinfo)와 플레이(plays)를 나눠 저장한다. 경기 1 : 플레이 N.
CREATE TABLE IF NOT EXISTS games (
    gid         text PRIMARY KEY,              -- Retrosheet 경기 ID (홈팀 + 날짜 + 더블헤더 번호)
    season      int  NOT NULL,
    game_date   date NOT NULL,
    gametype    text NOT NULL,                 -- regular, wildcard, worldseries ...
    site        text,
    vis_team    text NOT NULL,
    home_team   text NOT NULL,
    vis_runs    int,                           -- 경기 정보 파일의 최종 점수 (플레이 합계와 대조용)
    home_runs   int,
    innings     int,                           -- 실제 진행 이닝 (플레이 기록 기준)
    attendance  int,
    minutes     int
);
CREATE INDEX IF NOT EXISTS games_date ON games (game_date);
CREATE INDEX IF NOT EXISTS games_home ON games (home_team, season);
CREATE INDEX IF NOT EXISTS games_vis  ON games (vis_team, season);

CREATE TABLE IF NOT EXISTS plays (
    gid        text REFERENCES games ON DELETE CASCADE,
    seq        int,                            -- 경기 안의 플레이 순서
    inning     int      NOT NULL,
    top_bot    smallint NOT NULL CHECK (top_bot IN (0, 1)),  -- 0 초(원정 공격), 1 말(홈 공격)
    outs_pre   smallint NOT NULL,
    outs_post  smallint,
    bases_pre  smallint NOT NULL CHECK (bases_pre BETWEEN 0 AND 7),  -- 1루=1, 2루=2, 3루=4 비트
    score_v    int      NOT NULL,              -- 플레이 직전 점수
    score_h    int      NOT NULL,
    runs       smallint NOT NULL,              -- 이 플레이로 난 점수
    batter     text,
    pitcher    text,
    event      text,
    pa         boolean,
    hr         boolean,
    k          boolean,
    walk       boolean,
    PRIMARY KEY (gid, seq)
);
CREATE INDEX IF NOT EXISTS plays_batter  ON plays (batter);
CREATE INDEX IF NOT EXISTS plays_pitcher ON plays (pitcher);

-- 선수 이름. 여러 시즌에 걸쳐 같은 ID라 시즌마다 덮어쓴다(upsert).
CREATE TABLE IF NOT EXISTS players (
    id    text PRIMARY KEY,
    first text,
    last  text
);

-- 파이프라인 실행 기록과 품질 검사 결과. 언제 무엇을 몇 건 넣었고 어떤 검사가 걸렸는지 남긴다.
CREATE TABLE IF NOT EXISTS etl_runs (
    id          serial PRIMARY KEY,
    season      int NOT NULL,
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    games       int,
    plays       int,
    status      text NOT NULL DEFAULT 'running',   -- running, ok, warn, failed
    error       text
);
CREATE TABLE IF NOT EXISTS quality_results (
    run_id     int REFERENCES etl_runs ON DELETE CASCADE,
    check_name text NOT NULL,
    failed     bigint NOT NULL,
    passed     boolean NOT NULL,
    PRIMARY KEY (run_id, check_name)
);

-- 자연어 질문(/ask)이 만든 SQL은 이 계정으로만 돌린다. 경기·플레이 조회만 되고 쓰기·관리 테이블은 못 건드린다.
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'reader') THEN
        CREATE ROLE reader LOGIN PASSWORD 'reader';  -- 로컬 개발용
    END IF;
END $$;
GRANT SELECT ON games, plays, players TO reader;
