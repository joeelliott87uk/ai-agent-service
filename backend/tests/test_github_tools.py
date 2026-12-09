import asyncio
import base64

import httpx
import pytest

from app.tools import github_tools
from app.tools.github_tools import MAX_FILE_CHARS, check_path, check_repo, github_issues, github_read


def client_for(routes, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        status, body = routes.get(request.url.path, (404, {}))

        return httpx.Response(status, json=body)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def run(coroutine):
    return asyncio.run(coroutine)


def encoded(text):
    return base64.b64encode(text.encode()).decode()


@pytest.fixture(autouse=True)
def no_token(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_BRANCH_PREFIX", raising=False)


def test_repo_names_are_checked_and_tidied():
    assert check_repo("octocat/Hello-World") == "octocat/Hello-World"
    assert check_repo("https://github.com/octocat/Hello-World.git") == "octocat/Hello-World"

    for bad in ["", "octocat", "a/b/c", "../etc", "octocat/hello world", "-bad/repo", "a/b?x=1"]:
        with pytest.raises(ValueError):
            check_repo(bad)


def test_paths_cannot_climb_out():
    assert check_path("/src//app/") == "src/app"
    assert check_path("") == ""

    with pytest.raises(ValueError):
        check_path("src/../secrets")


def test_the_overview_shows_details_and_the_top_level():
    client = client_for({
        "/repos/o/r": (200, {"description": "A thing", "default_branch": "main", "language": "Python", "stargazers_count": 3, "open_issues_count": 1, "topics": ["ai"]}),
        "/repos/o/r/contents/": (200, [{"type": "dir", "path": "src"}, {"type": "file", "path": "README.md"}]),
    })

    text = run(github_read("o/r", "", client))

    assert "Description: A thing" in text
    assert "Default branch: main" in text
    assert "dir  src" in text
    assert "file README.md" in text
    assert "untrusted" in text


def test_a_file_is_decoded_and_long_ones_are_cut():
    big = "x" * (MAX_FILE_CHARS + 10)
    client = client_for({"/repos/o/r/contents/big.txt": (200, {"type": "file", "content": encoded(big), "size": len(big)})})

    text = run(github_read("o/r", "big.txt", client))

    assert "Cut off: 10 more characters" in text


def test_binary_and_oversized_files_are_explained():
    binary = base64.b64encode(b"\xff\xfe\x00\x01").decode()
    client = client_for({
        "/repos/o/r/contents/a.png": (200, {"type": "file", "content": binary, "size": 4}),
        "/repos/o/r/contents/huge.bin": (200, {"type": "file", "content": "", "size": 9_000_000}),
    })

    assert "binary file" in run(github_read("o/r", "a.png", client))
    assert "too large" in run(github_read("o/r", "huge.bin", client))


def test_not_found_and_rate_limits_give_clear_errors():
    client = client_for({"/repos/o/limited/contents/x": (403, {})})

    with pytest.raises(RuntimeError, match="may not exist, or it may be private"):
        run(github_read("o/missing", "x", client))

    with pytest.raises(RuntimeError, match="GITHUB_TOKEN"):
        run(github_read("o/limited", "x", client))


def test_the_token_is_sent_only_when_set(monkeypatch):
    seen = []
    client = client_for({"/repos/o/r/contents/f": (200, {"type": "file", "content": encoded("hi"), "size": 2})}, seen)

    run(github_read("o/r", "f", client))
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    run(github_read("o/r", "f", client))

    assert "authorization" not in seen[0].headers
    assert seen[1].headers["authorization"] == "Bearer secret-token"


def test_the_token_never_appears_in_what_the_agent_sees(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    client = client_for({"/repos/o/r/contents/f": (200, {"type": "file", "content": encoded("hi"), "size": 2})})

    assert "secret-token" not in run(github_read("o/r", "f", client))


def test_open_issues_are_listed_with_their_kind():
    client = client_for({"/repos/o/r/issues": (200, [
        {"number": 5, "state": "open", "title": "Crash", "labels": [{"name": "bug"}]},
        {"number": 6, "state": "open", "title": "Fix crash", "labels": [], "pull_request": {}},
    ])})

    text = run(github_issues("o/r", 0, client))

    assert "#5 (issue, open) Crash [bug]" in text
    assert "#6 (PR, open) Fix crash" in text


def test_one_issue_is_read_with_its_comments():
    client = client_for({
        "/repos/o/r/issues/5": (200, {"number": 5, "state": "open", "title": "Crash", "labels": [], "user": {"login": "ann"}, "body": "It breaks", "comments": 1}),
        "/repos/o/r/issues/5/comments": (200, [{"user": {"login": "bob"}, "body": "Same here"}]),
    })

    text = run(github_issues("o/r", 5, client))

    assert "Opened by ann" in text
    assert "It breaks" in text
    assert "- bob: Same here" in text


def test_the_tools_ask_for_exactly_the_two_things_they_need():
    read = github_tools.github_read_tool()
    issues = github_tools.github_issues_tool()

    assert read.name == "github_read" and read.parameters["required"] == ["repo", "path", "start_line", "end_line"]
    assert issues.name == "github_issues" and issues.parameters["required"] == ["repo", "number"]
    assert not read.needs_approval and not issues.needs_approval



# open_pull_request

import json

from app.tools.github_tools import branch_name, open_pull_request, open_pull_request_tool


DEFAULT_USER = {"id": 42, "login": "octocat", "name": "Octo Cat", "email": "private@example.com"}


class FakeGitHub:
    """Answers GitHub's API from a table and remembers every request, so the tests can see what was sent."""

    def __init__(self, existing_branches=(), existing_files=None, user=DEFAULT_USER, user_status=200):
        self.requests = []
        self.branches = set(existing_branches)
        self.files = existing_files or {}
        self.user = user
        self.user_status = user_status

    def handle(self, request):
        method, path = request.method, request.url.path
        body = json.loads(request.content) if request.content else None
        self.requests.append((method, path, body))

        if method == "GET" and path == "/user":
            return httpx.Response(self.user_status, json=self.user if self.user_status == 200 else {})

        if method == "GET" and path == "/repos/o/r":
            return httpx.Response(200, json={"default_branch": "main"})

        if method == "GET" and path == "/repos/o/r/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": "base-sha"}})

        if method == "POST" and path == "/repos/o/r/git/refs":
            if body["ref"] in self.branches:
                return httpx.Response(422, json={"message": "Reference already exists"})
            self.branches.add(body["ref"])
            return httpx.Response(201, json={})

        if method == "GET" and path.startswith("/repos/o/r/contents/"):
            name = path.removeprefix("/repos/o/r/contents/")
            if name in self.files:
                return httpx.Response(200, json={"sha": self.files[name]})
            return httpx.Response(404, json={})

        if method == "PUT" and path.startswith("/repos/o/r/contents/"):
            return httpx.Response(201, json={})

        if method == "POST" and path == "/repos/o/r/pulls":
            return httpx.Response(201, json={"number": 7, "html_url": "https://github.com/o/r/pull/7"})

        return httpx.Response(404, json={})

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))

    def sent(self, method, prefix):
        return [body for m, path, body in self.requests if m == method and path.startswith(prefix)]


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")


