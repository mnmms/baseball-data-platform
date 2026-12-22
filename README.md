# KBO Data Platform

KBO 정규시즌 4년(2023~2026)의 경기·투구 기록을 정리해 PostgreSQL에 저장하고, 품질을 검사하고, API로 조회하는 데이터 파이프라인.

## 결과 화면

**1. 두산 투수 구종별 평균 구속** (`GET /report?team=두산&season=2026`)

![두산 투수 구종별 평균 구속](docs/report.png)

**2. API 문서** (`GET /docs`): 브라우저에서 API를 고르고 Try it out → Execute를 누르면 결과가 나온다.

![API 문서](docs/api_docs.png)

**3. 적재와 품질 검사** (`python etl.py`)

```
2023: 경기 720 · 투구 219,839 적재 · 품질 검사 {'tracking_missing': 4299, 'tracking_error': 12}
2024: 경기 720 · 투구 223,233 적재 · 품질 검사 {'tracking_missing': 890, 'tracking_error': 34}
2025: 경기 720 · 투구 217,849 적재 · 품질 검사 {'tracking_missing': 83, 'tracking_error': 110}
2026: 경기 720 · 투구 221,530 적재 · 품질 검사 {'tracking_missing': 90, 'tracking_error': 96}
```

### 직접 보기

Docker Desktop과 Python 3.12가 필요하다.

```bash
docker compose up -d
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # macOS·Linux는 .venv/bin/pip
.venv/Scripts/python etl.py                  # 데이터 내려받기(약 70MB)·적재·품질 검사
.venv/Scripts/python -m uvicorn api:app      # 서버 실행
```

| 보고 싶은 것 | 주소 |
|---|---|
| 두산 투수 구속표 | http://127.0.0.1:8000/report |
| 2026 순위 | http://127.0.0.1:8000/standings?season=2026 |
| 품질 검사 결과 | http://127.0.0.1:8000/quality |
| API 목록과 직접 실행 | http://127.0.0.1:8000/docs |

## 구조

```
투구 기록 파일(시즌별) ─▶ etl.py: 정리 → 저장 → 품질 검사 ─▶ PostgreSQL ─▶ api.py: 순위·경기·투수 조회
```

| 테이블 | 내용 |
|---|---|
| `teams` · `players` | 팀 10개, 선수 |
| `games` | 경기 2,880개 (날짜, 팀, 최종 점수) |
| `pitches` | 투구 88만여 개 (투수, 타자, 구종, 구속, 공의 위치, 측정 상태) |
| `etl_runs` · `quality_results` | 언제 몇 건을 넣었고 어떤 검사에 걸렸는지 |

- 원본은 투구 한 줄에 경기·선수 정보가 모두 반복되는 표다. 경기·선수·투구로 나눠 중복을 없앴다.
- 시즌 하나를 한 번에 저장한다. 중간에 실패하면 저장 전으로 돌아가고, 다시 실행해도 중복되지 않는다.

## 품질 검사

| 검사 | 확인하는 것 | 결과 |
|---|---|---|
| `team_games_not_144` | 모든 팀이 144경기를 치렀는지 | 이상 없음 |
| `game_without_pitches` | 투구 기록이 빠진 경기가 있는지 | 이상 없음 |
| `score_decrease` | 경기 중에 점수가 줄어들지 않는지 | 이상 없음 |
| `tracking_missing` | 공의 궤적이 측정되지 않은 투구 | 5,362개 |
| `tracking_error` | 측정값이 말이 안 되는 투구 | 252개 |

측정 오류로 보는 기준:

- 구속이 60~170km/h를 벗어남. 2024-05-04 두산-LG전에 구속이 0으로 기록된 공이 11개 있다.
- 공이 중력을 거슬러 위로 가속함 (153개)
- 스트라이크존의 위아래가 뒤집힘
- 기록된 구속과 궤적으로 계산한 속도가 10km/h 넘게 차이 남

오류인 공은 지우지 않고 `tracking = 'error'`로 표시한 뒤 구속 계산에서만 뺀다. 원본을 남겨 두면 기준을 바꿔 다시 판단할 수 있다.

**외부 기록과 대조:** 저장한 데이터로 계산한 2026년 1~5위 팀의 승·무·패가 [언론에 보도된 최종 성적](https://www.wikitree.co.kr/articles/1165693)과 일치한다.

## API

| 경로 | 내용 |
|---|---|
| `GET /standings?season=2026` | 순위, 승·무·패, 승률 |
| `GET /games?date=2026-05-05&team=두산` | 날짜·팀별 경기 결과 |
| `GET /pitchers?team=두산&season=2026` | 투수별·구종별 투구 수, 평균·최고 구속 |
| `GET /report?team=두산&season=2026` | 위 내용을 표로 보여 주는 화면 |
| `GET /quality` | 시즌별 품질 검사 결과 |

## 테스트

```bash
.venv/Scripts/python -m pytest -q    # 12개 (데이터 적재 뒤)
```

## 데이터 출처와 한계

- 출처: [KBO Play-by-Play (v0)](https://huggingface.co/datasets/slothman3878/kbo_playbyplay), slothman3878, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). 네이버 스포츠 문자중계를 구조화한 비공식 데이터이며, 이 저장소에서 테이블을 나누고 측정 상태를 추가했다. KBO·네이버와 관계가 없다.
- 원본 데이터에는 별도의 권리와 약관이 적용될 수 있어 데이터 파일은 저장소에 올리지 않는다.
- 정규시즌만 있고 실시간 수집은 하지 않는다. 타구 속도·발사각은 없다.
