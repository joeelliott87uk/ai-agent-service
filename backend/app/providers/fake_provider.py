from app.runtime.types import ModelReply


class FakeProvider:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    async def complete(self, messages, tools):
        self.calls.append(list(messages))
        return self.replies.pop(0)