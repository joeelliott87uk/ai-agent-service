import json


tools = [
    {
        "type": "function", 
        "name": "read_file",
        "strict": True, 
        "description": "Read a text file from disk and return its contents. Use this when the user asks about a file.",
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
    with open(path, encoding="utf-8") as f:
        content = f.read()

    return content