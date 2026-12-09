from app.runtime.capabilities import IMAGE_GENERATION, TOOL_USE, VISION, WEB_SEARCH, capabilities_for
from app.tools.catalog import CATALOG, build_tools, tool_names


class Plain:
    pass


class WithImages:
    capabilities = frozenset({IMAGE_GENERATION})

    async def generate_image(self, prompt):
        return b""


class WithSearch:
    capabilities = frozenset({WEB_SEARCH})

    async def search(self, query):
        return "", []


def test_chat_models_can_use_tools_and_get_what_their_provider_adds():
    assert capabilities_for("chat") == (TOOL_USE,)
    assert capabilities_for("chat", {IMAGE_GENERATION}) == (IMAGE_GENERATION, TOOL_USE)


def test_other_kinds_of_model_have_no_agent_capabilities():
    assert capabilities_for("image", {IMAGE_GENERATION}) == ()
    assert capabilities_for("embedding") == ()


def test_every_tool_names_a_capability_that_something_can_provide():
    assert {spec.requires for spec in CATALOG} <= {TOOL_USE, IMAGE_GENERATION, VISION, WEB_SEARCH}
    assert tool_names() == ["read_file", "write_file", "web_fetch", "web_search", "generate_image", "remember", "recall", "github_read", "github_issues", "open_pull_request", "screenshot", "run_command"]


def test_a_provider_gets_only_the_tools_its_capabilities_allow():
    assert [tool.name for tool in build_tools(Plain())] == ["read_file", "write_file", "web_fetch", "github_read", "github_issues", "open_pull_request", "run_command"]
    assert [tool.name for tool in build_tools(WithSearch())] == ["read_file", "write_file", "web_fetch", "web_search", "github_read", "github_issues", "open_pull_request", "run_command"]
    assert [tool.name for tool in build_tools(WithImages())] == ["read_file", "write_file", "web_fetch", "generate_image", "github_read", "github_issues", "open_pull_request", "run_command"]