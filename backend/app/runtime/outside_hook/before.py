"""Run by an outside coding tool before it changes a file, when the tool can be told to run something first. It passes
what the tool is about to do to this app and stops the step when the app says no. It uses nothing but Python itself, so
it runs wherever the app does.

Given the address to ask as its one argument, and the step as JSON on standard input, it ends with 0 to let the step go
ahead and 2, with the reason on standard error, to stop it. A step it could not ask about is stopped: a lock the owner
set is not skipped because the app could not be reached."""
import json
import sys
import urllib.request


def main():
    try:
        request = urllib.request.Request(sys.argv[1], data=sys.stdin.buffer.read(), headers={"Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # the app is on this computer: never by way of a proxy

        with opener.open(request, timeout=20) as answer:
            said = json.loads(answer.read().decode("utf-8"))
    except Exception as error:
        print(f"The Code window could not be asked whether this step is allowed ({error}). Nothing was changed.", file=sys.stderr)
        return 2

    if said.get("allow"):
        return 0

    print(said.get("reason") or "The owner's project does not allow this step.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
