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
    assert tool.parameters["required"] == ["url", "full_page"]
    assert not tool.needs_approval


def test_the_model_gets_the_picture_on_its_next_turn():
    async def shoot(url, full_page):
        return PNG, url, "Example"

    async def look(url, full_page):
        return await screenshot(url, full_page, shoot)

    tool = screenshot_tool(look)
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="screenshot", arguments={"url": "https://example.com", "full_page": False})]),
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