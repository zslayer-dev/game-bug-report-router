"""분류 현황 시험. 임시 폴더의 DB만 쓰고 AI 대신 가짜 함수를 쓴다. 실행: python test_review.py"""
import csv
import io
import os
import tempfile
from pathlib import Path

TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["REPORTS_DB"] = str(Path(TMP.name) / "t.db")

from fastapi.testclient import TestClient  # noqa: E402

import agent  # noqa: E402
import app  # noqa: E402
from review import COLUMNS, NO_ANSWER  # noqa: E402

c = TestClient(app.app, base_url="http://127.0.0.1", headers={"x-app": "bug-intake"})
agent.make_issue = lambda t, r, o: {"route": r, "title": r, "severity": "S2", "guide": "g", "body": "b"}


def new(route="PERFORMANCE", sub="", alt="", action="HANDLE", why="", router="llm", text="멈춰요") -> int:
    issues = [agent.make_issue(text, r, "") for r in (route, sub) if r] if action == "HANDLE" else []
    return app._insert(router, {"text": text, "action": action, "route": route, "sub": sub, "alt": alt, "confidence": .9,
                                "reason": "r", "handoff_reason": why, "issues": issues})["no"]


def confirm(no, method="POST", **headers):
    return c.request(method, f"/api/reports/{no}/confirm", headers=headers)


def fix(no, *routes):
    return c.post(f"/api/reports/{no}/route", json={"routes": list(routes)}).json()


def clear():
    for r in c.get("/api/state").json()["reports"]:
        c.delete(f"/api/reports/{r['no']}")


def rows():
    return list(csv.DictReader(io.StringIO(c.get("/api/review.csv").content.decode("utf-8-sig"))))


def test_counts_by_router():
    clear()
    confirm(new())
    fix(new(), "CRASH")
    fix(new(), "CRASH")
    fix(new("OTHER", action="HANDOFF"), "CRASH", "PRESENTATION")  # 버그인데 버그가 아니라고 함: AI의 실수
    fix(new("CRASH", alt="PERFORMANCE", action="HANDOFF"), "CRASH")  # 애매해서 넘긴 것: 실수가 아님
    new()
    confirm(new(router="rule"))
    llm, rule = c.get("/api/review").json()
    assert (llm["total"], llm["right"], llm["fixed"], llm["decided"], llm["waiting"]) == (6, 1, 3, 1, 1)
    assert llm["pairs"] == [{"ai": "성능", "qa": "크래시", "count": 2}, {"ai": "그 밖", "qa": "크래시 + 표현", "count": 1}]
    assert (rule["router"], rule["right"], rule["pairs"]) == ("rule", 1, [])


def test_should_have_been_handed_off():
    """AI가 애매한 제보를 멋대로 처리했거나 버그가 아니라고 한 경우도 실수로 센다."""
    clear()
    unsure = {"routes": ["PERFORMANCE", "CRASH"], "unsure": True}
    for no in (new("PRESENTATION"), new("OTHER", action="HANDOFF")):
        r = c.post(f"/api/reports/{no}/route", json=unsure).json()
        assert (r["route"], r["alt"], r["issues"], r["review"]) == ("크래시", "성능", [], "fixed") and "정할 수 없다고" in r["handoff"]
    same = c.post(f"/api/reports/{new('PERFORMANCE', alt='CRASH', action='HANDOFF')}/route", json=unsure).json()
    assert same["original"] is None and same["route"] == "성능"  # 후보의 순서만 다르면 처음 분류와 같다
    assert c.post(f"/api/reports/{no}/route", json={"routes": ["CRASH"], "unsure": True}).status_code == 422
    assert {p["qa"] for p in c.get("/api/review").json()[0]["pairs"]} == {"성능 또는 크래시"}
    assert [(r["route"], r["route_alt"], r["action"], r["kind"]) for r in rows()] == [("CRASH", "PERFORMANCE", "HANDOFF", "ambiguous")] * 2


def test_confirm_and_fix_do_not_mix():
    clear()
    no = new()
    assert confirm(no).json()["review"] == "right" and confirm(no, "DELETE").json()["review"] == ""
    confirm(no)
    assert fix(no, "CRASH")["review"] == "fixed" and confirm(no).status_code == 409
    assert c.delete(f"/api/reports/{no}/route").json()["review"] == ""  # 되돌리면 다시 확인해야 한다
    assert confirm(new("CRASH", action="HANDOFF", why=NO_ANSWER)).status_code == 409
    assert confirm(no, **{"x-app": ""}).status_code == 403 and confirm(99999).status_code == 404


def test_csv_matches_evalset():
    clear()
    confirm(new("CRASH", alt="PERFORMANCE", action="HANDOFF", text='=1+1, "따옴표"\n둘째 줄'))
    confirm(new("OTHER", action="HANDOFF"))
    fix(new(), "PERFORMANCE", "PRESENTATION")
    fix(new("CRASH", alt="PERFORMANCE", action="HANDOFF"), "CRASH")  # 빠진다
    new()  # 빠진다
    got = rows()
    with open(app.HERE / "data" / "evalset.csv", encoding="utf-8-sig") as f:
        assert next(csv.reader(f)) == COLUMNS == list(got[0])
    assert [(r["route"], r["route_alt"], r["route_sub"], r["action"], r["kind"]) for r in got] == [
        ("CRASH", "PERFORMANCE", "", "HANDOFF", "ambiguous"), ("OTHER", "", "", "HANDOFF", "not_bug"),
        ("PERFORMANCE", "", "PRESENTATION", "HANDLE", "mixed")]
    assert got[0]["text"] == '\'=1+1, "따옴표"\n둘째 줄' and "AI의 분류: 성능" in got[2]["note"]


def test_reason_text_matches_agent():
    make, agent.make_issue = agent.make_issue, lambda *a: None
    try:
        assert agent.handle({"text": "x", "route": "CRASH"})["handoff_reason"] == NO_ANSWER
    finally:
        agent.make_issue = make


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("통과", name)
