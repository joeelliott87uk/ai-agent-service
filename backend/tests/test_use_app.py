import asyncio
import functools
import http.server
import threading

import pytest

from app.tools import browser_tools, dev_server

pytestmark = pytest.mark.skipif(browser_tools.missing() is not None, reason="the browser is not installed")

LOGIN = """<!doctype html><title>Sign in</title>
<style>a:focus, input:focus, button:focus { outline: 2px solid blue } .quiet:focus { outline: none }</style>
<a href="/index.html">Home</a>
<form id="f"><label>Email <input name="email"></label><label>Password <input name="password" type="password"></label>
<select aria-label="Plan"><option>Free</option><option>Pro</option></select>
<button>Sign in</button></form><a class="quiet" href="/help.html">Help</a><p id="said"></p>
<script>
document.getElementById('f').addEventListener('submit', e => {
  e.preventDefault();
  const form = new FormData(e.target);
  if (form.get('password') !== 'correct-horse') { document.getElementById('said').textContent = 'Wrong password'; console.error('login refused for ' + form.get('email')); return; }
  document.cookie = 'who=' + form.get('email') + '; path=/';
  location.href = '/account.html?plan=' + document.querySelector('select').value;
});
</script>"""
ACCOUNT = """<!doctype html><title>Account</title><h1 id="hello"></h1><img src="/missing.png" alt="">
<style>@media print { h1 { display: none } .printed { display: block !important } } .printed { display: none }</style><p class="printed">Printed copy</p>
<script>
const who = (document.cookie.match(/who=([^;]+)/) || [])[1];
document.getElementById('hello').textContent = who ? 'Welcome ' + who + ' on ' + new URLSearchParams(location.search).get('plan') : 'Signed out';
</script>"""


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture
def app(tmp_path, monkeypatch):
    (tmp_path / "login.html").write_text(LOGIN)
    (tmp_path / "account.html").write_text(ACCOUNT)
    (tmp_path / "index.html").write_text("<!doctype html><title>Home</title><h1>Plain file</h1><a href='account.html'>Account</a>")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(tmp_path)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(dev_server, "SERVERS", {str(tmp_path.resolve()): {"web": dev_server.Server("c", server.server_address[1], "serve", 8000, "web")}})
    monkeypatch.setattr(dev_server, "COOKIES", {})

    yield tmp_path

    server.shutdown()
    server.server_close()


def use(app, path, steps=(), **options):
    return asyncio.run(dev_server.use_app(app, "", path, list(steps), **options))


def step(action, target="", text=""):
    return {"action": action, "target": target, "text": text}


SIGN_IN = [step("type", "Email", "joe@example.com"), step("type", "Password", "correct-horse"), step("select", "Plan", "Pro"), step("click", "Sign in"), step("wait", "", "Welcome")]


def test_a_person_can_sign_in_and_the_agent_sees_where_that_led(app):
    seen = use(app, "/login.html", SIGN_IN)

    assert "/account.html?plan=Pro. Title: Account." in seen.text.splitlines()[0]
    assert seen.text.splitlines()[1:7] == [
        "Steps:", "1. type Email: done", "2. type Password: done", '3. select Plan "Pro": done', "4. click Sign in: done", '5. wait "Welcome": done',
    ]
    assert "correct-horse" not in seen.text and seen.image and seen.look  # what was typed is not repeated, and the picture is there to look at


def test_what_was_signed_in_to_carries_over_until_a_fresh_start(app):
    use(app, "/login.html", SIGN_IN)

    still = use(app, "/account.html", [step("wait", "", "Welcome joe@example.com")])
    fresh = use(app, "/account.html", [step("wait", "", "Signed out")], fresh=True)

    assert '1. wait "Welcome joe@example.com": done' in still.text and '1. wait "Signed out": done' in fresh.text


def test_errors_in_the_console_and_requests_that_failed_are_reported(app):
    wrong = use(app, "/login.html", [step("type", "Email", "joe@example.com"), step("type", "Password", "nope"), step("click", "Sign in")])
    account = use(app, "/account.html")

    assert "Errors in the page's console: \n- login refused for joe@example.com" in wrong.text and "Requests that failed: none" in wrong.text
    assert "Errors in the page's console: none" not in account.text or "missing.png answered 404" in account.text
    assert any("/missing.png answered 404" in line for line in account.text.splitlines())


def test_a_step_that_cannot_be_done_ends_the_steps_and_says_why(app):
    seen = use(app, "/login.html", [step("click", "Create account"), step("type", "Email", "x"), step("click", "Sign in")])

    assert '1. click Create account: FAILED. Nothing on the page matches "Create account".' in seen.text
    assert "The 2 step(s) after it were not tried." in seen.text and seen.image  # the picture shows the page as it was then


def test_the_keyboard_walk_says_where_tab_goes_and_whether_focus_shows(app):
    seen = use(app, "/login.html", [step("tab", "", "6")])
    walk = next(line for line in seen.text.splitlines() if line.startswith("1. tab"))

    assert '1. <a> "Home" (focus is shown)' in walk and '2. <input> "email" (focus is shown)' in walk and '3. <input password> "password" (focus is shown)' in walk
    assert '5. <button> "Sign in" (focus is shown)' in walk and '6. <a> "Help" (NO VISIBLE FOCUS)' in walk


def test_a_page_can_be_seen_as_it_prints(app):
    use(app, "/login.html", SIGN_IN)
    screen, paper = use(app, "/account.html"), use(app, "/account.html", printed=True)

    assert screen.image != paper.image  # the heading is gone and the printed note is there


def test_a_file_is_opened_with_no_server_and_only_inside_the_workspace(app, monkeypatch, tmp_path_factory):
    monkeypatch.setattr(dev_server, "SERVERS", {})  # nothing is running
    seen = use(app, "file:index.html", [step("click", "Account"), step("wait", "", "Signed out")])

    assert seen.text.startswith("The page is now file://") and "account.html" in seen.text.splitlines()[0]
    assert '2. wait "Signed out": done' in seen.text

    outside = tmp_path_factory.mktemp("elsewhere") / "secret.html"
    outside.write_text("<h1>Not yours</h1>")

    with pytest.raises(PermissionError, match="a file must be inside your workspace"):
        use(app, f"file:../{outside.parent.name}/secret.html")

    with pytest.raises(FileNotFoundError, match="nothing.html is not a file in your workspace"):
        use(app, "file:nothing.html")

    (app / "sneaky.html").write_text(f"<!doctype html><title>Sneaky</title><iframe src='{outside.as_uri()}'></iframe><img src='{outside.as_uri()}'>")

    assert any("secret.html failed" in line for line in use(app, "file:sneaky.html").text.splitlines())  # a page of the workspace cannot pull in a file from outside it


def test_only_the_agents_own_server_can_be_used(app):
    seen = use(app, "/login.html", [step("goto", "/account.html")])

    assert "1. goto /account.html: done" in seen.text

    with pytest.raises(RuntimeError, match="No server is called other"):
        asyncio.run(dev_server.use_app(app, "other", "/", []))


def test_too_many_steps_are_refused_and_the_tool_asks_for_everything(app):
    with pytest.raises(ValueError, match="At most 30 steps at a time"):
        use(app, "/login.html", [step("press", "", "Tab")] * 31)

    tool = dev_server.use_app_tool(app)

    assert tool.parameters["required"] == ["server", "path", "steps", "width", "full_page", "print", "fresh"] and tool.permission == "screenshot"
    assert tool.parameters["properties"]["steps"]["items"]["required"] == ["action", "target", "text"]
