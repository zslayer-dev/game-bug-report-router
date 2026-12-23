"""등록 시험. 실제 GitHub에는 요청하지 않는다. 실행: python test_register.py"""
from register import RegisterError, drafts, finished, register


class FakeGitHub:
    def __init__(self, fail_at=None):
        self.calls, self.issues, self.labels, self.fail_at = [], {}, set(), fail_at

    def __call__(self, method, path, data):
        self.calls.append((method, path))
        if len(self.calls) == self.fail_at:
            raise RegisterError("HTTP 502")
        if path.endswith("/labels"):
            if data["name"] in self.labels:
                raise RegisterError("Validation Failed (HTTP 422) already_exists")
            self.labels.add(data["name"])
            return {}
        if method == "POST":
            n = len(self.issues) + 1
            self.issues[n] = dict(data)
            return {"number": n, "html_url": f"https://example.test/{n}"}
        self.issues[int(path.rsplit("/", 1)[1])].update(data)
        return {}


def issue(route, title):
    return {"route": route, "title": title, "severity": "S2", "body": "내용", "guide": ""}


ONE = {"text": "꺼져요 @someone #12", "action": "HANDLE", "route": "CRASH", "issues": [issue("CRASH", "꺼짐")]}
TWO = {**ONE, "issues": [issue("CRASH", "꺼짐"), issue("PRESENTATION", "색이 이상함")]}
HAND = {"text": "멈춰서 껐어요", "action": "HANDOFF", "route": "CRASH", "alt": "PERFORMANCE", "issues": [],
        "handoff_reason": "정할 수 없음", "reason": "근거"}
OTHER = {**HAND, "route": "OTHER", "alt": ""}


def test_one():
    g, done = FakeGitHub(), []
    register(ONE, "a/b", done, g)
    assert finished(ONE, done) and len(g.issues) == 1
    assert g.issues[1]["labels"] == ["크래시", "심각도 S2"]
    assert "@someone" not in g.issues[1]["body"] and "#12" not in g.issues[1]["body"]


def test_two_are_linked_and_not_duplicated():
    g, done = FakeGitHub(), []
    register(TWO, "a/b", done, g)
    assert "#2" in g.issues[1]["body"] and "#1" in g.issues[2]["body"]
    register(TWO, "a/b", done, g)  # 다시 눌러도 늘지 않는다
    assert len(g.issues) == 2


def test_resume_after_any_failure():
    total = FakeGitHub()
    register(TWO, "a/b", [], total)
    for k in range(1, len(total.calls) + 1):
        g, done = FakeGitHub(fail_at=k), []
        try:
            register(TWO, "a/b", done, g)
            raise AssertionError("실패가 전달되지 않음")
        except RegisterError:
            assert not finished(TWO, done)
        register(TWO, "a/b", done, g)
        assert finished(TWO, done) and len(g.issues) == 2, k
        assert "#2" in g.issues[1]["body"] and "#1" in g.issues[2]["body"], k


def test_saved_after_every_step():
    done, saved = [], []
    register(TWO, "a/b", done, FakeGitHub(), save=lambda: saved.append((len(done), done[0]["linked"])))
    assert saved == [(1, False), (2, False), (2, True)]


def test_other_repo_is_refused():
    g, done = FakeGitHub(fail_at=6), []  # 둘째 이슈를 만들다 실패
    try:
        register(TWO, "a/first", done, g)
    except RegisterError:
        pass
    assert len(done) == 1
    old = [{**done[0], "url": "https://github.com/a/first/issues/1"}]
    del old[0]["repo"]  # 저장소를 적기 전의 기록
    for d in (done, old):
        other = FakeGitHub()
        try:
            register(TWO, "a/second", d, other)
            raise AssertionError("다른 저장소에 이어서 등록함")
        except RegisterError as e:
            assert "a/first" in str(e) and not other.calls
    register(TWO, "A/First", done, g)  # GitHub 저장소 이름은 대소문자를 구분하지 않는다
    assert finished(TWO, done) and len(g.issues) == 2


def test_handoff():
    assert drafts(HAND)[0]["labels"] == ["담당자 확인", "크래시", "성능"]
    assert drafts(OTHER)[0]["labels"] == ["담당자 확인"]


def test_bad_repo():
    for repo in ("", "a", "a/b/c", "a/b?x"):
        g = FakeGitHub()
        try:
            register(ONE, repo, [], g)
            raise AssertionError(repo)
        except RegisterError:
            assert not g.calls


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            f()
            print("통과", name)
