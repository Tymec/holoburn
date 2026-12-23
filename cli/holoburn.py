#!/usr/bin/env python3
"""holoburn: a thin command-line client for the HoloBurn REST API.

One file, standard library only, Python 3.11+. Download it and run it, or install it
with `pipx install ./cli`.

It authenticates with a Script (REST) key made in HoloBurn under Settings > Assistants.
Server URL and key come from --url / --key, then HOLOBURN_URL / HOLOBURN_KEY, then the
config file written by `holoburn login`.

Exit codes:
  0  ok
  1  the server refused the request, or another error
  2  bad usage
  3  cannot reach the server
  4  the key was rejected (401/403)
  5  a job failed or was cancelled
  6  a burn was not approved (denied, expired, superseded or timed out)
  7  burn dry run found problems
"""

from __future__ import annotations

import argparse
import getpass
import http.client
import json
import os
import secrets
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Iterable, Iterator

__version__ = "0.1.0"

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_CONNECT, EXIT_AUTH, EXIT_JOB, EXIT_NOT_APPROVED, EXIT_NOT_READY = 0, 1, 2, 3, 4, 5, 6, 7
CHUNK = 1024 * 1024
TERMINAL_JOB = ("done", "failed", "cancelled")
TERMINAL_BURN = ("approved", "denied", "expired", "superseded")
DEFAULT_URL = "http://localhost:8765"


class CliError(Exception):
    def __init__(self, message: str, code: int = EXIT_ERROR):
        super().__init__(message)
        self.code = code


def info(msg: str) -> None:
    """Progress and notes go to stderr, so stdout stays clean for scripts."""
    print(msg, file=sys.stderr, flush=True)


# ───────────────────────── config ─────────────────────────


def config_path() -> Path:
    if os.environ.get("HOLOBURN_CONFIG"):
        return Path(os.environ["HOLOBURN_CONFIG"])
    base = os.environ.get("XDG_CONFIG_HOME") or (os.environ.get("APPDATA") if os.name == "nt" else None) or str(Path.home() / ".config")
    return Path(base) / "holoburn" / "config.json"


def load_config() -> dict[str, Any]:
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict[str, Any]) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(cfg, indent=2) + "\n")
    os.chmod(path, 0o600)  # also when the file already existed with looser rights
    return path


def resolve_target(args: argparse.Namespace) -> tuple[str, str]:
    cfg = load_config()
    url = args.url or os.environ.get("HOLOBURN_URL") or cfg.get("url") or DEFAULT_URL
    key = args.key or os.environ.get("HOLOBURN_KEY") or cfg.get("key") or ""
    if "://" not in url:
        url = "http://" + url
    return url.rstrip("/"), key


# ───────────────────────── http ─────────────────────────


