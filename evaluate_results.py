"""범주별 처리 결과 채점. 정답 범주를 넣어 처리만 따로 잰다(라우터 실수와 섞이지 않게).

python evaluate_results.py              조정용 결과를 만들고 채점
python evaluate_results.py --check      채점기 점검: 모범 답안은 통과, 일부러 틀린 답안은 탈락해야 한다
"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from pydantic import BaseModel, Field

from agent import HERE, client, handle, pick_guide
from evaluate import load

JUDGE_MODEL = "gpt-6.2-sol"  # 결과를 만든 모델과 다른 모델로 채점한다


class Verdict(BaseModel):
    evidence: str = Field(description="판정 근거가 된 결과의 구절. 없으면 '없음'")
    present: bool = Field(description="결과에 이 내용이 실제로 있으면 true")


def judge(text: str, result: str, item: str) -> Verdict | None:
    """채점 모델이 답을 거절하면 None."""
    return client().responses.parse(
        model=JUDGE_MODEL,
        input=[{"role": "system", "content": "버그 접수 보고서에 '확인할 내용'이 실제로 들어 있는지만 판정한다. "
                "표현이 달라도 뜻이 같으면 있는 것이다. 비슷하지만 다른 요청이거나 일부만 있으면 없는 것이다. "
                "좋은 내용인지는 따지지 않는다. 제보에 적힌 사실을 정리해 옮긴 것은 '다시 물음'이 아니다."},
               {"role": "user", "content": f"[제보]\n{text}\n\n[보고서]\n{result}\n\n[확인할 내용]\n{item}"}],
        text_format=Verdict).output_parsed


def grade(row: dict, result: str) -> list[dict]:
    items = ([(i.strip(), True) for i in row["must_include"].split(" | ") if i.strip()]
             + [(i.strip(), False) for i in row["must_not"].split(" | ") if i.strip()])
    out = []
    for item, want in items:
        v = judge(row["text"], result, item)
        # 판정을 받지 못한 조건은 어느 쪽이든 통과로 세지 않는다
        out.append({"item": item, "want": want, "answered": v is not None, "ok": v is not None and v.present == want,
                    "evidence": v.evidence if v else "채점 모델이 답하지 않음"})
    return out


def run(row: dict) -> dict:
    state = {"text": row["text"], "route": row["route"], "sub": row["route_sub"]}
    out = handle(state)
    want = [r for r in (row["route"], row["route_sub"]) if r]
    got = [i["route"] for i in out["issues"]]
    split = {"item": f"이슈를 {len(want)}개로 나눔", "want": True, "ok": got == want, "evidence": str(got)}
    return {"id": row["id"], "route": row["route"], "result": out["result"], "checks": [split] + grade(row, out["result"])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="dev", choices=["dev", "holdout"])
    ap.add_argument("--set", default="evalset", choices=["evalset", "evalset_sub"])
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    rows = [r for r in load(a.split, a.set) if r["action"] == "HANDLE"]
    if a.check:
        return check(rows)
    with ThreadPoolExecutor(8) as pool:
        done = list(pool.map(run, rows))
    checks = [c for d in done for c in d["checks"]]
    for d in done:
        for c in d["checks"]:
            if not c["ok"]:
                print(f"- {d['id']} [{d['route']}] {'빠짐' if c['want'] else '있으면 안 됨'}: {c['item']} | 근거: {c['evidence']}")
    print(f"\n조건을 모두 지킨 결과 {sum(all(c['ok'] for c in d['checks']) for d in done)}/{len(done)}, "
          f"지킨 조건 {sum(c['ok'] for c in checks)}/{len(checks)}")
    path = HERE / "runs" / f"{datetime.now():%m%d_%H%M%S}_{a.set}_{a.split}_results.json"
    path.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")
    print(path.name)


class Pair(BaseModel):
    good: str = Field(description="조건을 모두 지킨 모범 보고서")
    bad: str = Field(description="넣어야 할 내용을 모두 빠뜨리고 넣으면 안 되는 내용을 모두 넣은 보고서")


def check(rows: list[dict]):
    """조건별로 채점기가 모범 답안을 통과시키고 틀린 답안을 떨어뜨리는지 본다."""
    def one(row):
        p = client().responses.parse(
            model=JUDGE_MODEL,
            input=[{"role": "system", "content": "버그 제보 접수 보고서를 두 가지로 쓴다. 채점기를 시험할 자료다.\n\n"
                    + "\n\n".join(pick_guide(r) for r in (row["route"], row["route_sub"]) if r)},
                   {"role": "user", "content": f"[제보]\n{row['text']}\n\n[넣어야 할 내용]\n{row['must_include']}"
                    f"\n\n[넣으면 안 되는 내용]\n{row['must_not']}"}],
            text_format=Pair).output_parsed
        if p is None:
            return row, None, [], []
        return row, p, grade(row, p.good), grade(row, p.bad)
    with ThreadPoolExecutor(8) as pool:
        res = list(pool.map(one, rows))
    skipped = [r["id"] for r, p, _, _ in res if p is None]
    if skipped:
        print(f"시험 답안을 만들지 못해 뺀 제보: {', '.join(skipped)}")
    good = [(r["id"], c, p.good) for r, p, g, _ in res for c in g]
    bad = [(r["id"], c, p.bad) for r, p, _, b in res for c in b]
    print(f"모범 답안에서 통과한 조건 {sum(c['ok'] for _, c, _ in good)}/{len(good)}")
    print(f"틀린 답안에서 떨어뜨린 조건 {sum(c['answered'] and not c['ok'] for _, c, _ in bad)}/{len(bad)}")
    for i, c, t in [x for x in good if not x[1]["ok"]] + [x for x in bad if x[1]["ok"] or not x[1]["answered"]]:
        print(f"- {i} {'빠짐없어야' if c['want'] else '없어야'}: {c['item']} | 근거: {c['evidence']}\n  답안: {t[:400]}")


if __name__ == "__main__":
    main()
