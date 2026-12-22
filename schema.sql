-- 팀, 선수, 경기, 투구를 나눠 저장한다. 경기 1 : 투구 N.
CREATE TABLE IF NOT EXISTS teams (
    code text PRIMARY KEY,          -- 원본 팀 코드 (OB = 두산)
    name text NOT NULL UNIQUE
);
INSERT INTO teams VALUES ('OB','두산'), ('LG','LG'), ('WO','키움'), ('SK','SSG'), ('KT','KT'),
                         ('HT','KIA'), ('SS','삼성'), ('LT','롯데'), ('HH','한화'), ('NC','NC')
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS players (
    id   text PRIMARY KEY,
    name text                       -- 개명한 선수는 가장 최근 이름
);

CREATE TABLE IF NOT EXISTS games (
    game_id    text PRIMARY KEY,
    season     int  NOT NULL,
    game_date  date NOT NULL,
    away_team  text NOT NULL REFERENCES teams,
    home_team  text NOT NULL REFERENCES teams,
    away_score int  NOT NULL,       -- 최종 점수
    home_score int  NOT NULL,
    innings    int  NOT NULL
);
CREATE INDEX IF NOT EXISTS games_season ON games (season, game_date);

CREATE TABLE IF NOT EXISTS pitches (
    game_id    text REFERENCES games ON DELETE CASCADE,
    at_bat     int,                 -- 경기 안의 타석 순서
    pitch_no   int,                 -- 타석 안의 투구 순서
    inning     int  NOT NULL,
    is_top     boolean NOT NULL,    -- 초(원정 공격)면 true, 말(홈 공격)이면 false
    pitcher    text NOT NULL REFERENCES players,
    batter     text NOT NULL REFERENCES players,
    pitch_type text,                -- 직구, 슬라이더 ...
    speed_kmh  real,
    plate_x    real,                -- 홈플레이트를 지날 때 좌우 위치(피트)
    plate_z    real,                -- 홈플레이트를 지날 때 높이(피트)
    away_score int  NOT NULL,       -- 투구 직전 점수
    home_score int  NOT NULL,
    tracking   text NOT NULL CHECK (tracking IN ('ok', 'missing', 'error')),  -- 측정값 상태
    PRIMARY KEY (game_id, at_bat, pitch_no)
);
CREATE INDEX IF NOT EXISTS pitches_pitcher ON pitches (pitcher);

-- 적재 기록과 품질 검사 결과
CREATE TABLE IF NOT EXISTS etl_runs (
    id          serial PRIMARY KEY,
    season      int NOT NULL,
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    games       int,
    pitches     int,
    status      text NOT NULL DEFAULT 'running',   -- running, ok, warn, failed
    error       text
);
CREATE TABLE IF NOT EXISTS quality_results (
    run_id     int REFERENCES etl_runs ON DELETE CASCADE,
    check_name text NOT NULL,
    failed     bigint NOT NULL,
    PRIMARY KEY (run_id, check_name)
);
