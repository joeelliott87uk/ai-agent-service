"""A small tool server for the tests: it speaks the Model Context Protocol over its input and output, like a real one."""
import json
import os
import sys

TOOLS = [
    {"name": "search", "description": "Find operations.", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}, "annotations": {"readOnlyHint": True}},
    {"name": "execute-write", "description": "Run one operation that changes something.", "inputSchema": {"type": "object", "properties": {"operation": {"type": "string"}, "params": {"type": "object"}}}},
    {"name": "execute-destructive", "description": "Run one operation that removes something.", "inputSchema": {"type": "object", "properties": {"operation": {"type": "string"}}}, "annotations": {"destructiveHint": True}},
]

print("starting up", file=sys.stderr)
print("not json, a stray line", flush=True)

for line in sys.stdin:
    message = json.loads(line)
    method, number = message.get("method"), message.get("id")

    if number is None:
        continue

    if method == "initialize":
        result = {"protocolVersion": message["params"]["protocolVersion"], "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": TOOLS[:2], "nextCursor": "more"} if not message["params"].get("cursor") else {"tools": TOOLS[2:]}
    elif method == "tools/call":
        name, given = message["params"]["name"], message["params"]["arguments"]

        if given.get("operation") == "explode":
            result = {"content": [{"type": "text", "text": "No such operation."}], "isError": True}
        elif given.get("operation") == "whoami":
            result = {"content": [{"type": "text", "text": f"token {os.environ.get('FAKE_API_TOKEN', 'none')}"}]}
        else:
            result = {"content": [{"type": "text", "text": f"{name} did {json.dumps(given, sort_keys=True)}"}]}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": number, "error": {"code": -32601, "message": f"Unknown method {method}"}}), flush=True)
        continue

    print(json.dumps({"jsonrpc": "2.0", "id": number, "result": result}), flush=True)
