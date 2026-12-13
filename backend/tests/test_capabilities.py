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


EVERY_TOOL = ["read_file", "write_file", "web_fetch", "web_search", "generate_image", "github_read", "github_issues", "open_pull_request", "screenshot", "run_command"]


def test_the_catalogue_is_the_same_list_for_everyone():
    assert tool_names() == ["read_file", "write_file", "web_fetch", "web_search", "generate_image", "remember", "recall", "github_read", "github_issues", "open_pull_request", "screenshot", "run_command"]
    assert not hasattr(CATALOG[0], "requires")  # no tool is tied to something a model must be able to do


def test_every_model_gets_every_tool_whatever_it_can_do_itself():
    for provider in (Plain(), WithSearch(), WithImages()):
        assert [tool.name for tool in build_tools(provider)] == EVERY_TOOL


def test_a_model_that_says_nothing_about_itself_is_taken_to_be_able():
    from app.runtime import abilities

    assert abilities.has(Plain(), VISION) and abilities.has(WithSearch(), WEB_SEARCH) and not abilities.has(WithSearch(), VISION)


def test_an_account_with_nothing_to_borrow_from_says_what_is_missing(monkeypatch):
    import asyncio

    import pytest

    from app.providers import registry
    from app.runtime import abilities

    class Nothing:
        capabilities = frozenset()

        async def list_models(self):
            return []

    monkeypatch.setattr(registry, "PROVIDERS", {"none": Nothing})
    registry.clear_cache()

    with pytest.raises(RuntimeError, match="No model on this account can search the web"):
        asyncio.run(abilities.search(Nothing(), "anything"))

    with pytest.raises(RuntimeError, match="No model on this account can make images"):
        asyncio.run(abilities.make_image(Nothing(), "anything"))

    assert asyncio.run(abilities.in_words(["picture"])) == abilities.NO_EYES
    registry.clear_cache()
