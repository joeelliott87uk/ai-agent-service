class FakeProvider:
    def __init__(self, replies, models=None):
        self.replies = list(replies)
        self.models = models or []
        self.calls = []
        self.systems = []

    async def complete(self, messages, tools, system=None):
        self.calls.append(list(messages))
        self.systems.append(system)
        return self.replies.pop(0)

    async def list_models(self):
        return self.models