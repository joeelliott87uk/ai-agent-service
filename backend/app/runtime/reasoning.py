from contextvars import ContextVar

# The reasoning level the agent being run has chosen, or None for the model's own default. Every provider reads it
# when it makes a request, so the loop and the tools do not need to know about it
chosen = ContextVar("reasoning_level", default=None)


def current(supported):
    """The chosen level when this model offers it, otherwise None."""
    level = chosen.get()

    return level if level in tuple(supported) else None