#!/usr/bin/env python3
import argparse
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import os
from pathlib import Path
import re
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parent / "channels"
WEEK = 7 * 86400
BATCH = 30
SENDER = re.compile(r"(claude|codex)-[0-9a-f]{12}")
LEADER = ("lider", "leader")
CLOSED = "Channel is closed or missing. Report this to the user."


def token(value):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", value):
        raise argparse.ArgumentTypeError("Use 1-48 letters, digits, dashes or underscores.")
    return value


def sender_id(value):
    if not SENDER.fullmatch(value):
        raise argparse.ArgumentTypeError("Expected the SENDER returned by join, e.g. claude-0123456789ab.")
    return value


def recipient_id(value):
    if value != "*" and value not in LEADER and not SENDER.fullmatch(value):
        raise argparse.ArgumentTypeError(
            "Use '*', 'lider' or 'leader', or the SENDER of a participant that joined the channel."
        )
    return value


def session_dir(agent):
    if agent == "codex":
        return Path.cwd()
    # The Claude Code shell follows every `cd`; the claude process keeps the directory the session started in.
    try:
        return Path(os.readlink(f"/proc/{int(os.environ['CLAUDE_PID'])}/cwd"))
    except (KeyError, ValueError, OSError):
        raise SystemExit(
            "Cannot find the Claude Code session directory: CLAUDE_PID is unset or stale,"
            " or /proc is unavailable (Linux only)."
        ) from None


def workspace(directory):
    digest = hashlib.sha256(os.fsencode(directory)).hexdigest()
    return ROOT / f"{directory.name[:32] or 'root'}-{digest}"


@contextmanager
def locked(folder):
    with (folder / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def append(path, sender, recipient, message):
    body = " ".join(message.splitlines()).replace("\t", " ").strip()
    if not body:
        raise SystemExit("Empty message.")
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        record = f"{stamp}\t{sender}\t{recipient}\t{body}\n".encode("utf-8")
    except UnicodeEncodeError:
        raise SystemExit("The message is not valid UTF-8; nothing was written.") from None
    with path.open("ab") as stream:
        stream.write(record)


def fields(line):
    return line.rstrip("\n").split("\t")


def joined(path, participant):
    with path.open(encoding="utf-8") as stream:
        return any(fields(line)[1:] == [participant, "*", "JOIN"] for line in stream)


def current_leader(path):
    leader = None
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            record = fields(line)
            if len(record) != 4:
                continue
            _, sender, recipient, message = record
            if number == 2 or (recipient == "*" and message == f"LIDER {sender}"):
                leader = sender
    if leader is None:
        raise SystemExit("Cannot identify the channel leader; nothing was written.")
    return leader


def after(path, last):
    if last < 0:
        raise SystemExit("LAST must be nonnegative.")
    with path.open(encoding="utf-8") as stream:
        lines = stream.readlines()
    if last > len(lines):
        raise SystemExit(
            f"LAST={last} is past the end of the channel ({len(lines)} lines);"
            f" read from LAST={max(0, len(lines) - 20)} to see the last 20 entries."
        )
    return list(enumerate(lines[last:], last + 1))


def wakes(line, sender):
    parts = fields(line)
    return len(parts) >= 4 and parts[1] != sender and parts[2] in (sender, "*")


def show(rows, previous):
    for number, line in rows:
        print(number, line.rstrip("\n"), sep="\t")
        previous = number
    print(f"LAST={previous}")


def join(args):
    directory = session_dir(args.agent)
    folder = workspace(directory)
    folder.mkdir(parents=True, exist_ok=True)
    with locked(folder):
        cutoff = time.time() - WEEK
        for old in (folder / "closed").glob("*.txt"):
            if old.stat().st_mtime <= cutoff:
                old.unlink()
        active = list(folder.glob("*.txt"))
        if args.channel:
            path = args.channel.resolve()
            if path not in active:
                raise SystemExit(f"The named channel is not active in this session directory: {directory}")
        elif args.new or not active:
            path = folder / f"{args.new or 'main'}-{uuid4().hex[:12]}.txt"
            with path.open("x", encoding="utf-8") as stream:
                print(f"# cwd = {directory}", file=stream)
        else:
            path = max(active, key=lambda p: (p.stat().st_mtime_ns, p.name))
        sender = f"{args.agent}-{uuid4().hex[:12]}"
        append(path, sender, "*", "JOIN")
        print(f"CHANNEL={path}\nSENDER={sender}\nDIR={directory}")
        with path.open(encoding="utf-8") as stream:
            show(deque(enumerate(stream, 1), maxlen=20), 0)


def wait(path, sender, last):
    size = None
    while True:
        try:
            current = path.stat().st_size
        except FileNotFoundError:
            raise SystemExit(CLOSED) from None
        if current != size:
            size = current
            with locked(path.parent):
                if not path.is_file():
                    raise SystemExit(CLOSED)
                rows = after(path, last)
            if any(wakes(line, sender) for _, line in rows):
                show(rows[:BATCH], last)
                return
        time.sleep(1)


def operate(args):
    path = args.channel.resolve()
    if path.parent.parent != ROOT or path.suffix != ".txt" or not path.parent.is_dir():
        raise SystemExit("Expected the CHANNEL path returned by join.")
    if args.action != "close":
        directory = session_dir(args.sender.split("-")[0])
        if path.parent != workspace(directory):
            raise SystemExit(f"The channel belongs to another session directory; this session's directory is {directory}")
    if args.action == "wait":
        return wait(path, args.sender, args.last)
    with locked(path.parent):
        if not path.is_file():
            raise SystemExit(CLOSED)
        if args.action == "send":
            recipient = args.recipient
            if recipient in LEADER:
                recipient = current_leader(path)
                if recipient == args.sender:
                    raise SystemExit(
                        "You are the current leader; a message to the leader would wake no one."
                        " Use '*' or a participant's SENDER. Nothing was written."
                    )
            if recipient != "*" and not joined(path, recipient):
                raise SystemExit(f"{recipient} has not joined this channel; nothing was written.")
            append(path, args.sender, recipient, args.message)
        elif args.action == "read":
            show(after(path, args.last)[:BATCH], args.last)
        elif args.action == "close":
            archive = path.parent / "closed"
            archive.mkdir(exist_ok=True)
            path.touch()
            print(path.rename(archive / path.name))


parser = argparse.ArgumentParser()
commands = parser.add_subparsers(dest="action", required=True)
p = commands.add_parser("join")
p.add_argument("agent", choices=["claude", "codex"])
g = p.add_mutually_exclusive_group()
g.add_argument("--new", metavar="TOPIC", nargs="?", const="main", type=token)
g.add_argument("--channel", metavar="CHANNEL", type=Path)
for action in ["send", "read", "wait", "close"]:
    p = commands.add_parser(action)
    p.add_argument("channel", metavar="CHANNEL", type=Path)
    if action != "close":
        p.add_argument("sender", metavar="SENDER", type=sender_id)
    if action == "send":
        p.add_argument("recipient", metavar="RECIPIENT", type=recipient_id,
                       help="'*' for everyone, 'lider' or 'leader' for the current leader, or a participant's SENDER")
        p.add_argument("message", metavar="MESSAGE")
    if action in ("read", "wait"):
        p.add_argument("last", metavar="LAST", type=int)
args = parser.parse_args()
if args.action == "join":
    join(args)
else:
    operate(args)
