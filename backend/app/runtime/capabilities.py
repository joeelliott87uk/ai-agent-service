TOOL_USE = "tool_use"
IMAGE_GENERATION = "image_generation"
VISION = "vision"
WEB_SEARCH = "web_search"


def capabilities_for(kind, provider_capabilities=()):
    if kind != "chat":
        return ()

    return tuple(sorted({TOOL_USE, *provider_capabilities}))