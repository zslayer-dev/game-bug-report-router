"""제보 접수 화면의 서버. 실행: python app.py 뒤에 http://127.0.0.1:8531 접속"""
import json
import os
import sqlite3
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from urllib.parse import unquote
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect

from agent import HERE, LABELS, ROUTERS, ROUTES, THRESHOLDS, build, handle, handoff
from register import RegisterError, drafts, finished, register
from review import can_confirm, status, summary, to_csv
from uploads import EXT, HEAD, MAX_FILES, UploadError, check_size, clean_name, kind_of

PORT = int(os.environ.get("PORT", "8531"))
REPO = os.environ.get("GITHUB_REPO", "")
DB_PATH = Path(os.environ.get("REPORTS_DB", str(HERE / "data" / "reports.db")))
UPLOADS = DB_PATH.parent / "uploads"

app = FastAPI()
locks: dict[int, Lock] = {}
db_lock = Lock()
uploading: set[str] = set()  # 지금 받고 있는 파일. 청소할 때 건너뛴다


@contextmanager
def _conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()


def init_db() -> None:
    with db_lock, _conn() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS reports (
                no INTEGER PRIMARY KEY AUTOINCREMENT,
                router TEXT NOT NULL,
                out_json TEXT NOT NULL,
                done_json TEXT NOT NULL
            )
        """)
        # report_no가 비어 있으면 받는 중이거나 지워야 할 파일이다
        con.execute("""
            CREATE TABLE IF NOT EXISTS files (
                id TEXT PRIMARY KEY,
                report_no INTEGER,
                name TEXT NOT NULL,
                mime TEXT NOT NULL,
                size INTEGER NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_no INTEGER NOT NULL,
                text TEXT NOT NULL,
                at TEXT NOT NULL
            )
        """)


def _row_to_record(row: sqlite3.Row) -> dict:
    return {
        "no": row["no"],
        "router": row["router"],
        "out": json.loads(row["out_json"]),
        "done": json.loads(row["done_json"]),
        "files": [],
        "comments": [],
    }


FILES_SQL = "SELECT id, report_no, name, mime, size FROM files WHERE report_no {} ORDER BY rowid"
COMMENTS_SQL = "SELECT id, report_no, text, at FROM comments {} ORDER BY id"


def _load_one(no: int) -> dict | None:
    with db_lock, _conn() as con:
        row = con.execute("SELECT no, router, out_json, done_json FROM reports WHERE no = ?", (no,)).fetchone()
        files = con.execute(FILES_SQL.format("= ?"), (no,)).fetchall()
        comments = con.execute(COMMENTS_SQL.format("WHERE report_no = ?"), (no,)).fetchall()
    if row is None:
        return None
    return {**_row_to_record(row), "files": [dict(f) for f in files], "comments": [dict(c) for c in comments]}


def _load_all() -> list[dict]:
    with db_lock, _conn() as con:
        rows = con.execute("SELECT no, router, out_json, done_json FROM reports ORDER BY no ASC").fetchall()
        files = con.execute(FILES_SQL.format("IS NOT NULL")).fetchall()
        comments = con.execute(COMMENTS_SQL.format("")).fetchall()
    found = {r["no"]: _row_to_record(r) for r in rows}
    for f in files:
        found[f["report_no"]]["files"].append(dict(f))
    for c in comments:
        found[c["report_no"]]["comments"].append(dict(c))
    return list(found.values())


def _insert(router: str, out: dict) -> dict:
    with db_lock, _conn() as con:
        cur = con.execute(
            "INSERT INTO reports (router, out_json, done_json) VALUES (?, ?, ?)",
            (router, json.dumps(out, ensure_ascii=False), "[]"),
        )
        no = int(cur.lastrowid)
    return {"no": no, "router": router, "out": out, "done": [], "files": [], "comments": []}


def _save_done(no: int, done: list[dict]) -> None:
    with db_lock, _conn() as con:
        con.execute("UPDATE reports SET done_json = ? WHERE no = ?", (json.dumps(done, ensure_ascii=False), no))


def _save_out(no: int, out: dict) -> None:
    with db_lock, _conn() as con:
        con.execute("UPDATE reports SET out_json = ? WHERE no = ?", (json.dumps(out, ensure_ascii=False), no))


def _delete(no: int) -> bool:
    with db_lock, _conn() as con:
        cur = con.execute("DELETE FROM reports WHERE no = ?", (no,))
        deleted = cur.rowcount > 0
        con.execute("UPDATE files SET report_no = NULL WHERE report_no = ?", (no,))
        con.execute("DELETE FROM comments WHERE report_no = ?", (no,))
    locks.pop(no, None)
    _sweep()
    return deleted


def _path(f) -> Path:
    return UPLOADS / f"{f['id']}.{EXT[f['mime']]}"


def _sweep() -> None:
    """어느 제보에도 속하지 않는 파일을 지운다. 화면에서 재생 중이면 Windows가 막으므로 다음 기회에 다시 지운다."""
    with db_lock, _conn() as con:
        for f in con.execute(FILES_SQL.format("IS NULL")).fetchall():
            if f["id"] in uploading:
                continue
            try:
                _path(f).unlink(missing_ok=True)
            except OSError:
                continue
            con.execute("DELETE FROM files WHERE id = ?", (f["id"],))


def _attach(no: int, fid: str, size: int) -> dict:
    """다 받은 파일을 제보에 붙인다. 이때 개수를 세므로 동시에 올려도 제한을 넘지 않는다."""
    with _lock_for(no):
        r = _load_one(no)
        if r is None:
            raise HTTPException(404, "없는 접수 번호입니다")
        if len(r["files"]) >= MAX_FILES:
            raise HTTPException(409, f"파일은 {MAX_FILES}개까지 첨부할 수 있습니다")
        with db_lock, _conn() as con:
            con.execute("UPDATE files SET report_no = ?, size = ? WHERE id = ?", (no, size, fid))
        return _load_one(no)


def _lock_for(no: int) -> Lock:
    with db_lock:
        return locks.setdefault(no, Lock())


init_db()
_sweep()


@app.middleware("http")
async def only_from_this_page(request: Request, call_next):
    """다른 웹사이트가 이 PC의 서버에 몰래 접수·등록·삭제를 요청하지 못하게 한다."""
    if request.url.hostname not in ("127.0.0.1", "localhost"):
        return JSONResponse({"detail": "허용하지 않는 주소입니다"}, 403)
    if request.method in ("POST", "DELETE") and request.headers.get("x-app") != "bug-intake":
        return JSONResponse({"detail": "허용하지 않는 요청입니다"}, 403)
    return await call_next(request)


class NewReport(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    router: str = "llm"


class NewComment(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class NewRoute(BaseModel):
    routes: list[str] = Field(min_length=1, max_length=2)
    unsure: bool = False  # 두 범주 중 하나로 정할 수 없어 담당자가 봐야 함


def labels_of(out: dict) -> dict:
    return {"route": LABELS[out["route"]], "sub": LABELS.get(out.get("sub", ""), ""), "alt": LABELS.get(out.get("alt", ""), ""),
            "confidence": out["confidence"], "reason": out["reason"]}


def view(r: dict) -> dict:
    out = r["out"]
    return {
        "no": r["no"], "text": out["text"], "router": r["router"], "threshold": THRESHOLDS[r["router"]],
        **labels_of(out), "original": labels_of(out["original"]) if "original" in out else None,  # QA가 고쳤으면 처음 분류
        "review": status(out), "can_confirm": can_confirm(out),
        "handoff": out["handoff_reason"] if out["action"] == "HANDOFF" else "",
        "issues": [{**i, "route": LABELS[i["route"]]} for i in out["issues"]],
        "drafts": [{"title": d["title"], "labels": d["labels"]} for d in drafts(out)],
        "files": [{k: f[k] for k in ("id", "name", "mime", "size")} for f in r["files"]],
        "comments": [{k: c[k] for k in ("id", "text", "at")} for c in r["comments"]],
        "registered": r["done"], "finished": finished(out, r["done"]),
    }


@app.get("/")
def page():
    return FileResponse(HERE / "web" / "index.html")


@app.get("/api/state")
def state():
    return {"repo": REPO, "reports": [view(r) for r in _load_all()]}


@app.post("/api/reports")
def create(new: NewReport):
    if new.router not in ROUTERS or not new.text.strip():
        raise HTTPException(422, "제보 내용이나 분류 방식을 확인하세요")
    try:
        out = build(new.router).invoke({"text": new.text.strip()})
    except Exception as e:
        raise HTTPException(502, f"접수하지 못했습니다 ({type(e).__name__})") from e
    rec = _insert(new.router, out)
    return view(rec)


@app.post("/api/reports/{no}/register")
def send(no: int):
    if not REPO:
        raise HTTPException(409, "환경 변수 GITHUB_REPO가 비어 있습니다")
    with _lock_for(no):  # 버튼을 연달아 눌러도 한 번씩 처리한다
        r = _load_one(no)
        if r is None:
            raise HTTPException(404, "없는 접수 번호입니다")
        try:
            # 이슈를 하나 만들 때마다 저장해, 도중에 서버가 꺼져도 중복 등록하지 않는다
            register({**r["out"], "files": r["files"], "comments": r["comments"]}, REPO, r["done"], save=lambda: _save_done(no, r["done"]))
        except (RegisterError, OSError, subprocess.TimeoutExpired, sqlite3.Error) as e:
            raise HTTPException(502, f"등록하지 못했습니다: {e}") from e
    return view(r)


@app.delete("/api/reports/{no}")
def remove(no: int):
    with _lock_for(no):
        if not _delete(no):
            raise HTTPException(404, "없는 접수 번호입니다")
    return {"deleted": no}


def reclassify(out: dict, routes: list[str], unsure: bool = False) -> dict:
    """QA가 고른 범주로 이슈를 다시 만든다. 범주마다 가이드와 형식이 달라 이름만 바꿀 수는 없다."""
    first = {k: v for k, v in out.get("original", out).items() if k != "confirmed"}
    route, sub = (sorted(routes, key=ROUTES.index) + [""])[:2]
    alt = ""
    if unsure:
        sub, alt = "", sub
    action = "HANDOFF" if unsure or route == "OTHER" else "HANDLE"
    if (first["action"], first.get("sub", ""), {first["route"], first.get("alt", "")}) == (action, sub, {route, alt}):
        return first  # 처음 분류로 돌아가면 처음 만든 이슈를 그대로 쓴다
    why = "QA가 두 범주 중 하나로 정할 수 없다고 판단함" if unsure else "QA가 버그가 아니라고 판단함" if route == "OTHER" else ""
    new = {"text": first["text"], "route": route, "sub": sub, "alt": alt, "undecided": unsure,
           "confidence": first["confidence"], "reason": "QA가 분류를 고침", "original": first,
           "action": action, "handoff_reason": why}
    new.update(handoff(new) if action == "HANDOFF" else handle(new))
    if new["action"] != action:
        raise RuntimeError(new["handoff_reason"])
    return new


def _editable(no: int) -> dict:
    r = _load_one(no)
    if r is None:
        raise HTTPException(404, "없는 접수 번호입니다")
    if r["done"]:
        raise HTTPException(409, "GitHub에 등록한 제보는 분류를 고칠 수 없습니다. GitHub 이슈에서 고치세요")
    return r


@app.post("/api/reports/{no}/route")
def fix_route(no: int, new: NewRoute):
    if not set(new.routes) <= set(ROUTES) or len(set(new.routes)) != len(new.routes) or ("OTHER" in new.routes and len(new.routes) > 1):
        raise HTTPException(422, "범주는 두 개까지 고를 수 있고, '버그 아님'은 혼자만 고를 수 있습니다")
    if new.unsure and len(new.routes) != 2:
        raise HTTPException(422, "정할 수 없으면 후보 범주를 두 개 고르세요")
    with _lock_for(no):  # 다시 만드는 동안 예전 이슈가 등록되지 않게 한다
        r = _editable(no)
        try:
            out = reclassify(r["out"], new.routes, new.unsure)
        except Exception as e:
            raise HTTPException(502, f"이슈를 다시 만들지 못해 분류를 그대로 두었습니다 ({type(e).__name__})") from e
        _save_out(no, out)
        return view(_load_one(no))


@app.delete("/api/reports/{no}/route")
def undo_route(no: int):
    with _lock_for(no):
        r = _editable(no)
        _save_out(no, r["out"].get("original", r["out"]))
        return view(_load_one(no))


def _confirm(no: int, value: bool) -> dict:
    with _lock_for(no):
        r = _load_one(no)
        if r is None:
            raise HTTPException(404, "없는 접수 번호입니다")
        if not can_confirm(r["out"]):
            raise HTTPException(409, "이미 분류를 고쳤거나, AI가 이슈를 만들지 못한 제보입니다")
        _save_out(no, {**r["out"], "confirmed": value})
        return view(_load_one(no))


@app.post("/api/reports/{no}/confirm")
def confirm(no: int):
    return _confirm(no, True)


@app.delete("/api/reports/{no}/confirm")
def unconfirm(no: int):
    return _confirm(no, False)


@app.get("/api/review")
def review():
    return summary(_load_all())


@app.get("/api/review.csv")
def review_csv():
    # utf-8-sig: 엑셀에서 한글이 깨지지 않게 하고, evaluate.py도 이 형식으로 읽는다
    return Response(to_csv(_load_all()).encode("utf-8-sig"), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": 'attachment; filename="evalset_real.csv"', "Cache-Control": "no-store",
        "Cross-Origin-Resource-Policy": "same-origin"})


@app.post("/api/reports/{no}/comments")
def add_comment(no: int, new: NewComment):
    text = new.text.strip()
    if not text:
        raise HTTPException(422, "코멘트를 입력하세요")
    with _lock_for(no):  # 제보를 지우는 동안 주인 없는 코멘트가 남지 않게 한다
        if _load_one(no) is None:
            raise HTTPException(404, "없는 접수 번호입니다")
        with db_lock, _conn() as con:
            con.execute("INSERT INTO comments (report_no, text, at) VALUES (?, ?, ?)",
                        (no, text, datetime.now(timezone.utc).isoformat(timespec="seconds")))
        return view(_load_one(no))


@app.delete("/api/reports/{no}/comments/{cid}")
def remove_comment(no: int, cid: int):
    with _lock_for(no):
        with db_lock, _conn() as con:
            if not con.execute("DELETE FROM comments WHERE id = ? AND report_no = ?", (cid, no)).rowcount:
                raise HTTPException(404, "없는 코멘트입니다")
        return view(_load_one(no))


@app.post("/api/reports/{no}/files")
async def upload(no: int, request: Request):
    """파일 하나를 요청 본문 그대로 받는다. 동영상이 커도 메모리에 다 올리지 않고 받는 대로 디스크에 쓴다."""
    r = await run_in_threadpool(_load_one, no)
    if r is None:
        raise HTTPException(404, "없는 접수 번호입니다")
    if len(r["files"]) >= MAX_FILES:
        raise HTTPException(409, f"파일은 {MAX_FILES}개까지 첨부할 수 있습니다")
    fid, name = uuid4().hex, clean_name(unquote(request.headers.get("x-name", "")))
    head, size, out, mime = b"", 0, None, ""

    def start() -> None:
        # 파일보다 기록을 먼저 남겨, 도중에 서버가 꺼져도 다음에 켤 때 찾아 지운다
        with db_lock, _conn() as con:
            con.execute("INSERT INTO files VALUES (?, NULL, ?, ?, 0)", (fid, name, mime))
        UPLOADS.mkdir(parents=True, exist_ok=True)

    uploading.add(fid)
    try:
        async for chunk in request.stream():
            size += len(chunk)
            if out is None:
                head += chunk
                if len(head) < HEAD:
                    continue
                mime, chunk = kind_of(head), head
                await run_in_threadpool(start)
                out = _path({"id": fid, "mime": mime}).open("wb")
            check_size(mime, size)
            await run_in_threadpool(out.write, chunk)
        if out is None:
            raise UploadError("파일이 비어 있거나 너무 작습니다")
        out.close()
        return view(await run_in_threadpool(_attach, no, fid, size))
    except UploadError as e:
        raise HTTPException(422, str(e)) from e
    except ClientDisconnect as e:
        raise HTTPException(400, "올리는 도중에 연결이 끊겼습니다") from e
    finally:
        if out is not None:
            out.close()
        uploading.discard(fid)
        await run_in_threadpool(_sweep)


@app.get("/api/files/{fid}")
def file(fid: str):
    with db_lock, _conn() as con:
        f = con.execute("SELECT id, mime FROM files WHERE id = ? AND report_no IS NOT NULL", (fid,)).fetchone()
    if f is None or not _path(f).exists():
        raise HTTPException(404, "없는 파일입니다")
    # 다른 웹사이트가 이 파일을 자기 화면에 끼워 넣지 못하게 한다
    return FileResponse(_path(f), media_type=f["mime"], headers={
        "X-Content-Type-Options": "nosniff", "Cross-Origin-Resource-Policy": "same-origin", "Cache-Control": "no-store"})


@app.delete("/api/files/{fid}")
def remove_file(fid: str):
    with db_lock, _conn() as con:
        f = con.execute("SELECT report_no FROM files WHERE id = ? AND report_no IS NOT NULL", (fid,)).fetchone()
        if f is None:
            raise HTTPException(404, "없는 파일입니다")
        con.execute("UPDATE files SET report_no = NULL WHERE id = ?", (fid,))
    _sweep()
    r = _load_one(f["report_no"])
    if r is None:
        raise HTTPException(404, "없는 접수 번호입니다")
    return view(r)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
