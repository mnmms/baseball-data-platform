# Baseball Data Platform

MLB 경기·플레이 기록을 수집해 PostgreSQL에 적재하고, 품질 검사 · 조회 API · 경기 중 승리 확률 모델 · 자연어 질문(Text-to-SQL)을 제공하는 스포츠 데이터 파이프라인.

## 결과 화면

**1. 경기 중 승리 확률 그래프** (`GET /games/{gid}/chart`, 2025 월드시리즈 7차전)

플레이마다 모델이 계산한 홈팀(TOR) 승리 확률이다. 빨간 점은 확률을 가장 크게 바꾼 플레이 3개이고, 모두 실제 승부처와 일치한다. 9회초 동점 홈런, 11회초 결승 홈런, 11회말 경기를 끝낸 병살타다.

![2025 월드시리즈 7차전 승리 확률](docs/winprob_ws7.png)

**2. API 문서와 실행 화면** (`/docs`, FastAPI 자동 생성)

브라우저에서 API를 고르고 Try it out → Execute를 누르면 결과 JSON이 나온다. 아래는 같은 경기의 플레이별 승리 확률(`wp`)과, 확률을 가장 크게 바꾼 플레이(`biggest_swings`) 응답이다.

<img src="docs/api_docs.png" width="49%"> <img src="docs/api_winprob.png" width="49%">

**3. 적재·품질 검사 실행 결과** (`python etl.py 2024 2025`)

```
2024: 경기 2,473 · 플레이 192,384 적재 (실행 #7) · 품질 검사 {'team_games_not_162': 2}
2025: 경기 2,478 · 플레이 193,117 적재 (실행 #8) · 품질 검사 통과
```

2024 경고 2건은 데이터 오류가 아니다. 클리블랜드와 휴스턴의 시즌 최종전이 우천 취소된 실제 결과다(아래 품질 검사 참고).

### 직접 보기

Docker Desktop과 Python 3.12가 필요하다. 아래 순서로 실행한 뒤 브라우저에서 주소를 연다.

```bash
docker compose up -d
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # macOS·Linux는 .venv/bin/pip
python etl.py 2024 2025        # 데이터 내려받기·적재·품질 검사 (약 1분)
python winprob.py              # 승리 확률 모델 학습
uvicorn api:app                # 서버 실행
```

| 보고 싶은 것 | 주소 |
|---|---|
| API 목록과 직접 실행 | http://127.0.0.1:8000/docs |
| 승리 확률 그래프 | http://127.0.0.1:8000/games/TOR202511010/chart |
| 2025 순위 | http://127.0.0.1:8000/standings?season=2025 |
| 품질 검사 결과 | http://127.0.0.1:8000/quality |

경기 ID(gid)는 `/games?date=2025-10-01`로 날짜별 경기를 조회해 얻는다.

```
Retrosheet 시즌 CSV ──▶ etl.py (추출·변환·COPY 적재, 시즌 단위 트랜잭션)
                          │      └▶ 품질 검사 5종 → etl_runs · quality_results
                          ▼
                     PostgreSQL (games 1 : N plays, 읽기 전용 계정 reader)
                          │
          winprob.py (학습 2024 → 검증 2025)      api.py (FastAPI)
                          └──────── model.joblib ──▶ /standings /games /games/{gid}/winprob /chart /quality /ask
```

## 데이터

| 시즌 | 경기 | 플레이 | 품질 검사 |
|---|---|---|---|
| 2024 | 2,473 | 192,384 | 경고 1 (아래) |
| 2025 | 2,478 | 193,117 | 통과 |

