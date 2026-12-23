"""첨부 파일 시험. 임시 폴더의 DB만 쓰고 API 키나 GitHub는 필요 없다. 실행: python test_uploads.py"""
import os
import sys
import tempfile
from pathlib import Path

TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["REPORTS_DB"] = str(Path(TMP.name) / "t.db")

from fastapi.testclient import TestClient  # noqa: E402

import app  # noqa: E402
import uploads  # noqa: E402
from register import drafts  # noqa: E402

c = TestClient(app.app, base_url="http://127.0.0.1", headers={"x-app": "bug-intake"})
PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 200
MP4 = b"\x00\x00\x00\x20ftypisom" + bytes(range(256)) * 8
OUT = {"text": "꺼져요", "action": "HANDOFF", "route": "CRASH", "sub": "", "alt": "", "confidence": .5,
       "reason": "r", "handoff_reason": "h", "issues": []}


def new() -> int:
    return app._insert("rule", OUT)["no"]


def send(no, data, name="a.png", **headers):
    return c.post(f"/api/reports/{no}/files", content=data, headers={"x-name": name, **headers})


def on_disk() -> int:
    return len(list(app.UPLOADS.glob("*"))) if app.UPLOADS.exists() else 0


def test_upload_view_and_delete():
    no, before = new(), on_disk()
    r = send(no, MP4, "%EB%81%8A%EA%B9%80.mp4").json()["files"]
    assert [(f["name"], f["mime"], f["size"]) for f in r] == [("끊김.mp4", "video/mp4", len(MP4))]
    url = f"/api/files/{r[0]['id']}"
    got = c.get(url)
    assert got.content == MP4 and got.headers["x-content-type-options"] == "nosniff"
    part = c.get(url, headers={"range": "bytes=10-19"})  # 동영상 탐색 막대가 쓰는 요청
    assert part.status_code == 206 and part.content == MP4[10:20]
    assert c.get("/api/state").json()["reports"][-1]["files"] == r
    assert c.delete(url).json()["files"] == [] and c.get(url).status_code == 404 and on_disk() == before


def test_bad_files_leave_nothing():
    no, before = new(), on_disk()
    for data in (b"", b"<script>alert(1)</script>" * 20, b"\x00\x00\x00\x20ftypheic" + b"x" * 200, b"MZ" + b"x" * 200):
        assert send(no, data).status_code == 422
    old = uploads.MAX_SIZE["image"]
    uploads.MAX_SIZE["image"] = 1000
    try:
        assert send(no, iter([PNG] * 10)).status_code == 422  # 크기를 미리 알리지 않고 나눠 보내도 막는다
    finally:
        uploads.MAX_SIZE["image"] = old
    assert send(no, PNG, **{"x-app": ""}).status_code == 403 and send(99999, PNG).status_code == 404
    assert app._load_one(no)["files"] == [] and on_disk() == before


def test_name_cannot_leave_folder():
    f = send(new(), PNG, "..%2F..%5Cweb%2Findex.html%00%0A").json()["files"][0]
    assert f["name"] == "index.html" and (app.UPLOADS / f"{f['id']}.png").exists()


def test_limit_and_report_delete():
    before, no = on_disk(), new()
    assert [send(no, PNG).status_code for _ in range(6)] == [200] * 5 + [409]
    assert on_disk() == before + 5
    c.delete(f"/api/reports/{no}")
    assert on_disk() == before


def test_file_in_use_is_deleted_later():
    no = new()
    f = send(no, PNG).json()["files"][0]
    path = app.UPLOADS / f"{f['id']}.png"
    with path.open("rb"):
        c.delete(f"/api/reports/{no}")
        assert c.get(f"/api/files/{f['id']}").status_code == 404  # 파일이 남아도 볼 수는 없다
        assert path.exists() or sys.platform != "win32"
    app._sweep()
    assert not path.exists()


def test_github_gets_counts_only():
    files = [{"mime": "image/png", "name": "홍길동.png"}, {"mime": "video/mp4", "name": "b.mp4"}]
    body = drafts({**OUT, "files": files})[0]["body"]
    assert "스크린샷 1개, 동영상 1개" in body and "홍길동" not in body
    assert "첨부" not in drafts(OUT)[0]["body"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("통과", name)
