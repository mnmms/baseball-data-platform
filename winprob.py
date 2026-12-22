"""경기 상황(이닝·초말·아웃·주자·점수 차) → 홈팀 승리 확률 모델.

사용: python winprob.py        2024시즌으로 학습, 2025시즌으로 검증, model.joblib 저장
"""
import os

import joblib
import numpy as np
import pandas as pd
import psycopg
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss

DSN = os.environ.get("DATABASE_URL", "postgresql://baseball:baseball@127.0.0.1:5433/baseball")
MODEL = os.path.join(os.path.dirname(__file__), "model.joblib")
FEATURES = ["inning", "top_bot", "outs", "on1", "on2", "on3", "diff"]

SQL = """
SELECT p.gid, p.seq, p.inning, p.top_bot, p.outs_pre, p.bases_pre, p.score_h - p.score_v AS diff,
       (g.home_runs > g.vis_runs)::int AS home_win
FROM plays p JOIN games g USING (gid)
WHERE g.season = %s AND g.gametype = 'regular' AND p.outs_pre BETWEEN 0 AND 2
ORDER BY p.gid, p.seq"""


def features(df):
    """DB 열 → 모델 입력. 연장은 10회로 묶고 점수 차는 ±10에서 자른다(그 밖은 표본이 거의 없다)."""
    return pd.DataFrame({
        "inning": df.inning.clip(upper=10), "top_bot": df.top_bot, "outs": df.outs_pre,
        "on1": df.bases_pre & 1 > 0, "on2": df.bases_pre & 2 > 0, "on3": df.bases_pre & 4 > 0,
        "diff": df["diff"].clip(-10, 10),
    }).astype(int)


def season(conn, s):
    with conn.cursor() as cur:
        cur.execute(SQL, (s,))
        return pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])


def calibration(y, p, bins=10):
    """예측 확률 구간별 실제 홈 승률. 두 값이 비슷할수록 확률을 믿을 수 있다."""
    df = pd.DataFrame({"y": y, "p": p, "bin": np.minimum((p * bins).astype(int), bins - 1)})
    return df.groupby("bin").agg(예측=("p", "mean"), 실제=("y", "mean"), 건수=("y", "size")).round(3)


def train(train_season=2024, test_season=2025):
    with psycopg.connect(DSN) as conn:
        tr, te = season(conn, train_season), season(conn, test_season)
    xtr, xte = features(tr), features(te)
    # 비교 기준: 점수 차만 보는 로지스틱 회귀
    base = LogisticRegression().fit(xtr[["diff"]], tr.home_win)
    # 이닝이 갈수록 같은 점수 차의 무게가 커지는 상호작용을 잡도록 트리 부스팅 + 점수 차에 단조 증가 제약
    model = HistGradientBoostingClassifier(max_iter=300, learning_rate=0.05,
                                           monotonic_cst=[0, 0, 0, 0, 0, 0, 1], random_state=0).fit(xtr, tr.home_win)
    pb, pm = base.predict_proba(xte[["diff"]])[:, 1], model.predict_proba(xte)[:, 1]
    report = {
        "학습": f"{train_season} 정규시즌 {len(tr):,}플레이", "검증": f"{test_season} 정규시즌 {len(te):,}플레이",
        "Brier(점수 차만)": round(brier_score_loss(te.home_win, pb), 4),
        "Brier(모델)": round(brier_score_loss(te.home_win, pm), 4),
        "LogLoss(점수 차만)": round(log_loss(te.home_win, pb), 4),
        "LogLoss(모델)": round(log_loss(te.home_win, pm), 4),
    }
    joblib.dump(model, MODEL)
    return report, calibration(te.home_win.values, pm)


_model = None


def predict(df):
    """플레이 행들(inning, top_bot, outs_pre, bases_pre, diff) → 홈 승리 확률 배열."""
    global _model
    _model = _model or joblib.load(MODEL)
    return _model.predict_proba(features(df))[:, 1]


if __name__ == "__main__":
    rep, cal = train()
    for k, v in rep.items():
        print(f"{k}: {v}")
    print(cal.to_string())