- 출처: [Retrosheet](https://www.retrosheet.org) 시즌 CSV (경기 정보 `gameinfo` + 플레이 기록 `plays`). robots.txt가 허용하는 다운로드 경로만 쓴다.
- KBO 공식 기록 사이트는 robots.txt와 공지로 사전 승인 없는 자동 수집을 금지해 쓰지 않았다. 같은 스키마로 KBO 데이터(제휴·공식 제공)를 넣을 수 있게 팀·선수 코드를 문자열로 둔다.

## 수집·적재 (`etl.py`)

- 시즌 zip은 한 번만 받아 `data/`에 둔다.
- 플레이 순서(`seq`), 주자 상태 비트(`bases_pre`: 1루 1 · 2루 2 · 3루 4)를 만들어 넣는다.
- 19만 줄은 줄마다 INSERT하지 않고 `COPY`로 한 번에 넣는다. 두 시즌 적재와 검사에 약 40초가 걸린다.
- 시즌 하나는 트랜잭션 하나로 처리한다. 기존 시즌 데이터를 지우고 다시 넣어서, 여러 번 돌려도 결과가 같다.
- 실패해도 `etl_runs`에 실행 기록과 오류를 남긴다.

## 품질 검사

| 검사 | 확인하는 것 |
|---|---|
| `final_score_mismatch` | 경기 정보 파일의 최종 점수 = 플레이 기록 점수 합계 (두 출처 대조) |
| `score_decrease` | 같은 경기에서 점수가 앞 플레이보다 줄지 않는지 (윈도 함수 `LAG`) |
| `outs_out_of_range` | 플레이 시작 아웃 카운트가 0~2인지 |
| `game_without_plays` | 플레이 기록 없는 경기 |
| `team_games_not_162` | 정규시즌 팀별 경기 수 |

검사가 실제로 잡은 것:

- **아웃 카운트 3인 플레이 1건 (2025):** 교체를 표시하는 `NP`(no play) 줄이었다. 원본에 이런 줄이 1,264개 있어서, 수집 단계에서 빼도록 고쳤다.
- **팀 경기 수 161 (2024 CLE · HOU):** 9/29 시즌 최종전이 우천 취소되고 재편성되지 않은 실제 결과라 오류가 아니다. 경고로 남긴다.
- **이닝 수 (검사 밖에서 발견):** 경기 정보의 `innings`가 실제 진행 이닝이 아니라 예정 이닝(9)이었다. 2025 월드시리즈 7차전(11회)으로 확인하고, 플레이 기록 기준으로 계산하게 바꿨다.

## 승리 확률 모델 (`winprob.py`)

- 입력은 플레이 직전 상황(이닝 · 초/말 · 아웃 · 주자 · 홈−원정 점수 차)이고, 결과는 홈팀 승리 여부다.
- `HistGradientBoostingClassifier`로 학습한다. 점수 차가 커질수록 확률이 오르도록 단조 제약을 건다.
- 학습은 2024 정규시즌, 검증은 2025 정규시즌(시즌을 넘는 일반화)이다. 비교 기준은 점수 차만 보는 로지스틱 회귀다.

| | Brier ↓ | LogLoss ↓ |
|---|---|---|
| 점수 차만 (기준선) | 0.1608 | 0.4806 |
| 모델 | **0.1563** | **0.4655** |

구간별로 보면 예측 확률과 실제 홈 승률이 0~10% 구간에서 0.035 대 0.036, 90~100% 구간에서 0.962 대 0.969로 거의 같다. 다만 30~50% 구간은 실제보다 3~4%p 낮게 예측한다.

플레이마다 바뀐 확률(WPA)도 계산한다. 2025 월드시리즈 7차전(LAN 5:4 TOR, 11회)에서 확률을 가장 크게 바꾼 플레이 3개는 다음과 같았다.
- 9회초 로하스의 동점 홈런: −33%p
- 11회초 스미스의 결승 홈런: −36%p
- 11회말 커크의 병살타: −37%p

## API (`api.py`)

| 경로 | 내용 |
|---|---|
| `GET /standings?season=2025` | 승·패·승률·득실차·순위 (집계 + `rank()` 윈도 함수) |
| `GET /games?date=2025-11-01&team=LAN` | 날짜·팀별 경기 |
| `GET /games/{gid}/winprob` | 플레이별 홈 승리 확률, 확률을 가장 크게 바꾼 플레이 3개 |
| `GET /games/{gid}/chart` | 승리 확률 흐름 그래프 (SVG) |
| `GET /quality` | 시즌별 마지막 적재와 품질 검사 결과 |
| `POST /ask` | 자연어 질문을 LLM이 SQL로 바꿔 실행 |

`/ask` 안전장치 (LLM이 만든 SQL을 믿지 않는다):
1. 한 문장짜리 `SELECT`/`WITH`만 받고, 쓰기·관리 키워드는 거른다.
2. `games`·`plays` 조회 권한만 있는 읽기 전용 계정 `reader`로 실행한다. 거름망을 통과해도 관리 테이블은 읽을 수 없다(테스트로 확인).
3. 읽기 전용 트랜잭션, 3초 제한, 최대 100줄로 실행한다.

**인덱스:** 타자 한 명의 시즌 기록 조회가 순차 스캔이면 16.1ms, `plays(batter)` 인덱스를 쓰면 2.6ms다(`EXPLAIN ANALYZE`).

## 테스트

```bash
pytest -q    # 11개 (DB 적재·모델 학습 뒤)
```

`/ask`는 환경 변수 `OPENAI_API_KEY`가 필요하다. 나머지 API는 키 없이 돈다.

## 한계

- 승리 확률은 경기 상황만 본다. 팀 전력·선발 투수·구장은 넣지 않았다.
- '실시간'은 저장된 플레이를 순서대로 다시 계산하는 방식이다. 실시간 중계 피드 연동은 없다.
- 트래킹 데이터(투구·타구 궤적)는 없다. Retrosheet는 플레이 결과 기록이다.

---

The information used here was obtained free of charge from and is copyrighted by Retrosheet. Interested parties may contact Retrosheet at "www.retrosheet.org".