FILES = [{"path": "docs/notes.md", "content": "hello"}]


def open_pr(github, branch="Fix README!", files=FILES, **options):
    return run(open_pull_request("o/r", "Improve docs", "Because", branch, files, github.client(), **options))


def test_it_creates_a_branch_commits_the_files_and_opens_the_pull_request(token):
    github = FakeGitHub()

    text = open_pr(github)

    assert github.sent("POST", "/repos/o/r/git/refs") == [{"ref": "refs/heads/feature/fix-readme", "sha": "base-sha"}]
    commit = github.sent("PUT", "/repos/o/r/contents/docs/notes.md")[0]
    assert commit["branch"] == "feature/fix-readme"
    assert base64.b64decode(commit["content"]) == b"hello"
    assert commit["author"] == {"name": "Octo Cat", "email": "42+octocat@users.noreply.github.com"}
    assert commit["committer"] == {"name": "Octo Cat", "email": "42+octocat@users.noreply.github.com"}
    assert "private@example.com" not in json.dumps(commit)
    assert "sha" not in commit
    assert github.sent("POST", "/repos/o/r/pulls") == [
        {"title": "Improve docs", "body": "Because", "head": "feature/fix-readme", "base": "main"}
    ]
    assert "https://github.com/o/r/pull/7" in text and "not merged" in text


