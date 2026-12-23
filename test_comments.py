"""QA 코멘트 시험. 임시 폴더의 DB만 쓰고 API 키나 GitHub는 필요 없다. 실행: python test_comments.py"""
import os
import tempfile
from pathlib import Path

TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["REPORTS_DB"] = str(Path(TMP.name) / "t.db")

from fastapi.testclient import TestClient  # noqa: E402

import app  # noqa: E402
from register import drafts  # noqa: E402

c = TestClient(app.app, base_url="http://127.0.0.1", headers={"x-app": "bug-intake"})
OUT = {"text": "꺼져요", "action": "HANDOFF", "route": "CRASH", "sub": "", "alt": "", "confidence": .5,
       "reason": "r", "handoff_reason": "h", "issues": []}


def new() -> int:
    return app._insert("rule", OUT)["no"]


def add(no, text, **headers):
    return c.post(f"/api/reports/{no}/comments", json={"text": text}, headers=headers)


def test_add_and_delete():
    a, b = new(), new()
    add(a, " 재현됨\n3번 중 3번 ")
    got = add(a, "둘째").json()["comments"]
    assert [x["text"] for x in got] == ["재현됨\n3번 중 3번", "둘째"] and got[0]["at"].endswith("+00:00")
    assert [r["comments"] for r in c.get("/api/state").json()["reports"][-2:]] == [got, []]
    first = got[0]["id"]
    assert c.delete(f"/api/reports/{b}/comments/{first}").status_code == 404  # 다른 제보의 코멘트
    assert [x["text"] for x in c.delete(f"/api/reports/{a}/comments/{first}").json()["comments"]] == ["둘째"]


def test_bad_requests():
    no = new()
    assert [add(no, t).status_code for t in ("", "  \n", "가" * 2001)] == [422] * 3
    assert add(no, "x", **{"x-app": ""}).status_code == 403 and add(99999, "x").status_code == 404
    assert app._load_one(no)["comments"] == []


def test_deleted_with_report():
    no = new()
    add(no, "x")
    c.delete(f"/api/reports/{no}")
    with app._conn() as con:
        assert con.execute("SELECT count(*) FROM comments WHERE report_no = ?", (no,)).fetchone()[0] == 0


def test_goes_into_github_body():
    body = drafts({**OUT, "comments": [{"text": "재현됨\n@dev #3 확인"}]})[0]["body"]
    assert "**QA 코멘트**\n\n> 재현됨\n> @\u200bdev #\u200b3 확인\n\n**제보 원문**" in body  # 알림과 이슈 연결을 막는다
    assert "QA 코멘트" not in drafts(OUT)[0]["body"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("통과", name)
