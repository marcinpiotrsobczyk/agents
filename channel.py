#!/usr/bin/env python3
import argparse
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parent / "channels"
EXPIRY = 30 * 86400
BATCH = 30
SENDER = re.compile(r"(claude|codex|kimi|vibe)-[0-9a-f]{12}")
LEADER = "leader"
MISSING = "Channel is missing (expired after 30 days without entries?). Report this to the user."
# A channel file is named <topic>-<12 hex>.txt; shared files are named <channel stem>.<name>.
CHANNEL_NAME = re.compile(r"[a-zA-Z0-9_-]{1,48}-[0-9a-f]{12}\.txt(\.part)?")
SHARED_NAME = re.compile(r"([a-zA-Z0-9_-]{1,48}-[0-9a-f]{12})\..+")


class Missing(Exception):
    """The channel file is gone, or its path now names another file."""


def token(value):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", value):
        raise argparse.ArgumentTypeError("Use 1-48 letters, digits, dashes or underscores.")
    return value


def sender_id(value):
    if not SENDER.fullmatch(value):
        raise argparse.ArgumentTypeError("Expected the SENDER returned by join, e.g. claude-0123456789ab.")
    return value


def recipient_id(value):
    if value not in ("*", LEADER) and not SENDER.fullmatch(value):
        raise argparse.ArgumentTypeError(
            "Use '*', 'leader', or the SENDER of a participant that joined the channel."
        )
    return value


def session_dir(agent):
    if agent in ("codex", "kimi", "vibe"):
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
def opened(path, exclusive):
    """Yield the existing channel file under flock: exclusive for writers, shared for readers."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_APPEND if exclusive else os.O_RDONLY)
    except FileNotFoundError:
        raise Missing from None
    with open(fd, "r+b" if exclusive else "rb", buffering=0) as stream:
        fcntl.flock(stream, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        # expire() unlinks under the exclusive lock, so a lock acquired after it may hold a deleted inode.
        try:
            current = os.stat(path)
        except FileNotFoundError:
            raise Missing from None
        if not os.path.samestat(current, os.fstat(stream.fileno())):
            raise Missing
        yield stream


def lines(stream):
    # Split on "\n" only, so the numbers match the awk commands in PROTOCOL.md.
    stream.seek(0)
    return [line.decode("utf-8") for line in io.BytesIO(stream.read()).readlines()]


def entry(sender, recipient, message):
    body = " ".join(message.splitlines()).replace("\t", " ").strip()
    if not body:
        raise SystemExit("Empty message.")
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        return f"{stamp}\t{sender}\t{recipient}\t{body}\n".encode("utf-8")
    except UnicodeEncodeError:
        raise SystemExit("The message is not valid UTF-8; nothing was written.") from None


def fields(line):
    return line.rstrip("\n").split("\t")


def joined(rows, participant):
    return any(fields(line)[1:] == [participant, "*", "JOIN"] for line in rows)


def current_leader(rows):
    leader = None
    for number, line in enumerate(rows, 1):
        record = fields(line)
        if len(record) != 4:
            continue
        _, sender, recipient, message = record
        if number == 2 or (recipient == "*" and message == f"LEADER {sender}"):
            leader = sender
    if leader is None:
        raise SystemExit("Cannot identify the channel leader; nothing was written.")
    return leader


def after(rows, last):
    if last < 0:
        raise SystemExit("LAST must be nonnegative.")
    if last > len(rows):
        raise SystemExit(
            f"LAST={last} is past the end of the channel ({len(rows)} lines);"
            f" read from LAST={max(0, len(rows) - 20)} to see the last 20 entries."
        )
    return list(enumerate(rows[last:], last + 1))


def wakes(line, sender):
    parts = fields(line)
    return len(parts) >= 4 and parts[1] != sender and parts[2] in (sender, "*")


def show(rows, previous):
    for number, line in rows:
        print(number, line.rstrip("\n"), sep="\t")
        previous = number
    print(f"LAST={previous}")


def expire():
    """Delete channels without an entry for EXPIRY seconds, the files named after them and empty workspace folders."""
    cutoff = time.time() - EXPIRY
    # A .part draft outlives its join only if that join crashed before publishing it.
    for path in (*ROOT.glob("*/*.txt"), *ROOT.glob("*/*.part")):
        if not CHANNEL_NAME.fullmatch(path.name):
            continue  # A shared file, not a channel; the sweep below handles it.
        try:
            if path.stat().st_mtime > cutoff:
                continue
            with opened(path, True) as stream:
                if os.fstat(stream.fileno()).st_mtime <= cutoff:
                    path.unlink()
        except (FileNotFoundError, Missing):
            pass
    # A shared file without its channel file is an orphan left by an expired or hand-deleted channel.
    for path in ROOT.glob("*/*"):
        if CHANNEL_NAME.fullmatch(path.name):
            continue
        shared = SHARED_NAME.fullmatch(path.name)
        if shared and not path.with_name(f"{shared[1]}.txt").exists():
            if path.is_symlink() or not path.is_dir():
                path.unlink(missing_ok=True)
            else:
                shutil.rmtree(path, ignore_errors=True)
    for folder in ROOT.glob("*"):
        try:
            folder.rmdir()  # Removes only an empty folder, so a channel created meanwhile keeps its own.
        except OSError:
            pass


def create(folder, topic, directory, record):
    """Publish a new channel holding the header and the creator's JOIN, so no one sees it half written."""
    name = f"{topic}-{uuid4().hex[:12]}.txt"
    draft = folder / f"{name}.part"
    for attempt in (1, 2):
        folder.mkdir(parents=True, exist_ok=True)
        try:
            with draft.open("xb") as stream:
                stream.write(f"# cwd = {directory}\n".encode("utf-8") + record)
            break
        except FileNotFoundError:
            # A concurrent join's expire() removed the still empty folder after mkdir.
            if attempt == 2:
                raise
    return draft.rename(folder / name)


