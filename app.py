"""제보 접수 화면의 서버. 실행: python app.py 뒤에 http://127.0.0.1:8531 접속"""
import json
import os
import sqlite3
import subprocess
from contextlib import contextmanager
from pathlib import Path
from threading import Lock

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from agent import HERE, LABELS, ROUTERS, THRESHOLDS, build
from register import RegisterError, drafts, finished, register

PORT = int(os.environ.get("PORT", "8531"))
REPO = os.environ.get("GITHUB_REPO", "")
DB_PATH = Path(os.environ.get("REPORTS_DB", str(HERE / "data" / "reports.db")))

app = FastAPI()
locks: dict[int, Lock] = {}
db_lock = Lock()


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


def _row_to_record(row: sqlite3.Row) -> dict:
    return {
        "no": row["no"],
        "router": row["router"],
        "out": json.loads(row["out_json"]),
        "done": json.loads(row["done_json"]),
    }


def _load_one(no: int) -> dict | None:
    with db_lock, _conn() as con:
        row = con.execute("SELECT no, router, out_json, done_json FROM reports WHERE no = ?", (no,)).fetchone()
    return _row_to_record(row) if row else None


def _load_all() -> list[dict]:
    with db_lock, _conn() as con:
        rows = con.execute("SELECT no, router, out_json, done_json FROM reports ORDER BY no ASC").fetchall()
    return [_row_to_record(r) for r in rows]


def _insert(router: str, out: dict) -> dict:
    with db_lock, _conn() as con:
        cur = con.execute(
            "INSERT INTO reports (router, out_json, done_json) VALUES (?, ?, ?)",
            (router, json.dumps(out, ensure_ascii=False), "[]"),
        )
        no = int(cur.lastrowid)
    return {"no": no, "router": router, "out": out, "done": []}


def _save_done(no: int, done: list[dict]) -> None:
    with db_lock, _conn() as con:
        con.execute("UPDATE reports SET done_json = ? WHERE no = ?", (json.dumps(done, ensure_ascii=False), no))


def _delete(no: int) -> bool:
    with db_lock, _conn() as con:
        cur = con.execute("DELETE FROM reports WHERE no = ?", (no,))
        deleted = cur.rowcount > 0
    locks.pop(no, None)
    return deleted


def _lock_for(no: int) -> Lock:
    with db_lock:
        return locks.setdefault(no, Lock())


init_db()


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


def view(r: dict) -> dict:
    out = r["out"]
    return {
        "no": r["no"], "text": out["text"], "router": r["router"], "threshold": THRESHOLDS[r["router"]],
        "route": LABELS[out["route"]], "sub": LABELS.get(out.get("sub", ""), ""), "alt": LABELS.get(out.get("alt", ""), ""),
        "confidence": out["confidence"], "reason": out["reason"],
        "handoff": out["handoff_reason"] if out["action"] == "HANDOFF" else "",
        "issues": [{**i, "route": LABELS[i["route"]]} for i in out["issues"]],
        "drafts": [{"title": d["title"], "labels": d["labels"]} for d in drafts(out)],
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
            register(r["out"], REPO, r["done"], save=lambda: _save_done(no, r["done"]))
        except (RegisterError, OSError, subprocess.TimeoutExpired, sqlite3.Error) as e:
            raise HTTPException(502, f"등록하지 못했습니다: {e}") from e
    return view(r)


@app.delete("/api/reports/{no}")
def remove(no: int):
    with _lock_for(no):
        if not _delete(no):
            raise HTTPException(404, "없는 접수 번호입니다")
    return {"deleted": no}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
