from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2] / "workspace"
WORKSPACE.mkdir(exist_ok=True)

tools = [
    {
        "type": "function", 
        "name": "read_file",
        "strict": True, 
        "description": "Read a text file from the workspace folder and return its contents. Paths are relative to the workspace, for example notes.txt. Use this when the user asks about a file.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "this is the path of the file to read.",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    
    {
        "type": "image_generation", 
        "model": "gpt-image-2.6-flare",
    },
]

def read_file(path):
    target = (WORKSPACE / path).resolve()

    if not target.is_relative_to(WORKSPACE):
        raise PermissionError("Access denied: files must be inside the workspace folder.")

    with open(target, encoding="utf-8") as f:
        return f.read()