class Client:
    def __init__(self, url: str, key: str, timeout: float = 60.0):
        self.url, self.key, self.timeout = url, key, timeout
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise CliError(f"Not a valid server URL: {url}", EXIT_USAGE)
        self.scheme, self.host, self.port = parts.scheme, parts.hostname, parts.port
        self.prefix = parts.path.rstrip("/")

    def _conn(self) -> http.client.HTTPConnection:
        cls = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        return cls(self.host, self.port, timeout=self.timeout)

    def open(self, method: str, path: str, *, params: dict[str, Any] | None = None, json_body: Any = None,
             body: Iterable[bytes] | None = None, headers: dict[str, str] | None = None
             ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        """Send a request; return the connection and the response (caller reads and closes)."""
        if params:
            path += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        hdrs = {"Accept": "application/json", "User-Agent": f"holoburn-cli/{__version__}"}
        if self.key:
            hdrs["Authorization"] = f"Bearer {self.key}"
        data: Any = None
        if json_body is not None:
            data = json.dumps(json_body).encode()
            hdrs["Content-Type"] = "application/json"
            hdrs["Content-Length"] = str(len(data))
        elif body is not None:
            data = body
        hdrs.update(headers or {})
        conn = self._conn()
        try:
            conn.request(method, self.prefix + path, body=data, headers=hdrs)
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            raise CliError(f"Cannot reach {self.url}: {exc}", EXIT_CONNECT) from exc
        if 300 <= resp.status < 400:
            conn.close()
            raise CliError(f"{self.url} redirects to {resp.getheader('Location') or '(no address)'} (HTTP {resp.status}). "
                           "Use the address of HoloBurn itself, for example `holoburn login --url https://...`")
        return conn, resp

    def request(self, method: str, path: str, **kw: Any) -> Any:
        conn, resp = self.open(method, path, **kw)
        try:
            raw = resp.read()
        except (OSError, http.client.HTTPException) as exc:
            raise CliError(f"Connection lost: {exc}", EXIT_CONNECT) from exc
        finally:
            conn.close()
        if resp.status >= 400:
            raise http_error(resp.status, raw)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError as exc:
            raise CliError(f"The server sent something that is not JSON (is {self.url} a HoloBurn server?)") from exc


def http_error(status: int, raw: bytes) -> CliError:
    detail = ""
    try:
        d = json.loads(raw).get("detail")
        detail = d if isinstance(d, str) else json.dumps(d)
    except (ValueError, AttributeError):
        detail = raw[:200].decode("utf-8", "replace").strip()
    code = EXIT_AUTH if status in (401, 403) else EXIT_ERROR
    msg = f"HTTP {status}: {detail}" if detail else f"HTTP {status}"
    if status == 401:
        msg += " (use a Script (REST) key: run `holoburn login`)"
    return CliError(msg, code)


# ───────────────────────── streaming multipart upload ─────────────────────────


def _quote(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', "%22").replace("\r", "").replace("\n", "")


class Multipart:
    """A multipart/form-data body that reads files in chunks. Content-Length is known up front,
    so nothing is buffered and the server does not need chunked encoding."""

    def __init__(self, fields: list[tuple[str, str]], files: list[tuple[str, Path]], label: str = ""):
        self.boundary = "holoburn" + secrets.token_hex(12)
        self.label = label
        self.parts: list[tuple[bytes, Path | None]] = []
        b = self.boundary
        for name, value in fields:
            self.parts.append((f'--{b}\r\nContent-Disposition: form-data; name="{_quote(name)}"\r\n\r\n{value}\r\n'.encode(), None))
        for name, path in files:
            head = (f'--{b}\r\nContent-Disposition: form-data; name="{_quote(name)}"; filename="{_quote(path.name)}"\r\n'
                    "Content-Type: application/octet-stream\r\n\r\n").encode()
            self.parts.append((head, path))
        self.tail = f"--{b}--\r\n".encode()
        self.length = len(self.tail)
        for head, path in self.parts:
            self.length += len(head) + (path.stat().st_size + 2 if path else 0)

    @property
    def content_type(self) -> str:
        return f"multipart/form-data; boundary={self.boundary}"

    def __iter__(self) -> Iterator[bytes]:
        sent = 0
        progress = Progress(self.label, self.length)
        for head, path in self.parts:
            yield head
            if path is not None:
                with open(path, "rb") as fh:
                    while chunk := fh.read(CHUNK):
                        sent += len(chunk)
                        progress.update(sent)
                        yield chunk
                yield b"\r\n"
        yield self.tail
        progress.done()


class Progress:
    """Byte progress on stderr. Silent unless stderr is a terminal and the transfer is not tiny."""

    def __init__(self, label: str, total: int | None):
        self.label, self.total = label, total
        self.on = bool(label) and sys.stderr.isatty() and (total is None or total > 4 * CHUNK)
        self.last = 0.0

    def update(self, n: int) -> None:
        if not self.on or time.monotonic() - self.last < 0.25:
            return
        self.last = time.monotonic()
        pct = f" {n * 100 // self.total}%" if self.total else ""
        sys.stderr.write(f"\r{self.label}: {n / 1e6:.1f} MB{pct}   ")
        sys.stderr.flush()

    def done(self) -> None:
        if self.on:
            sys.stderr.write("\r" + " " * (len(self.label) + 24) + "\r")
            sys.stderr.flush()


def post_form(client: Client, path: str, fields: list[tuple[str, str]], files: list[tuple[str, Path]], label: str = "uploading") -> Any:
    for _, p in files:
        if not p.is_file():
            raise CliError(f"File not found: {p}", EXIT_USAGE)
    mp = Multipart(fields, files, label if files else "")
    return client.request("POST", path, body=mp, headers={"Content-Type": mp.content_type, "Content-Length": str(mp.length)})


# ───────────────────────── output ─────────────────────────


def emit(args: argparse.Namespace, data: Any, text: str | None = None) -> None:
    if args.json or text is None:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print(text)


def table(rows: list[list[str]], head: list[str]) -> str:
    rows = [head] + rows
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(head))]
    return "\n".join("  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip() for r in rows)


def human_size(n: Any) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    return "-"


# ───────────────────────── commands ─────────────────────────


def cmd_login(args: argparse.Namespace) -> int:
    cfg = load_config()
    url = args.url or os.environ.get("HOLOBURN_URL") or cfg.get("url") or ""
    if not url:
        url = input(f"Server URL [{DEFAULT_URL}]: ").strip() or DEFAULT_URL
    key = args.key or os.environ.get("HOLOBURN_KEY") or ""
    if not key:
        if not sys.stdin.isatty():
            key = sys.stdin.readline().strip()
        else:
            key = getpass.getpass("Script (REST) key: ").strip()
    if not key:
        raise CliError("No key given", EXIT_USAGE)
    ns = argparse.Namespace(url=url, key=key)
    url, key = resolve_target(ns)
    Client(url, key).request("GET", "/api/jobs")  # raises if the server or key is wrong
    path = save_config({"url": url, "key": key})
    info(f"Logged in to {url}. Saved to {path} (mode 0600).")
    return EXIT_OK


def cmd_logout(args: argparse.Namespace) -> int:
    path = config_path()
    cfg = load_config()
    if cfg.pop("key", None) is not None:
        save_config(cfg)
        info(f"Removed the saved key from {path}.")
    else:
        info("No saved key.")
    return EXIT_OK


def cmd_library_list(c: Client, args: argparse.Namespace) -> int:
    d = c.request("GET", "/api/library", params={"kind": args.kind, "q": args.query, "tag": args.tag})
    items = d.get("items", [])
    rows = [[i.get("id", ""), i.get("kind", ""), i.get("name", ""), ",".join(i.get("tags") or [])] for i in items]
    emit(args, d, table(rows, ["ID", "KIND", "NAME", "TAGS"]) if rows else "No items.")
    return EXIT_OK


def cmd_library_import(c: Client, args: argparse.Namespace) -> int:
    fields = [("name", args.name or ""), ("tags", args.tags or ""), ("notes", args.notes or ""), ("author", args.author or ""),
              ("source", "cli")]
    files = [("file", Path(args.file))]
    if args.texture:
        files.append(("texture_file", Path(args.texture)))
    d = post_form(c, "/api/library/import", fields, files)
    item = d.get("item", {})
    emit(args, d, f"{item.get('id', '?')}  {item.get('kind', '')}  {item.get('name', '')}")
    return EXIT_OK


def parse_sets(sets: list[str] | None) -> list[tuple[str, str]]:
    out = []
    for s in sets or []:
        if "=" not in s or not s.split("=", 1)[0].strip():
            raise CliError(f"--set needs name=value, got: {s}", EXIT_USAGE)
        k, v = s.split("=", 1)
        out.append((k.strip(), v))
    return out


def merge_fields(base: list[tuple[str, str]], sets: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """--set wins over the named flags; a repeated --set name keeps the last value."""
    merged = {k: v for k, v in base}
    merged.update(dict(sets))
    return list(merged.items())


def _job_id(d: dict[str, Any]) -> str:
    return str(d.get("job_id") or d.get("id") or (d.get("job") or {}).get("id") or "")


def finish_generate(c: Client, args: argparse.Namespace, d: dict[str, Any]) -> int:
    job_id = _job_id(d)
    if not job_id:
        emit(args, d)
        return EXIT_OK
    iso_id = ((d.get("job") or d).get("meta") or {}).get("output_dir", "")
    if args.wait:
        info(f"Job {job_id} started.")
        return wait_for_job(c, args, job_id)
    emit(args, {"job_id": job_id, "iso_id": iso_id, "status": (d.get("job") or d).get("status")},
         f"job {job_id}" + (f"  iso {iso_id}" if iso_id else ""))
    return EXIT_OK


def cmd_generate(c: Client, args: argparse.Namespace) -> int:
    kind = args.kind
    fields: list[tuple[str, str]] = []
    files: list[tuple[str, Path]] = []

    def add(name: str, value: Any) -> None:
        if value is not None:
            fields.append((name, str(value)))

    add("name", args.name)
    add("preset", args.preset)
    if kind == "hologram":
        mode = args.mode
        if args.model:
            files.append(("model_file", Path(args.model)))
            mode = mode or "model"
        if args.texture:
            files.append(("texture_file", Path(args.texture)))
        if args.image:
            files.append(("image_file", Path(args.image)))
        if args.depth:
            files.append(("depth_file", Path(args.depth)))
            mode = mode or "depth"
        if args.sbs:
            files.append(("sbs_file", Path(args.sbs)))
            mode = mode or "sbs"
        if args.left or args.right:
            if not (args.left and args.right):
                raise CliError("--left and --right go together", EXIT_USAGE)
            files += [("left_file", Path(args.left)), ("right_file", Path(args.right))]
            mode = mode or "two"
        for f in args.frame or []:
            files.append(("frame_files", Path(f)))
            mode = mode or "frames"
        add("mode", mode)
        add("library_item_id", args.library)
        add("views", args.views)
    elif kind == "tilt":
        images, libs = args.image or [], args.library or []
        if len(images) > 4 or len(libs) > 4:
            raise CliError("Tilt takes at most 4 images", EXIT_USAGE)
        for i, p in enumerate(images, 1):
            files.append((f"image{i}", Path(p)))
        for i, lid in enumerate(libs, 1):
            add(f"library_item_id_{i}", lid)
    elif kind == "art2d":
        if args.image:
            files.append(("image_file", Path(args.image)))
        add("library_item_id", args.library)
    elif kind == "zoetrope":
        if args.media:
            files.append(("media_file", Path(args.media)))
        for f in args.frame or []:
            files.append(("frame_files", Path(f)))
        add("library_item_id", args.library)
    fields = merge_fields(fields, parse_sets(args.set))
    d = post_form(c, f"/api/generate/{kind}", fields, files)
    return finish_generate(c, args, d)


def job_line(j: dict[str, Any]) -> str:
    iso = (j.get("meta") or {}).get("output_dir")
    return f"{j.get('id', '?')}  {j.get('status', '?'):<9}  {j.get('title', '')}" + (f"  iso {iso}" if iso else "")


def cmd_job_status(c: Client, args: argparse.Namespace) -> int:
    if not args.job_id:
        d = c.request("GET", "/api/jobs")
        emit(args, d, "\n".join(job_line(j) for j in d.get("jobs", [])) or "No jobs.")
        return EXIT_OK
    j = c.request("GET", f"/api/jobs/{urllib.parse.quote(args.job_id, safe='')}")
    emit(args, j, job_line(j))
    return job_exit(j)


def job_exit(j: dict[str, Any]) -> int:
    return EXIT_JOB if j.get("status") in ("failed", "cancelled") else EXIT_OK


def wait_for_job(c: Client, args: argparse.Namespace, job_id: str) -> int:
    path = f"/api/jobs/{urllib.parse.quote(job_id, safe='')}"
    deadline = time.monotonic() + args.timeout if getattr(args, "timeout", 0) else None
    seen = 0
    status = ""
    while True:
        j = c.request("GET", path)
        logs, total = j.get("logs") or [], j.get("log_lines", 0)
        if total > seen and logs:
            for line in logs[-min(total - seen, len(logs)):]:
                info(line)
        seen = total
        if j.get("status") != status:
            status = j.get("status", "")
            info(f"[{job_id}] {status}")
        if status in TERMINAL_JOB:
            emit(args, j, job_line(j))
            return job_exit(j)
        if deadline and time.monotonic() > deadline:
            emit(args, j, job_line(j))
            raise CliError(f"Timed out waiting for job {job_id} (still {status})")
        time.sleep(args.interval)


def cmd_job_wait(c: Client, args: argparse.Namespace) -> int:
    return wait_for_job(c, args, args.job_id)


def cmd_job_cancel(c: Client, args: argparse.Namespace) -> int:
    j = c.request("POST", f"/api/jobs/{urllib.parse.quote(args.job_id, safe='')}/cancel")
    emit(args, j, job_line(j))
    return EXIT_OK


def cmd_iso_list(c: Client, args: argparse.Namespace) -> int:
    d = c.request("GET", "/api/outputs")
    rows = [[i.get("id", ""), i.get("name", ""), i.get("media_type") or i.get("kind", ""), human_size(i.get("size_bytes"))]
            for i in d.get("items", [])]
    emit(args, d, table(rows, ["ID", "NAME", "MEDIA", "SIZE"]) if rows else "No ISOs.")
    return EXIT_OK


def find_iso(c: Client, iso_id: str) -> dict[str, Any]:
    for i in c.request("GET", "/api/outputs").get("items", []):
        if i.get("id") == iso_id:
            if not i.get("iso_name"):
                raise CliError(f"{iso_id} has no ISO file yet")
            return i
    raise CliError(f"No ISO with id {iso_id} (see `holoburn iso list`)")


def cmd_iso_download(c: Client, args: argparse.Namespace) -> int:
    item = find_iso(c, args.iso_id)
    name = item["iso_name"]
    to_stdout = args.output == "-"
    local = Path(name.replace("\\", "/")).name or "disc.iso"  # never let the server pick a folder
    dest = Path(args.output) if args.output and not to_stdout else Path(local)
    if dest.is_dir():
        dest = dest / local
    path = f"/api/outputs/{urllib.parse.quote(args.iso_id, safe='')}/file/{urllib.parse.quote(name, safe='')}"
    conn, resp = c.open("GET", path, headers={"Accept": "*/*"})
    try:
        if resp.status >= 400:
            raise http_error(resp.status, resp.read())
        total = int(resp.getheader("Content-Length") or 0) or None
        progress = Progress("downloading", total)
        got = 0
        out = sys.stdout.buffer if to_stdout else None
        tmp = None if to_stdout else dest.with_name(dest.name + ".part")
        try:
            fh = out or open(tmp, "wb")  # type: ignore[arg-type]
        except OSError as exc:
            raise CliError(f"Cannot write {tmp}: {exc}") from exc
        try:
            while chunk := resp.read(CHUNK):
                try:
                    fh.write(chunk)
                except OSError as exc:
                    raise CliError(f"Cannot write {tmp or 'the output'}: {exc}") from exc
                got += len(chunk)
                progress.update(got)
        except (OSError, http.client.HTTPException) as exc:
            raise CliError(f"Download failed after {got} bytes: {exc}", EXIT_CONNECT) from exc
        finally:
            progress.done()
            if not to_stdout:
                try:
                    fh.close()  # the last bytes are written here: a full disk shows up now
                except OSError as exc:
                    raise CliError(f"Cannot write {tmp}: {exc}") from exc
        if total is not None and got != total:
            raise CliError(f"Download incomplete: got {got} of {total} bytes (kept {tmp})", EXIT_CONNECT)
        if tmp is not None:
            try:
                os.replace(tmp, dest)
            except OSError as exc:
                raise CliError(f"Cannot write {dest}: {exc}") from exc
    finally:
        conn.close()
    if to_stdout:
        return EXIT_OK
    result = {"iso_id": args.iso_id, "path": str(dest), "size_bytes": got}
    emit(args, result, f"{dest}  ({human_size(got)})")
    return EXIT_OK


def cmd_drive_info(c: Client, args: argparse.Namespace) -> int:
    d = c.request("GET", "/api/drive/info")
    if d.get("busy"):
        text = "Drive is busy with a job."
    elif not d.get("device_present"):
        text = d.get("message") or "No optical drive."
    elif d.get("not_answering"):
        text = d.get("message") or "The drive is not answering."
    else:
        gr = d.get("guardrail") or {}
        text = f"{d.get('device', 'drive')}: {gr.get('title') or gr.get('status') or 'ready'}"
        if gr.get("detail"):
            text += f"\n{gr['detail']}"
        cap = d.get("capacity_sectors")
        if cap:  # a CD: the ATIP capacity, and what the drive counts for packet writing
            src = "ATIP" if d.get("capacity_source") == "atip" else (d.get("capacity_source") or "ATIP")
            text += f"\ncapacity ({src}): {int(cap):,} sectors"
            if d.get("track_free_blocks"):
                text += f", {int(d['track_free_blocks']):,} free for the track"
    emit(args, d, text)
    return EXIT_OK


def burn_problems(c: Client, iso: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """The client-side dry run: REST has no dry-run endpoint, so look at the ISO and the drive."""
    drive = c.request("GET", "/api/drive/info")
    problems: list[str] = []
    if not drive.get("device_present"):
        problems.append("optical drive not available")
    elif drive.get("not_answering"):
        problems.append(drive.get("message") or "the drive is not answering")
    elif drive.get("busy"):
        problems.append("drive is busy with another job")
    else:
        gr = drive.get("guardrail") or {}
        if gr.get("status") == "empty":
            problems.append("no disc in the drive")
        elif gr.get("status") == "block":
            problems.append(f"media guardrail blocks: {gr.get('title')}: {gr.get('detail')}")
        elif drive.get("disc_id_status") == "stamped" and drive.get("disc_id_message") and not gr.get("is_rewritable"):
            problems.append(f"the disc in the drive is already burned: {drive['disc_id_message']}")
        elif gr.get("status") == "warn" and gr.get("burn_allowed") is False:
            problems.append(f"the disc in the drive is not blank ({gr.get('title') or 'already written'})")
        fmt, media = iso.get("media_type"), gr.get("format")
        if media and fmt and media != fmt:
            problems.append(f"disc format mismatch: ISO is {fmt}, drive holds {gr.get('media_type') or media}")
    return problems, drive


def cmd_burn(c: Client, args: argparse.Namespace) -> int:
    iso = find_iso(c, args.iso_id)
    problems, drive = burn_problems(c, iso)
    if not args.real:
        out = {"dry_run": True, "iso_id": args.iso_id, "iso": iso.get("iso_name"), "size_bytes": iso.get("size_bytes"),
               "media_type": iso.get("media_type"), "ready": not problems, "problems": problems,
               "approval_required": True}
        lines = [f"Dry run: {iso.get('iso_name')} ({human_size(iso.get('size_bytes'))}, {iso.get('media_type')})"]
        lines += [f"  problem: {p}" for p in problems] or ["  ready: the drive and disc look fine"]
        lines.append("Nothing was burned. Add --real to ask for a burn; the owner approves it in HoloBurn.")
        emit(args, out, "\n".join(lines))
        return EXIT_NOT_READY if problems else EXIT_OK
    body: dict[str, Any] = {"iso_id": args.iso_id}
    for k in ("speed", "engine", "note"):
        if getattr(args, k) is not None:
            body[k] = getattr(args, k)
    if args.no_eject:
        body["eject_after"] = False
    req = c.request("POST", "/api/burn-requests", json_body=body)["request"]
    rid = req["id"]
    info(f"Burn request {rid} is waiting for the owner to approve it in HoloBurn (it expires at "
         f"{time.strftime('%H:%M:%S', time.localtime(req['expires_at']))}).")
    for p in req.get("problems") or []:
        info(f"  problem: {p}")
    if not args.wait:
        emit(args, {"request": req}, f"request {rid}  {req['status']}")
        return EXIT_OK
    return wait_for_burn(c, args, rid)


def wait_for_burn(c: Client, args: argparse.Namespace, rid: str) -> int:
    deadline = time.monotonic() + args.timeout if args.timeout else None
    path = f"/api/burn-requests/{urllib.parse.quote(rid, safe='')}"
    status = ""
    while True:
        d = c.request("GET", path)
        req = d["request"]
        if req["status"] != status:
            status = req["status"]
            info(f"[{rid}] {status}")
        if status in TERMINAL_BURN:
            if status != "approved":
                reason = req.get("deny_reason") or ""
                emit(args, d, f"request {rid}  {status}" + (f": {reason}" if reason else ""))
                return EXIT_NOT_APPROVED
            job_id = req.get("job_id")
            if not job_id:
                emit(args, d, f"request {rid}  approved")
                return EXIT_OK
            info(f"Approved. Burn job {job_id} started.")
            return wait_for_job(c, args, job_id)
        if deadline and time.monotonic() > deadline:
            emit(args, d, f"request {rid}  {status}")
            raise CliError(f"Timed out waiting for approval of {rid} (still {status})", EXIT_NOT_APPROVED)
        time.sleep(args.interval)


# ───────────────────────── argument parsing ─────────────────────────


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    # SUPPRESS: the same flags exist on the main parser and on each subcommand; an unset
    # subcommand copy must not overwrite a value given before the subcommand.
    common.add_argument("--url", default=argparse.SUPPRESS, help=f"server URL (default: $HOLOBURN_URL, saved login, or {DEFAULT_URL})")
    common.add_argument("--key", default=argparse.SUPPRESS, help="Script (REST) key (default: $HOLOBURN_KEY or saved login). Prefer `holoburn login`: keys in argv show up in process lists")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print JSON on stdout")

    wait_opts = argparse.ArgumentParser(add_help=False)
    wait_opts.add_argument("--interval", type=float, default=2.0, help="seconds between polls (default 2)")
    wait_opts.add_argument("--timeout", type=float, default=0, help="give up after this many seconds (default: never)")

    p = argparse.ArgumentParser(prog="holoburn", description="Command-line client for the HoloBurn REST API.",
                                epilog=__doc__.split("Exit codes:")[1] if __doc__ and "Exit codes:" in __doc__ else None,
                                formatter_class=argparse.RawDescriptionHelpFormatter, parents=[common])
    p.add_argument("--version", action="version", version=f"holoburn {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def add(parent: Any, name: str, fn: Any, help_: str, *extra: Any) -> argparse.ArgumentParser:
        sp = parent.add_parser(name, help=help_, description=help_, parents=[common, *extra])
        sp.set_defaults(fn=fn)
        return sp

    add(sub, "login", cmd_login, "save the server URL and key (the key is prompted without echo, or read from stdin)").set_defaults(local=True)
    add(sub, "logout", cmd_logout, "remove the saved key").set_defaults(local=True)

    lib = sub.add_parser("library", help="the asset library").add_subparsers(dest="sub", required=True, metavar="ACTION")
    sp = add(lib, "list", cmd_library_list, "list library items")
    sp.add_argument("--kind", help="model, image, depth, sample, hologram3d, tilt, ...")
    sp.add_argument("-q", "--query", help="search text")
    sp.add_argument("--tag")
    sp = add(lib, "import", cmd_library_import, "upload a model or image into the library (streamed)")
    sp.add_argument("file")
    sp.add_argument("--texture", help="texture image for a model")
    sp.add_argument("--name")
    sp.add_argument("--tags", help="comma-separated")
    sp.add_argument("--notes")
    sp.add_argument("--author")

    gen = sub.add_parser("generate", help="build a disc ISO (starts a job)").add_subparsers(dest="kind", required=True, metavar="KIND")
    gen_common = argparse.ArgumentParser(add_help=False)
    gen_common.add_argument("--name", help="project name")
    gen_common.add_argument("--preset", help="disc preset (default: chosen by the server, from your batch and settings)")
    gen_common.add_argument("--set", action="append", metavar="NAME=VALUE", help="any other form field of the endpoint; repeatable")
    gen_common.add_argument("--wait", action="store_true", help="follow the job until it ends")
    gen_common.add_argument("--interval", type=float, default=2.0, help=argparse.SUPPRESS)
    gen_common.add_argument("--timeout", type=float, default=0, help=argparse.SUPPRESS)
    sp = add(gen, "hologram", cmd_generate, "hologram from a model, depth image, stereo pair or frames", gen_common)
    sp.add_argument("--library", help="library item id (the server picks the mode)")
    sp.add_argument("--mode", choices=["model", "depth", "frames", "sbs", "two", "test-patches"])
    sp.add_argument("--model", help="model file to upload")
    sp.add_argument("--texture", help="texture for the model")
    sp.add_argument("--image", help="image (for depth mode)")
    sp.add_argument("--depth", help="depth map image")
    sp.add_argument("--sbs", help="side-by-side stereo image")
    sp.add_argument("--left")
    sp.add_argument("--right")
    sp.add_argument("--frame", action="append", help="frame image; repeatable")
    sp.add_argument("--views", type=int)
    sp = add(gen, "tilt", cmd_generate, "tilt disc from up to 4 images", gen_common)
    sp.add_argument("--image", action="append", help="image file; repeat up to 4 times")
    sp.add_argument("--library", action="append", help="library item id; repeat up to 4 times")
    sp = add(gen, "art2d", cmd_generate, "flat disc art from one image", gen_common)
    sp.add_argument("--image")
    sp.add_argument("--library")
    sp = add(gen, "zoetrope", cmd_generate, "zoetrope disc from a video, GIF or frames", gen_common)
    sp.add_argument("--media", help="video or GIF to upload")
    sp.add_argument("--frame", action="append", help="frame image; repeatable")
    sp.add_argument("--library")

    job = sub.add_parser("job", help="jobs").add_subparsers(dest="sub", required=True, metavar="ACTION")
    sp = add(job, "status", cmd_job_status, "show one job, or list all jobs when no id is given")
    sp.add_argument("job_id", nargs="?")
    sp = add(job, "wait", cmd_job_wait, "follow a job until it ends (exit 5 if it failed)", wait_opts)
    sp.add_argument("job_id")
    sp = add(job, "cancel", cmd_job_cancel, "cancel a job")
    sp.add_argument("job_id")

    iso = sub.add_parser("iso", help="generated ISOs").add_subparsers(dest="sub", required=True, metavar="ACTION")
    add(iso, "list", cmd_iso_list, "list ISOs")
    sp = add(iso, "download", cmd_iso_download, "download an ISO (streamed to disk)")
    sp.add_argument("iso_id")
    sp.add_argument("-o", "--output", help="file or directory (default: the ISO's name here); - for stdout")

    drive = sub.add_parser("drive", help="the optical drive").add_subparsers(dest="sub", required=True, metavar="ACTION")
    add(drive, "info", cmd_drive_info, "show the drive and disc state")

    sp = add(sub, "burn", cmd_burn,
             "check an ISO and the drive (dry run). With --real, ask the owner to approve a burn in HoloBurn", wait_opts)
    sp.add_argument("iso_id")
    sp.add_argument("--real", action="store_true", help="request a real burn; without it nothing is requested")
    sp.add_argument("--wait", action="store_true", help="with --real: wait for approval, then follow the burn job")
    sp.add_argument("--speed", type=int)
    sp.add_argument("--engine", choices=["auto", "growisofs", "xorriso"])
    sp.add_argument("--no-eject", action="store_true", help="do not eject the disc afterwards")
    sp.add_argument("--note", help="short note shown to the owner in the approval prompt")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    for name, default in (("url", None), ("key", None), ("json", False)):
        if not hasattr(args, name):
            setattr(args, name, default)
    try:
        if getattr(args, "local", False):
            return args.fn(args)
        url, key = resolve_target(args)
        if not key:
            raise CliError("No key. Run `holoburn login`, or set HOLOBURN_KEY / --key (a Script (REST) key from HoloBurn).", EXIT_AUTH)
        return args.fn(Client(url, key), args)
    except CliError as exc:
        print(f"holoburn: {exc}", file=sys.stderr)
        return exc.code
    except KeyboardInterrupt:
        print("holoburn: interrupted", file=sys.stderr)
        return 130
    except BrokenPipeError:
        return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
