"""QA가 확인하거나 고친 분류를 모아, AI가 실제 제보에서 얼마나 맞았는지 세고 평가셋 형식으로 내보낸다."""
import csv
import io
from collections import Counter

from agent import LABELS

NO_ANSWER = "처리 모델이 답하지 않음"  # agent.handle이 이슈를 만들지 못했을 때의 넘긴 이유
COLUMNS = ["id", "text", "route", "route_alt", "route_sub", "action", "kind", "must_include", "must_not", "split", "note"]


def status(out: dict) -> str:
    """right: 맞음, fixed: 틀려서 고침, decided: AI가 넘긴 것을 QA가 정함, 빈 글자: 아직 확인하지 않음"""
    if "original" not in out:
        return "right" if out.get("confirmed") else ""
    first = out["original"]
    # 애매해서 넘긴 제보는 플레이어에게 물어보고 정했을 수 있다. 글만 본 AI가 틀렸다고 할 수 없다
    return "decided" if first["action"] == "HANDOFF" and first["route"] != "OTHER" else "fixed"


def can_confirm(out: dict) -> bool:
    return "original" not in out and out.get("handoff_reason") != NO_ANSWER


def name(out: dict) -> str:
    if out.get("alt"):
        return " 또는 ".join(sorted(LABELS[r] for r in (out["route"], out["alt"])))
    return " + ".join(LABELS[r] for r in (out["route"], out.get("sub")) if r)


def summary(records: list[dict]) -> list[dict]:
    """분류 방식마다 따로 센다. 방식이 다르면 정확도도 다르다."""
    rows = []
    for router in dict.fromkeys(r["router"] for r in records):
        outs = [r["out"] for r in records if r["router"] == router]
        n = Counter(status(o) for o in outs)
        pairs = Counter((name(o["original"]), name(o)) for o in outs if status(o) == "fixed")
        rows.append({"router": router, "total": len(outs), "right": n["right"], "fixed": n["fixed"],
                     "decided": n["decided"], "waiting": n[""],
                     "pairs": [{"ai": a, "qa": q, "count": c} for (a, q), c in pairs.most_common()]})
    return rows


def _cell(text: str) -> str:
    """엑셀이 제보 글을 수식으로 실행하지 않게 한다."""
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def to_csv(records: list[dict]) -> str:
    """맞은 것과 고친 것을 모두 넣는다. 틀린 것만 모으면 점수가 실제보다 낮게 나온다."""
    f = io.StringIO()
    w = csv.DictWriter(f, COLUMNS, restval="")
    w.writeheader()
    for r in records:
        out, s = r["out"], status(r["out"])
        if s not in ("right", "fixed"):
            continue
        kind = "not_bug" if out["route"] == "OTHER" else "ambiguous" if out["action"] == "HANDOFF" else "mixed" if out.get("sub") else "clear"
        note = "QA가 확인함" if s == "right" else f"QA가 고침. AI의 분류: {name(out['original'])}"
        w.writerow({"id": f"R{r['no']:02}", "text": _cell(out["text"]), "route": out["route"], "route_alt": out.get("alt", ""),
                    "route_sub": out.get("sub", ""), "action": out["action"], "kind": kind, "split": "dev", "note": note})
    return f.getvalue()