def channel_path(value):
    """Resolve a CHANNEL argument; any session directory's channel qualifies, a draft or shared file does not."""
    path = value.resolve()
    if path.parent.parent != ROOT or path.suffix != ".txt" or not CHANNEL_NAME.fullmatch(path.name):
        raise SystemExit("Expected the CHANNEL path returned by join.")
    return path


def choose(args, folder):
    """Return the channel to join, or None to create one."""
    if args.channel:
        # Named explicitly, a channel of another session directory is joined too; opened() reports a missing one.
        return channel_path(args.channel)
    # Shared files may end in .txt too; only real channel names count.
    active = [path for path in folder.glob("*.txt") if CHANNEL_NAME.fullmatch(path.name)]
    if args.named is not None:
        # The topic of <topic>-<12 hex>.txt is the name minus the last 17 characters.
        active = [path for path in active if path.name[:-17] == args.named]
        while not active:  # The leader's --new may still be on its way; a fresh topic matches nothing old.
            time.sleep(1)
            active = [path for path in folder.glob("*.txt")
                      if CHANNEL_NAME.fullmatch(path.name) and path.name[:-17] == args.named]
    elif args.new or not active:
        return None

    def recency(path):
        try:
            return path.stat().st_mtime_ns, path.name
        except FileNotFoundError:
            return -1, path.name  # Expired meanwhile; opened() reports it and join chooses again.

    return max(active, key=recency)


def join(args):
    directory = session_dir(args.agent)
    folder = workspace(directory)
    expire()
    sender = f"{args.agent}-{uuid4().hex[:12]}"
    record = entry(sender, "*", "JOIN")
    for attempt in (1, 2):
        path = choose(args, folder)
        if path is None:
            path = create(folder, args.new or "main", directory, record)
            with opened(path, False) as stream:
                rows = lines(stream)
            break
        try:
            with opened(path, True) as stream:
                stream.write(record)
                rows = lines(stream)
            break
        except Missing:
            # A concurrent join's expire() deleted the chosen channel.
            if attempt == 2:
                raise
    # DIR is the project the channel serves: the directory recorded when it was created.
    header = rows[0].rstrip("\n") if rows else ""
    if header.startswith("# cwd = "):
        directory = header[len("# cwd = "):]
    print(f"CHANNEL={path}\nSENDER={sender}\nDIR={directory}")
    show(deque(enumerate(rows, 1), maxlen=20), 0)


def wait(path, sender, last):
    size = None
    while True:
        try:
            current = path.stat().st_size
        except FileNotFoundError:
            raise Missing from None
        if current != size:
            size = current
            with opened(path, False) as stream:
                rows = after(lines(stream), last)
            if any(wakes(line, sender) for _, line in rows):
                show(rows[:BATCH], last)
                return
        time.sleep(1)


def operate(args):
    path = channel_path(args.channel)
    if args.action == "wait":
        return wait(path, args.sender, args.last)
    with opened(path, args.action == "send") as stream:
        rows = lines(stream)
        if args.action == "read":
            return show(after(rows, args.last)[:BATCH], args.last)
        recipient = args.recipient
        if recipient == LEADER:
            recipient = current_leader(rows)
            if recipient == args.sender:
                raise SystemExit(
                    "You are the current leader; a message to the leader would wake no one."
                    " Use '*' or a participant's SENDER. Nothing was written."
                )
        if recipient != "*" and not joined(rows, recipient):
            raise SystemExit(f"{recipient} has not joined this channel; nothing was written.")
        stream.write(entry(args.sender, recipient, args.message))


parser = argparse.ArgumentParser()
commands = parser.add_subparsers(dest="action", required=True)
p = commands.add_parser("join")
p.add_argument("agent", choices=["claude", "codex", "kimi", "vibe"])
g = p.add_mutually_exclusive_group()
g.add_argument("--new", metavar="TOPIC", nargs="?", const="main", type=token)
g.add_argument("--named", metavar="TOPIC", nargs="?", const="main", type=token)
g.add_argument("--channel", metavar="CHANNEL", type=Path)
for action in ["send", "read", "wait"]:
    p = commands.add_parser(action)
    p.add_argument("channel", metavar="CHANNEL", type=Path)
    p.add_argument("sender", metavar="SENDER", type=sender_id)
    if action == "send":
        p.add_argument("recipient", metavar="RECIPIENT", type=recipient_id,
                       help="'*' for everyone, 'leader' for the current leader, or a participant's SENDER")
        p.add_argument("message", metavar="MESSAGE")
    if action in ("read", "wait"):
        p.add_argument("last", metavar="LAST", type=int)
args = parser.parse_args()
try:
    if args.action == "join":
        join(args)
    else:
        operate(args)
except Missing:
    raise SystemExit(MISSING) from None
