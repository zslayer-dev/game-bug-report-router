"""QA가 분류를 고치는 기능의 시험. AI 대신 가짜 함수를 쓰므로 API 키가 필요 없다. 실행: python test_route.py"""
import os
import tempfile
from pathlib import Path

TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["REPORTS_DB"] = str(Path(TMP.name) / "t.db")

from fastapi.testclient import TestClient  # noqa: E402

import agent  # noqa: E402
import app  # noqa: E402

c = TestClient(app.app, base_url="http://127.0.0.1", headers={"x-app": "bug-intake"})
calls = []


def fake_issue(text, route, other):
    calls.append((route, other))
    return {"route": route, "title": f"새 {route}", "severity": "S2", "guide": "g", "body": "b"}


agent.make_issue = fake_issue
AI = {"text": "멈춰요", "action": "HANDLE", "route": "PERFORMANCE", "sub": "", "alt": "", "confidence": .9, "reason": "AI 근거",
      "handoff_reason": "", "issues": [{"route": "PERFORMANCE", "title": "처음 이슈", "severity": "S3", "guide": "g", "body": "b"}]}
UNSURE = {**AI, "action": "HANDOFF", "route": "CRASH", "alt": "PERFORMANCE", "handoff_reason": "정할 수 없음", "issues": []}


def new(out=AI) -> int:
    calls.clear()
    return app._insert("llm", out)["no"]


def fix(no, *routes, **headers):
    return c.post(f"/api/reports/{no}/route", json={"routes": list(routes)}, headers=headers)


def titles(r):
    return [i["title"] for i in r["issues"]]


def test_fix_rewrites_issues_and_keeps_first():
    no = new()
    fix(no, "PRESENTATION", "CRASH")  # 고른 순서와 상관없이 우선순위대로
    r = c.get("/api/state").json()["reports"][-1]
    assert (r["route"], r["sub"]) == ("크래시", "표현") and titles(r) == ["새 CRASH", "새 PRESENTATION"]
    assert sorted(calls) == [("CRASH", "PRESENTATION"), ("PRESENTATION", "CRASH")]
    assert r["original"]["route"] == "성능" and r["original"]["reason"] == "AI 근거"
    r = fix(no, "GAMEPLAY").json()  # 두 번 고쳐도 처음 분류는 AI의 것
    assert r["route"] == "게임플레이" and r["original"]["route"] == "성능"


def test_back_to_first():
    for undo in (lambda n: c.delete(f"/api/reports/{n}/route"), lambda n: fix(n, "PERFORMANCE")):
        no = new()
        fix(no, "CRASH")
        calls.clear()
        r = undo(no).json()
        assert r["original"] is None and titles(r) == ["처음 이슈"] and not calls


def test_handoff_both_ways():
    r = fix(new(), "OTHER").json()
    assert "QA가 버그가 아니라고" in r["handoff"] and r["issues"] == [] and not calls
    no = new(UNSURE)
    r = fix(no, "CRASH").json()
    assert r["handoff"] == "" and r["alt"] == "" and titles(r) == ["새 CRASH"] and r["original"]["alt"] == "성능"
    assert c.delete(f"/api/reports/{no}/route").json()["alt"] == "성능"


def test_bad_requests_change_nothing():
    no = new()
    for routes in ([], ["X"], ["CRASH", "CRASH"], ["OTHER", "CRASH"], ["CRASH", "GAMEPLAY", "PERFORMANCE"]):
        assert fix(no, *routes).status_code == 422
    assert fix(no, "CRASH", **{"x-app": ""}).status_code == 403 and fix(99999, "CRASH").status_code == 404
    agent.make_issue = lambda *a: None  # AI가 답하지 않음
    try:
        assert fix(no, "CRASH").status_code == 502
    finally:
        agent.make_issue = fake_issue
    app._save_done(no, [{"number": 1, "url": "https://github.com/a/b/issues/1", "title": "t", "linked": False}])
    assert fix(no, "CRASH").status_code == 409 and c.delete(f"/api/reports/{no}/route").status_code == 409
    assert app._load_one(no)["out"] == AI


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("통과", name)
