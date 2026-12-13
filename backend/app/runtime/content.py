from contextvars import ContextVar

# Whether the agent being run is one for adult content, on a model that allows it. A provider with a content filter of
# its own reads this when it makes a request, so the loop and the tools do not need to know about it
adult = ContextVar("adult_content", default=False)
