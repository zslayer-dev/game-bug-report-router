"""라우터 채점. 기본은 조정용(dev)이고, holdout은 마지막에 --split holdout으로 한 번만 잰다.

python evaluate.py rule llm decision --note "첫 측정"
"""
import argparse
import csv
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pandas as pd
from sklearn.metrics import confusion_matrix, f1_score

from agent import ROUTERS, ROUTES, THRESHOLDS, decide_action

HERE = Path(__file__).parent


def load(split: str, name: str = "evalset") -> list[dict]:
    with open(HERE / "data" / f"{name}.csv", encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(f) if r["split"] == split]


def classify_all(router: str, rows: list[dict]) -> pd.DataFrame:
    def one(row):
        t = time.perf_counter()
        out = ROUTERS[router]({"text": row["text"]})
        return {"id": row["id"], "kind": row["kind"], "text": row["text"],
                "route": row["route"], "alt": row["route_alt"], "sub": row.get("route_sub", ""),
                "action": row["action"], "p_route": out["route"], "p_sub": out["sub"],
                "undecided": out.get("undecided", False), "p_alt": out.get("alt", ""), "conf": out["confidence"], "reason": out["reason"], "sec": time.perf_counter() - t}
    with ThreadPoolExecutor(8) as pool:
        df = pd.DataFrame(pool.map(one, rows))
    # 넘기는 것이 정답인 애매한 제보는 두 후보 중 어느 쪽을 골라도 분류는 맞은 것으로 본다
    df["gold"] = df["route"].where(df["p_route"] != df["alt"], df["alt"])
    return df


def with_threshold(df: pd.DataFrame, limit: float) -> pd.DataFrame:
    return df.assign(p_action=[decide_action(r, u, c, limit)[0]
                               for r, u, c in zip(df["p_route"], df["undecided"], df["conf"])])


def score(df: pd.DataFrame) -> dict:
    todo = df["action"] == "HANDOFF"
    sent = df["p_action"] == "HANDOFF"
    bug = df["action"] == "HANDLE"
    present = [r for r in ROUTES if r in set(df["gold"]) | set(df["p_route"])]
    return {
        "정확도": (df["gold"] == df["p_route"]).mean(),
        "macro F1": f1_score(df["gold"], df["p_route"], labels=present, average="macro", zero_division=0),
        "처리/넘김 정확도": (todo == sent).mean(),
        "넘겨야 할 것 중 넘김": f"{(todo & sent).sum()}/{todo.sum()}",
        "처리할 것을 넘김": f"{(~todo & sent).sum()}/{bug.sum()}",
        "부 증상 정확도": (df["sub"] == df["p_sub"])[bug].mean(),
        "건당 초(중앙값)": df["sec"].median(),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("routers", nargs="+", choices=list(ROUTERS))
    ap.add_argument("--split", default="dev", choices=["dev", "holdout"])
    ap.add_argument("--set", default="evalset", choices=["evalset", "evalset_sub", "evalset_real"],
                    help="evalset_real은 접수 화면의 분류 현황에서 내려받아 data 폴더에 둔 파일")
    ap.add_argument("--note", default="")
    a = ap.parse_args()
    rows = load(a.split, a.set)
    pd.set_option("display.width", 200, "display.max_columns", 30, "display.unicode.east_asian_width", True)
    summary = {}
    for name in a.routers:
        df = with_threshold(classify_all(name, rows), THRESHOLDS[name])
        summary[name] = score(df)
        print(f"\n===== {name} ({a.set} {a.split} {len(df)}건, 기준 {THRESHOLDS[name]})")
        print("혼동 행렬 (행: 정답, 열: 예측)")
        print(pd.DataFrame(confusion_matrix(df["gold"], df["p_route"], labels=ROUTES), ROUTES, ROUTES).to_string())
        wrong = df[(df["gold"] != df["p_route"]) | (df["action"] != df["p_action"])
                   | ((df["action"] == "HANDLE") & (df["sub"] != df["p_sub"]))]
        for _, r in wrong.iterrows():
            print(f"- {r['id']} [{r['kind']}] 정답 {r['route']}/{r['alt'] or r['sub'] or '-'}/{r['action']}"
                  f" -> {r['p_route']}/{r['p_sub'] or '-'}/{r['p_action']} 확신도 {r['conf']:.2f} | {r['reason']}")
        print("\n기준값별 결과")
        print(pd.DataFrame([{"기준": t, **{k: v for k, v in score(with_threshold(df, t)).items() if "넘" in k}}
                            for t in (0, .3, .5, .6, .7, .8, .9, .95)]).round(3).to_string(index=False))
        out = HERE / "runs" / f"{datetime.now():%m%d_%H%M%S_%f}_{a.set}_{a.split}_{name}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps({"note": a.note, "threshold": THRESHOLDS[name], "score": summary[name],
                                   "rows": df.to_dict("records")}, ensure_ascii=False, indent=1, default=str),
                       encoding="utf-8")
    print("\n===== 요약")
    print(pd.DataFrame(summary).T.to_string(float_format=lambda x: f"{x:.3f}"))


if __name__ == "__main__":
    main()
