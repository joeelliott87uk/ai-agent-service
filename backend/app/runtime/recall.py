from sqlalchemy import select
from sqlalchemy.orm import Session

from app.persistence.models import RunMessage
from app.runtime.types import Tool

RECALL_CHARS = 8_000  # how much comes back in one call, so a recalled log cannot flood the conversation again


def recall_output_tool(engine, run_id):
    """Gives the model back the whole of an older tool result that was shortened to save space. The saved copy is never shortened."""

    def recall(step, start):
        with Session(engine) as own:
            row = own.scalar(select(RunMessage).where(RunMessage.run_id == run_id, RunMessage.seq == step))

        if row is None:
            raise ValueError(f"There is no step {step} in this run.")

        if row.data.get("role") != "tool":
            raise ValueError(f"Step {step} is not a tool result. Use the step number given in the note on a shortened result.")

        text = row.data.get("content") or ""
        start = max(int(start or 0), 0)
        part = text[start:start + RECALL_CHARS]
        left = len(text) - start - len(part)

        if not part:
            return f"Nothing more: step {step} has {len(text)} characters."

        return part + (f"\n[{left} more characters. Call again with start {start + len(part)} for the next part.]" if left > 0 else "")

    return Tool(
        name="recall_output",
        description=(
            "Get back the full text of an older tool result that was shortened to save space. The note on the shortened result gives its step number. "
            f"Long results come back in parts of {RECALL_CHARS} characters: use start to read on."
        ),
        parameters={
            "type": "object",
            "properties": {
                "step": {"type": "integer", "description": "The step number from the note on the shortened result."},
                "start": {"type": "integer", "description": "The character to start from, or 0 for the beginning."},
            },
            "required": ["step", "start"],
            "additionalProperties": False,
        },
        function=recall,
        permission="read_file",
    )