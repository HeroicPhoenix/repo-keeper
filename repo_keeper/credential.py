"""Non-persistent credential helper invoked only for authenticated Git calls."""
import os
import sys
from pathlib import Path

if __name__ == "__main__" and sys.argv[1:] == ["get"]:
    request = dict(line.rstrip("\n").split("=", 1) for line in sys.stdin if "=" in line)
    if request.get("protocol") == "https" and request.get("host") == "github.com":
        password = Path(os.environ["RK_TOKEN_PATH"]).read_text().strip()
        if password and password.isascii() and not any(c.isspace() for c in password):
            print("username=x-access-token")
            print("password=" + password)
