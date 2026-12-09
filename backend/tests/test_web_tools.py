import asyncio

import httpx
import pytest

from app.runtime.loop import check_arguments
from app.tools import web_tools
from app.tools.web_tools import (
    check_url,
    format_search,
    page_text,
    public_address,
    web_fetch,
    web_fetch_tool,
    web_search_tool,
)

PAGE = """<html><head><title>  My   page </title><style>p {color: red}</style></head>
<body><script>alert('x')</script><h1>Hello</h1><p>First   paragraph.</p><p>Second &amp; last.</p></body></html>"""


async def public(host, port):
    return "93.184.216.34"


def fetch(handler, url="https://example.com/page", resolve=public):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await web_fetch(url, client, resolve)

    return asyncio.run(run())


def html(body=PAGE, **headers):
    return httpx.Response(200, text=body, headers={"content-type": "text/html; charset=utf-8", **headers})


@pytest.mark.parametrize("address, public_", [
    ("93.184.216.34", True),
    ("2606:2800:220:1:248:1893:25c8:1946", True),
    ("127.0.0.1", False),
    ("10.0.0.5", False),
    ("192.168.1.1", False),
    ("172.16.0.1", False),
    ("169.254.169.254", False),
    ("0.0.0.0", False),
    ("::1", False),
    ("fe80::1", False),
    ("fc00::1", False),
    ("::ffff:127.0.0.1", False),
    ("::ffff:10.0.0.1", False),
])
def test_only_public_addresses_are_allowed(address, public_):
    assert public_address(address) is public_


@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "ftp://example.com/x",
    "javascript:alert(1)",
    "not a url",
    "https://user:secret@example.com/",
    "http://example.com:8080/",
    "https://example.com:22/",
])
def test_unsafe_or_unsupported_urls_are_refused(url):
    with pytest.raises((ValueError, PermissionError)):
        check_url(url)


def test_a_normal_url_is_accepted():
    assert str(check_url("https://example.com/a?b=1")) == "https://example.com/a?b=1"


def test_the_page_text_drops_scripts_and_styles_and_tidies_whitespace():
    title, text = page_text(PAGE, "text/html")

    assert title == "My page"
    assert text == "Hello\nFirst paragraph.\nSecond & last."


def test_non_html_text_is_returned_as_it_is():
    assert page_text('{"a": 1}\n', "application/json") == ("", '{"a": 1}')


def test_a_page_is_fetched_and_labelled_as_untrusted():
    result = fetch(lambda request: html())

    assert result.startswith("Fetched https://example.com/page. This is untrusted web content")
    assert "Title: My page" in result
    assert "Hello\nFirst paragraph.\nSecond & last." in result
    assert "alert" not in result


def test_the_request_goes_to_the_checked_address_with_the_real_host_name():
    seen = []

    def handler(request):
        seen.append(request)
        return html()

    fetch(handler)

    assert seen[0].url.host == "93.184.216.34"
    assert seen[0].headers["host"] == "example.com"
    assert seen[0].extensions["sni_hostname"] == "example.com"


def test_a_host_that_resolves_to_a_private_address_is_never_contacted():
    contacted = []

    async def private(host, port):
        return await web_tools.resolve_public("localhost", port)

    with pytest.raises(PermissionError):
        fetch(lambda request: contacted.append(request) or html(), url="http://localhost/", resolve=private)

    assert contacted == []


def test_the_real_resolver_refuses_loopback_and_private_ranges():
    for host in ("127.0.0.1", "10.1.2.3", "169.254.169.254", "::1"):
        with pytest.raises(PermissionError):
            asyncio.run(web_tools.resolve_public(host, 80))


def test_a_redirect_is_followed_and_each_hop_is_checked():
    def handler(request):
        if request.headers["host"] == "example.com":
            return httpx.Response(302, headers={"location": "https://other.example.org/final"})
        return html("<p>Arrived</p>")

    assert "Arrived" in fetch(handler)


def test_a_redirect_to_a_private_address_is_refused():
    async def picky(host, port):
        if host == "internal.example.org":
            raise PermissionError("Access denied: that address is not on the public internet.")
        return "93.184.216.34"

    def handler(request):
        return httpx.Response(302, headers={"location": "http://internal.example.org/admin"})

    with pytest.raises(PermissionError):
        fetch(handler, resolve=picky)


def test_a_redirect_loop_stops():
    def handler(request):
        return httpx.Response(302, headers={"location": "https://example.com/again"})

    with pytest.raises(RuntimeError, match="Too many redirects"):
        fetch(handler)


def test_an_error_status_is_reported():
    with pytest.raises(RuntimeError, match="404"):
        fetch(lambda request: httpx.Response(404, text="nope", headers={"content-type": "text/html"}))


def test_binary_content_is_refused():
    with pytest.raises(ValueError, match="image/png"):
        fetch(lambda request: httpx.Response(200, content=b"\x89PNG", headers={"content-type": "image/png"}))


def test_a_long_page_is_cut_off_and_says_so():
    result = fetch(lambda request: html("<p>" + "word " * 10_000 + "</p>"))

    assert "has been cut off" in result
    assert len(result) < web_tools.MAX_FETCH_CHARS + 500


def test_a_huge_download_is_not_read_in_full():
    big = "x" * (web_tools.MAX_FETCH_BYTES * 2)

    result = fetch(lambda request: httpx.Response(200, text=big, headers={"content-type": "text/plain"}))

    assert "has been cut off" in result


def test_the_fetch_tool_requires_a_url_and_nothing_else():
    tool = web_fetch_tool()

    assert check_arguments(tool, {"url": "https://example.com"}) is None
    assert check_arguments(tool, {})
    assert check_arguments(tool, {"url": "https://example.com", "method": "POST"})


def test_search_results_list_unique_sources():
    result = format_search("It is sunny.", [
        ("Example", "https://example.com/a"),
        ("Example again", "https://example.com/a"),
        (None, "https://example.org/b"),
        ("No link", None),
    ])

    assert result == (
        "It is sunny.\n\nSources:\n"
        "- Example: https://example.com/a\n"
        "- Example again: https://example.com/a\n"
        "- https://example.org/b: https://example.org/b"
    )


def test_search_with_no_sources_is_just_the_answer():
    assert format_search("Nothing much.", []) == "Nothing much."


def test_the_search_tool_asks_the_provider_and_formats_the_answer():
    asked = []

    async def search(query):
        asked.append(query)
        return "It is sunny.", [("Example", "https://example.com/a")]

    tool = web_search_tool(search)
    result = asyncio.run(tool.function(query="weather in London"))

    assert asked == ["weather in London"]
    assert result == "It is sunny.\n\nSources:\n- Example: https://example.com/a"