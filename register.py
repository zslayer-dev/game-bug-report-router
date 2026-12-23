"""만든 이슈를 GitHub Issues에 등록한다. 사람이 화면에서 내용을 확인하고 버튼을 눌렀을 때만 부른다.

GitHub CLI(gh)의 로그인을 그대로 쓰므로 코드나 저장소에 토큰을 두지 않는다.
"""
import json
import re
import shutil
import subprocess
from typing import Callable

from agent import LABELS

TRIAGE = "담당자 확인"


class RegisterError(RuntimeError):
    pass


def gh_api(method: str, path: str, data: dict) -> dict:
    gh = shutil.which("gh")
    if not gh:
        raise RegisterError("GitHub CLI(gh)가 설치되어 있지 않습니다")
    p = subprocess.run([gh, "api", "-X", method, path, "--input", "-"], input=json.dumps(data).encode(),
                       capture_output=True, timeout=30)
    if p.returncode:
        raise RegisterError(p.stderr.decode("utf-8", "replace").strip()[:300])
    return json.loads(p.stdout or b"{}")


def _safe(text: str) -> str:
    """제보에 든 @이름이 실제 사용자에게 알림을 보내거나 #번호가 엉뚱한 이슈에 연결되지 않게 한다."""
    return re.sub(r"([@#])(?=\w)", "\\1\u200b", text)


def _quote(text: str) -> str:
    return "\n".join("> " + line for line in _safe(text).splitlines())


def drafts(out: dict) -> list[dict]:
    """실행 결과를 등록할 이슈 목록으로 바꾼다. 넘긴 제보도 담당자가 볼 이슈 하나가 된다."""
    notes = "\n\n".join(_quote(c["text"]) for c in out.get("comments", []))
    origin = "\n\n---\n" + (f"**QA 코멘트**\n\n{notes}\n\n" if notes else "") + f"**제보 원문**\n\n{_quote(out['text'])}"
    # 화면에 개인정보가 찍혔을 수 있어 파일과 파일 이름은 올리지 않고 개수만 적는다
    kinds = [f["mime"].split("/")[0] for f in out.get("files", [])]
    counts = [f"{ko} {kinds.count(k)}개" for k, ko in (("image", "스크린샷"), ("video", "동영상")) if k in kinds]
    if counts:
        origin += f"\n\n**첨부:** {', '.join(counts)} (접수 화면에서 확인)"
    if out["action"] == "HANDOFF":
        names = [LABELS[r] for r in (out["route"], out.get("alt")) if r and r != "OTHER"]
        head = " ".join(out["text"].split())
        return [{
            "title": _safe(f"[{TRIAGE}] {head[:40]}{'…' if len(head) > 40 else ''}"),
            "labels": [TRIAGE] + names,
            "body": f"**넘긴 이유:** {out['handoff_reason']}\n\n**후보 범주:** {', '.join(names) or '없음'}\n\n"
                    f"**판단 근거:** {_safe(out['reason'])}{origin}",
        }]
    return [{"title": _safe(f"[{LABELS[i['route']]}] {i['title']}"),
             "labels": [LABELS[i["route"]], f"심각도 {i['severity']}"],
             "body": _safe(i["body"]) + origin} for i in out["issues"]]


def _repo_of(record: dict) -> str:
    """이슈를 등록한 저장소. 저장소를 적기 전의 기록은 주소에서 알아낸다."""
    m = re.match(r"https://github\.com/([^/]+/[^/]+)/issues/", record["url"])
    return record.get("repo") or (m[1] if m else "")


def register(out: dict, repo: str, done: list[dict], api: Callable = gh_api,
             save: Callable[[], None] = lambda: None) -> None:
    """done에 등록한 이슈를 하나씩 더한다. 중간에 실패해도 done을 다시 넘기면 남은 것만 등록한다.

    save는 done이 바뀔 때마다 부른다. 도중에 서버가 꺼져도 이미 만든 이슈를 잊지 않게 한다.
    """
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise RegisterError("저장소는 '소유자/이름' 형식이어야 합니다")
    if finished(out, done):
        return
    for d in done:
        # 이슈 번호는 저장소마다 따로 매겨진다. 섞이면 다른 이슈의 본문을 덮어쓴다
        if _repo_of(d).lower() != repo.lower():
            raise RegisterError(f"이 제보는 {_repo_of(d) or '다른 저장소'}에 등록하던 중입니다. "
                                "GITHUB_REPO를 그 저장소로 되돌린 뒤 이어서 등록하세요")
    items = drafts(out)
    for item in items[len(done):]:
        for label in item["labels"]:
            try:
                api("POST", f"repos/{repo}/labels", {"name": label})
            except RegisterError as e:
                if "already_exists" not in str(e) and "422" not in str(e):
                    raise
        body = item["body"] + (f"\n\n**연관 이슈:** #{done[0]['number']}" if done else "")
        r = api("POST", f"repos/{repo}/issues", {"title": item["title"], "body": body, "labels": item["labels"]})
        done.append({"number": r["number"], "url": r["html_url"], "title": item["title"],
                     "linked": bool(done), "repo": repo})
        save()
    # 첫 이슈는 둘째 이슈의 번호를 나중에 알 수 있으므로 마지막에 고쳐 연결한다
    if len(items) == 2 and not done[0]["linked"]:
        api("PATCH", f"repos/{repo}/issues/{done[0]['number']}",
            {"body": items[0]["body"] + f"\n\n**연관 이슈:** #{done[1]['number']}"})
        done[0]["linked"] = True
        save()


def finished(out: dict, done: list[dict]) -> bool:
    want = len(drafts(out))
    return len(done) == want and (want == 1 or done[0]["linked"])
