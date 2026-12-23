"""제보 접수 화면의 서버. 실행: python app.py 뒤에 http://127.0.0.1:8531 접속"""
import os
import subprocess
from threading import Lock

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from agent import HERE, LABELS, ROUTERS, THRESHOLDS, build
from register import RegisterError, drafts, finished, register

PORT = int(os.environ.get("PORT", "8531"))
REPO = os.environ.get("GITHUB_REPO", "")
app = FastAPI()
reports: dict[int, dict] = {}  # 접수 번호 -> 기록. 서버를 끄면 사라진다
lock = Lock()


@app.middleware("http")
async def only_from_this_page(request: Request, call_next):
    """다른 웹사이트가 이 PC의 서버에 몰래 접수나 등록을 요청하지 못하게 한다."""
    if request.url.hostname not in ("127.0.0.1", "localhost"):
        return JSONResponse({"detail": "허용하지 않는 주소입니다"}, 403)
    if request.method == "POST" and request.headers.get("x-app") != "bug-intake":
        return JSONResponse({"detail": "허용하지 않는 요청입니다"}, 403)
    return await call_next(request)


class NewReport(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    router: str = "llm"


def view(no: int) -> dict:
    r = reports[no]
    out = r["out"]
    return {"no": no, "text": out["text"], "router": r["router"], "threshold": THRESHOLDS[r["router"]],
            "route": LABELS[out["route"]], "sub": LABELS.get(out.get("sub", ""), ""), "alt": LABELS.get(out.get("alt", ""), ""),
            "confidence": out["confidence"], "reason": out["reason"],
            "handoff": out["handoff_reason"] if out["action"] == "HANDOFF" else "",
            "issues": [{**i, "route": LABELS[i["route"]]} for i in out["issues"]],
            "drafts": [{"title": d["title"], "labels": d["labels"]} for d in drafts(out)],
            "registered": r["done"], "finished": finished(out, r["done"])}


@app.get("/")
def page():
    return FileResponse(HERE / "web" / "index.html")


@app.get("/api/state")
def state():
    return {"repo": REPO, "reports": [view(n) for n in sorted(reports)]}


@app.post("/api/reports")
def create(new: NewReport):
    if new.router not in ROUTERS or not new.text.strip():
        raise HTTPException(422, "제보 내용이나 분류 방식을 확인하세요")
    try:
        out = build(new.router).invoke({"text": new.text.strip()})
    except Exception as e:
        raise HTTPException(502, f"접수하지 못했습니다 ({type(e).__name__})") from e
    with lock:
        no = len(reports) + 1
        reports[no] = {"out": out, "router": new.router, "done": [], "lock": Lock()}
    return view(no)


@app.post("/api/reports/{no}/register")
def send(no: int):
    if no not in reports:
        raise HTTPException(404, "없는 접수 번호입니다")
    if not REPO:
        raise HTTPException(409, "환경 변수 GITHUB_REPO가 비어 있습니다")
    r = reports[no]
    with r["lock"]:  # 버튼을 연달아 눌러도 한 번씩 처리한다
        try:
            register(r["out"], REPO, r["done"])
        except (RegisterError, OSError, subprocess.TimeoutExpired) as e:
            raise HTTPException(502, f"등록하지 못했습니다: {e}") from e
    return view(no)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
