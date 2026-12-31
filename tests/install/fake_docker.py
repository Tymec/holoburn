"""A stand-in for the docker command, for the installer tests. What it does is set by FAKE_* variables.

`compose up` starts a tiny web server on the port the installer chose, so that the real checks
(is the port taken, does the app answer) run against something real.
"""

import http.server
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path


class Ok(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def log_message(self, *args):
        pass


def settings() -> dict:
    env = Path(".env")
    lines = env.read_text().splitlines() if env.is_file() else []
    return dict(line.split("=", 1) for line in lines if "=" in line)


def published() -> str:
    value = settings().get("HOLOBURN_PUBLISH", "8765")
    return value if ":" in value else f"0.0.0.0:{value}"


def listening(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def main(args: list[str]) -> int:
    state = Path(os.environ["FAKE_STATE"])
    env = os.environ.get
    with (state / "calls.log").open("a") as log:
        log.write(json.dumps({"args": args, "cwd": os.getcwd()}) + "\n")
    if args[:2] == ["compose", "version"]:
        return 1 if env("FAKE_NO_COMPOSE") else 0
    if args[0] == "version":
        if env("FAKE_DOWN"):
            print(env("FAKE_DOWN"), file=sys.stderr)
            return 1
        print("27.0.0")
    elif args[0] == "info":
        print(env("FAKE_OSTYPE", "linux") if "OSType" in args[-1] else env("FAKE_OS", "Debian GNU/Linux 13"))
    elif args[0] == "inspect":
        if not env("FAKE_EXISTING"):
            return 1
        if "--format" in args:
            print(env("FAKE_EXISTING"))
    elif args[:2] == ["compose", "ps"]:
        if (state / "pid").exists():
            print("abc123")
    elif args[:2] == ["compose", "pull"]:
        return 1 if env("FAKE_PULL_FAIL") else 0
    elif args[:2] == ["compose", "up"]:
        if env("FAKE_NO_APP"):
            return 0
        port = int(published().rsplit(":", 1)[1])
        if (state / "pid").exists() and listening(port):
            return 0
        flags = {"creationflags": 0x00000008} if os.name == "nt" else {"start_new_session": True}
        server = subprocess.Popen([sys.executable, __file__, "serve", str(port)], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
        (state / "pid").write_text(str(server.pid))
        for _ in range(100):
            if listening(port):
                return 0
            time.sleep(0.1)
        return 1
    elif args[:2] == ["compose", "port"]:
        print(published())
    elif args[:2] == ["compose", "logs"]:
        print("fake log line")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["serve"]:
        http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[2])), Ok).serve_forever()
    sys.exit(main(sys.argv[1:]))
