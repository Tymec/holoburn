"""Run the HoloBurn app under a real uvicorn server in a thread (M4.6 §11.9), for streaming tests.

    with LiveServer(server.app) as live:
        httpx.post(live.url + "/mcp", ...)

TestClient buffers whole responses and has no real socket, so it cannot test SSE streaming or
client disconnects; this can. lifespan is off: use a TestClient fixture for startup work.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Iterator

import uvicorn


class LiveServer:
    def __init__(self, app: Any, host: str = "127.0.0.1"):
        self.config = uvicorn.Config(app, host=host, port=0, lifespan="off", log_level="warning", access_log=False)
        self.server = uvicorn.Server(self.config)
        self.thread = threading.Thread(target=self.server.run, name="live-uvicorn", daemon=True)
        self.url = ""

    def start(self) -> "LiveServer":
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if time.monotonic() > deadline or not self.thread.is_alive():
                raise RuntimeError("uvicorn did not start")
            time.sleep(0.02)
        port = self.server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://{self.config.host}:{port}"
        return self

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)

    def __enter__(self) -> "LiveServer":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()


def sse_events(response: Any) -> Iterator[dict[str, Any]]:
    """Parse an httpx streaming response as SSE. Yields each `data:` JSON message, and comments as
    {"_comment": text}."""
    data: list[str] = []
    for line in response.iter_lines():
        if line == "":
            if data:
                yield json.loads("\n".join(data))
                data = []
            continue
        if line.startswith(":"):
            yield {"_comment": line[1:].strip()}
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        yield json.loads("\n".join(data))
