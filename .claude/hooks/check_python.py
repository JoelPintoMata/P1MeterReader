"""Runs after Claude edits a file. If it is Python and no longer compiles, Claude is told at once.

Claude Code passes the tool call as JSON on stdin. Exit code 2 sends what is
printed on stderr back to Claude, so it fixes the mistake before going on.
"""
import json
import sys

call = json.load(sys.stdin)
path = (call.get("tool_input") or {}).get("file_path", "")
if path.endswith(".py"):
    try:
        with open(path, encoding="utf-8") as file:
            compile(file.read(), path, "exec")
    except (SyntaxError, ValueError) as exc:
        print(f"{path} does not compile: {exc}", file=sys.stderr)
        sys.exit(2)
