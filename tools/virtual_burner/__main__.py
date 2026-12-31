"""python3 -m virtual_burner serve | check | selftest (see README.md)"""

from __future__ import annotations

import argparse
import signal
import socket
import sys
from pathlib import Path
from typing import Any

from .bot import UsbBurner
from .check import report, run_check
from .disc import MEDIA, Disc
from .journal import Journal
from .mmc import Drive
from .selftest import selftest
from .usbredir import ProtocolError, Session

OUR_FILES = ("commands.jsonl", "state.json", "disc.img")


def serve(args: argparse.Namespace) -> int:
    folder: Path = args.out
    folder.mkdir(parents=True, exist_ok=True)
    used = [name for name in OUR_FILES if (folder / name).exists()]
    if used and not args.overwrite:
        print(f"{folder} already holds a run ({', '.join(used)}). Use another --out, or --overwrite.", file=sys.stderr)
        return 2
    for name in used:
        (folder / name).unlink()
    server = socket.create_server((args.host, args.port), backlog=1)

    disc = None if args.disc == "none" else Disc(MEDIA[args.disc], folder / "disc.img")
    journal: Journal

    def log(entry: dict[str, Any]) -> None:
        journal.add(entry)

    drive = Drive(disc, log)
    journal = Journal(folder, drive.as_dict, args.log_every)
    log({"event": "start", "disc": args.disc})

    def stop(*_: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    host, port = server.getsockname()[:2]
    print(f"virtual burner with {disc.media.name if disc else 'no'} disc, listening on {host}:{port} and writing to {folder}", flush=True)
    usb = UsbBurner(drive, log)
    try:
        while True:
            conn, _ = server.accept()
            with conn:
                try:
                    Session(conn, usb, log).run()
                    log({"event": "disconnected"})
                except (OSError, EOFError, ProtocolError) as e:
                    log({"event": "disconnected", "why": f"{type(e).__name__}: {e}"})
    except KeyboardInterrupt:
        return 0
    finally:
        server.close()
        if disc:
            disc.file.flush()
        journal.close()
        if disc:
            disc.close_file()


def main() -> int:
    parser = argparse.ArgumentParser(prog="virtual_burner", description="A virtual USB optical burner for QEMU (usb-redir).")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("serve", help="offer the burner to QEMU over TCP")
    p.add_argument("--disc", choices=[*MEDIA, "none"], required=True, help="the blank disc in the drive")
    p.add_argument("--out", type=Path, required=True, help="folder for disc.img, commands.jsonl and state.json")
    p.add_argument("--host", default="127.0.0.1", help="address to listen on (there is no login: keep it local)")
    p.add_argument("--port", type=int, default=4555, help="0 picks a free port")
    p.add_argument("--overwrite", action="store_true", help="replace the run in --out")
    p.add_argument("--log-every", action="store_true", help="one log line per command, without joining repeats")
    p = sub.add_parser("check", help="judge a run, exit code 1 if something is wrong")
    p.add_argument("--out", type=Path, required=True, help="the folder given to serve")
    p.add_argument("--iso", type=Path, help="the ISO the guest burned")
    p.add_argument("--speed", type=float, help="expected write speed, such as 4 for 4x")
    p.add_argument("--sequence", help="commands that must follow each other, such as 'SET STREAMING,WRITE,CLOSE TRACK'")
    p.add_argument("--status", default="closed", choices=["closed", "finalized", "appendable"], help="expected disc status (closed = either of the others, with every track closed)")
    p.add_argument("--allow-format", action="store_true", help="accept FORMAT UNIT on BD-R if it leaves no spare areas")
    p = sub.add_parser("selftest", help="burn a few MB on every disc kind, without a VM")
    p.add_argument("--megabytes", type=int, default=4)
    args = parser.parse_args()
    if args.command == "serve":
        return serve(args)
    if args.command == "selftest":
        return selftest(args.megabytes)
    if not (args.out / "state.json").is_file():
        parser.error(f"no run in {args.out}")
    if args.iso and not args.iso.is_file():
        parser.error(f"no such ISO: {args.iso}")
    sequence = [s.strip() for s in args.sequence.split(",")] if args.sequence else None
    return report(args.out, run_check(args.out, args.iso, args.speed, sequence, args.status, args.allow_format))


if __name__ == "__main__":
    sys.exit(main())
