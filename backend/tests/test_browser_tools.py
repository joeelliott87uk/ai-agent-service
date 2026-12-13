import asyncio
import base64

import pytest

from app.runtime.loop import run_loop
from app.runtime.types import ModelReply, ToolCall
from app.providers.fake_provider import FakeProvider
from app.tools.browser_tools import allow_request, guard, screenshot, screenshot_tool

PNG = b"\x89PNG fake"


async def public(host, port):
    return "93.184.216.34"


async def private(host, port):
    raise PermissionError("Access denied: that address is not on the public internet.")


def run(coroutine):
    return asyncio.run(coroutine)


def test_public_pages_are_allowed():
    run(allow_request("https://example.com/page", public))


@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "ftp://example.com/x",
    "http://user:pass@example.com/",
    "https://example.com:8443/",
    "javascript:alert(1)",
])
def test_unsafe_addresses_are_refused_before_any_lookup(url):
    with pytest.raises((ValueError, PermissionError)):
        run(allow_request(url, public))


def test_private_hosts_are_refused():
    with pytest.raises(PermissionError):
        run(allow_request("http://localhost/", private))


def test_inline_data_is_allowed_because_it_touches_no_network():
    run(allow_request("data:text/plain,hello", private))


class FakeRoute:
    def __init__(self, url):
        self.request = type("Request", (), {"url": url})()
        self.outcome = None

    async def continue_(self):
        self.outcome = "continued"

    async def abort(self, reason):
        self.outcome = f"aborted: {reason}"


def test_every_request_the_page_makes_is_checked_not_only_the_first():
    allowed, blocked = FakeRoute("https://cdn.example.com/a.js"), FakeRoute("http://192.168.0.1/admin")

    async def scenario():
        async def resolve(host, port):
            if host == "192.168.0.1":
                raise PermissionError("private")
            return "93.184.216.34"

        await guard(resolve)(allowed)
        await guard(resolve)(blocked)

    run(scenario())

    assert allowed.outcome == "continued"
    assert blocked.outcome == "aborted: blockedbyclient"


def test_a_lookup_that_fails_for_any_reason_blocks_the_request():
    route = FakeRoute("https://example.com/x")

    async def broken(host, port):
        raise OSError("dns exploded")

    run(guard(broken)(route))

    assert route.outcome == "aborted: blockedbyclient"


def test_the_picture_goes_to_the_user_and_to_the_model():
    async def shoot(url, full_page):
        return PNG, "https://example.com/", "Example"

    result = run(screenshot("https://example.com", False, shoot))

    assert base64.b64decode(result.image) == PNG
    assert result.look is True
    assert "Example" in result.text and "untrusted" in result.text


def test_the_screenshot_tool_asks_for_a_url_and_whether_to_take_the_whole_page():
    tool = screenshot_tool()

    assert tool.name == "screenshot"
    assert tool.parameters["required"] == ["url", "full_page", "width"]
    assert not tool.needs_approval


def test_the_model_gets_the_picture_on_its_next_turn():
    async def shoot(url, full_page):
        return PNG, url, "Example"

    async def look(url, full_page, width=0):
        return await screenshot(url, full_page, shoot)

    tool = screenshot_tool(look)
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="screenshot", arguments={"url": "https://example.com", "full_page": False, "width": 0})]),
        ModelReply(message="It is a plain page"),
    ])

    result = run(run_loop(provider, [{"role": "user", "content": "look"}], [tool]))

    second_turn = provider.calls[1]
    assert second_turn[-1]["role"] == "user"
    assert second_turn[-1]["images"] == [base64.b64encode(PNG).decode()]
    assert result.text == "It is a plain page"
    assert result.image == base64.b64encode(PNG).decode()


def test_a_tool_result_without_look_adds_nothing_for_the_model():
    from app.runtime.types import Tool, ToolResult

    tool = Tool(
        name="draw", description="d", parameters={"type": "object"},
        function=lambda: ToolResult(text="drawn", image="abc"),
    )
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="draw", arguments={})]),
        ModelReply(message="done"),
    ])

    run(run_loop(provider, [{"role": "user", "content": "go"}], [tool]))

    assert provider.calls[1][-1]["role"] == "tool"

def test_a_computer_without_the_browser_package_says_exactly_what_to_run(monkeypatch):
    import sys

    from app.tools import browser_tools

    monkeypatch.setitem(sys.modules, "playwright.async_api", None)  # importing it now fails, as on a computer where it was never installed

    with pytest.raises(RuntimeError) as refused:
        run(browser_tools.capture("https://example.com"))

    assert "python -m pip install playwright" in str(refused.value) and "python -m playwright install chromium" in str(refused.value)
    assert "do not install a browser of your own" in str(refused.value)


def test_the_app_can_tell_at_startup_whether_screenshots_will_work(monkeypatch):
    import importlib.util

    from app.tools import browser_tools

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    assert browser_tools.missing() == browser_tools.NO_PLAYWRIGHT

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    assert browser_tools.missing() is None


def test_a_page_can_be_looked_at_as_a_phone_shows_it():
    from app.tools.browser_tools import window

    seen = []

    async def shoot(url, full_page, width=None):
        seen.append(width)

        return PNG, url, ""

    run(screenshot("https://example.com", True, shoot, width=390))
    run(screenshot("https://example.com", True, shoot))

    assert seen == [390, None]
    assert window() == {"width": 1280, "height": 800} and window(390)["width"] == 390 and window(5) == {"width": 320, "height": 800}


def test_where_the_servers_loop_cannot_start_a_browser_the_look_is_done_on_a_loop_that_can(monkeypatch):
    import threading

    from app.tools import browser_tools

    seen = {}

    async def open_page(url, full_page, resolve, local_port, width):
        seen.update(thread=threading.get_ident(), loop=asyncio.get_running_loop(), asked=(url, full_page, local_port, width))

        return PNG, url, "Example"

    async def look():
        seen["server_loop"] = asyncio.get_running_loop()

        return await browser_tools.capture("https://example.com", True, local_port=5173, width=390)

    monkeypatch.setattr(browser_tools, "needs_own_loop", lambda: True)  # as on Windows with --reload
    monkeypatch.setattr(browser_tools, "open_page", open_page)

    assert run(look()) == (PNG, "https://example.com", "Example")
    assert seen["thread"] != threading.get_ident() and seen["loop"] is not seen["server_loop"] and seen["loop"].is_closed()
    assert seen["asked"] == ("https://example.com", True, 5173, 390)


def test_a_server_whose_loop_can_start_a_browser_uses_it_directly(monkeypatch):
    import threading

    from app.tools import browser_tools

    seen = {}

    async def open_page(url, full_page, resolve, local_port, width):
        seen["thread"] = threading.get_ident()

        return PNG, url, ""

    monkeypatch.setattr(browser_tools, "open_page", open_page)
    run(browser_tools.capture("https://example.com"))

    assert seen["thread"] == threading.get_ident() and browser_tools.needs_own_loop.__doc__
