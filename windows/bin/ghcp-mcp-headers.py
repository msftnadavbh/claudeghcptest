"""Desktop headersHelper for Windows: stdout is one JSON object; diagnostics never include secrets.

Invoked by Claude Desktop as: python.exe -B ghcp-mcp-headers.py C:\\path\\to\\gh.exe
"""
import json
import os
import subprocess
import sys


def main():
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        raise ValueError("expected the absolute gh executable path")
    result = subprocess.run(
        [sys.argv[1], "auth", "token", "--hostname", "github.com"],
        capture_output=True, text=True, timeout=20, check=False,
        stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    token = result.stdout.strip()
    if result.returncode or not token or any(c.isspace() or ord(c) < 33 or ord(c) == 127 for c in token):
        raise ValueError("gh did not return a single valid token")
    print(json.dumps({"Authorization": "Bearer " + token}, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("ghcp-mcp-headers: credential acquisition failed", file=sys.stderr)
        sys.exit(1)