def test_commits_still_work_when_token_cannot_read_user_profile(token):
    github = FakeGitHub(user_status=403)

    text = open_pr(github)

    commit = github.sent("PUT", "/repos/o/r/contents/docs/notes.md")[0]
    assert "author" not in commit
    assert "committer" not in commit
    assert "https://github.com/o/r/pull/7" in text


def test_replacing_an_existing_file_sends_its_current_version(token):
    github = FakeGitHub(existing_files={"docs/notes.md": "old-sha"})

    open_pr(github)

    assert github.sent("PUT", "/repos/o/r/contents/docs/notes.md")[0]["sha"] == "old-sha"


def test_the_main_branch_is_never_written_and_nothing_is_merged(token):
    github = FakeGitHub()

    open_pr(github, branch="main")

    assert github.sent("POST", "/repos/o/r/git/refs")[0]["ref"] == "refs/heads/feature/main"
    assert github.sent("PUT", "/repos/o/r/contents/")[0]["branch"] == "feature/main"
    assert not any("merge" in path or method in ("PATCH", "DELETE") for method, path, _ in github.requests)


@pytest.mark.parametrize("wanted, expected", [
    ("Fix README!", "feature/fix-readme"),
    ("../main", "feature/main"),
    ("feature/../../x", "feature/feature-x"),
    ("", "feature/change"),
    ("ÄÖ", "feature/change"),
    ("x" * 100, "feature/" + "x" * 40),
])
def test_branch_names_are_always_safe_and_under_feature(wanted, expected):
    assert branch_name(wanted) == expected


def test_branch_prefix_can_be_configured_safely(monkeypatch):
    monkeypatch.setenv("GITHUB_BRANCH_PREFIX", "dev/")
    assert branch_name("Fix README!") == "dev/fix-readme"

    monkeypatch.setenv("GITHUB_BRANCH_PREFIX", "///")
    assert branch_name("Fix README!") == "feature/fix-readme"


def test_a_taken_branch_name_gets_a_number(token):
    github = FakeGitHub(existing_branches={"refs/heads/feature/fix-readme", "refs/heads/feature/fix-readme-2"})

    text = open_pr(github)

    assert "from branch feature/fix-readme-3" in text


def test_it_refuses_without_a_token_and_sends_nothing(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    github = FakeGitHub()

    with pytest.raises(RuntimeError, match="GITHUB_TOKEN"):
        open_pr(github)

    assert github.requests == []


@pytest.mark.parametrize("files, message", [
    ([], "at least one file"),
    ([{"path": "../x", "content": "a"}], "cannot contain"),
    ([{"path": "", "content": "a"}], "needs a path"),
    ([{"path": f"f{n}", "content": "a"} for n in range(21)], "at most 20"),
    ([{"path": "big", "content": "x" * 200_001}], "too long"),
])
def test_bad_file_lists_are_rejected_before_any_request(token, files, message):
    github = FakeGitHub()

    with pytest.raises(ValueError, match=message):
        open_pr(github, files=files)

    assert github.requests == []


def test_a_bad_repo_name_is_rejected(token):
    with pytest.raises(ValueError):
        run(open_pull_request("../etc", "t", "b", "x", FILES, FakeGitHub().client()))


def test_the_token_never_appears_in_the_result(token):
    assert "secret-token" not in open_pr(FakeGitHub())


def test_a_refused_write_explains_the_permissions(token):
    def handler(request):
        return httpx.Response(403 if request.method == "PUT" else 200, json={"default_branch": "main", "object": {"sha": "s"}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    with pytest.raises(RuntimeError, match="permissions"):
        run(open_pull_request("o/r", "t", "b", "x", FILES, client))


def test_the_pull_request_tool_always_asks_the_user_first():
    tool = open_pull_request_tool()

    assert tool.name == "open_pull_request"
    assert tool.needs_approval is True
    assert tool.parameters["required"] == ["repo", "title", "body", "branch", "files"]
