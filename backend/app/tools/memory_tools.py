from app.runtime.types import Tool


def remember_tool(notebook):
    async def remember(text):
        _, created = notebook.add(text, "agent")

        return "Saved." if created else "Already saved."

    return Tool(
        name="remember",
        description="Save one short fact worth keeping for future chats, such as a preference or a decision.",
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "The fact to keep, in one short sentence."},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        function=remember,
    )


def recall_tool(notebook):
    async def recall(query):
        found = notebook.search(query)

        return "\n".join(f"- {line}" for line in found) if found else "Nothing found."

    return Tool(
        name="recall",
        description="Search your saved notes and earlier chats for a topic.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "A few keywords to look for."},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        function=recall,
    )