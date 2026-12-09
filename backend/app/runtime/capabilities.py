TOOL_USE = "tool_use"
IMAGE_GENERATION = "image_generation"


def capabilities_for(kind, provider_capabilities=()):
    if kind != "chat":
        return ()

    return tuple(sorted({TOOL_USE, *provider_capabilities}))
