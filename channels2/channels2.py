#!/usr/bin/env python3
"""channels2: lightweight shared Markdown clipboard/mailbox between chat windows."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

ROOT = Path(os.environ.get("CHANNELS2_ROOT") or (Path(__file__).resolve().parent / "data"))
TOPIC_RE = re.compile(r"[a-zA-Z0-9_-]{1,48}")
NAME_RE = re.compile(r"[a-zA-Z0-9_-]{1,48}")


def valid_token(value, kind="name"):
    if not TOPIC_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(f"Invalid {kind} {value!r}: use 1-48 letters, digits, '-' or '_'.")
    return value


def workspace_dir(directory):
    resolved = Path(directory).resolve()
    digest = hashlib.sha256(os.fsencode(resolved)).hexdigest()[:16]
    slug = re.sub(r"[^a-zA-Z0-9_-]", "_", resolved.name)[:32] or "root"
    return ROOT / f"{slug}-{digest}"


def topic_paths(directory, topic):
    ws = workspace_dir(directory)
    ws.mkdir(parents=True, exist_ok=True)
    return (
        ws / f"{topic}.jsonl",
        ws / f"{topic}.cursors.json",
        ws / f"{topic}.lock",
    )


@contextmanager
def locked(lock_path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def load_entries(jsonl_path):
    if not jsonl_path.exists():
        return []
    entries = []
    with open(jsonl_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                entries.append(json.loads(line))
    return entries


def load_cursors(cursors_path):
    if not cursors_path.exists():
        return {}
    try:
        data = json.loads(cursors_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cursors(cursors_path, cursors):
    tmp = cursors_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cursors, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, cursors_path)


def format_entries(entries):
    blocks = []
    for e in entries:
        header = f"### [#{e['id']}] from `{e['sender']}` -> `{e['to']}` ({e['ts']})"
        blocks.append(f"{header}\n\n{e['body']}")
    return "\n\n---\n\n".join(blocks)


def filter_unread(entries, reader, cursor, include_all=False):
    if include_all:
        return entries
    result = []
    for e in entries:
        if e["id"] <= cursor:
            continue
        if e["sender"] == reader:
            continue
        if e["to"] not in ("*", reader):
            continue
        result.append(e)
    return result


def cmd_send(args):
    if args.file:
        body = Path(args.file).read_text(encoding="utf-8")
    elif args.message is not None:
        body = args.message
    else:
        body = sys.stdin.read()

    body = body.rstrip("\n")
    if not body.strip():
        raise SystemExit("Error: message body is empty.")

    jsonl_path, _, lock_path = topic_paths(args.dir, args.topic)
    with locked(lock_path):
        entries = load_entries(jsonl_path)
        next_id = (entries[-1]["id"] + 1) if entries else 1
        entry = {
            "id": next_id,
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sender": args.sender,
            "to": args.to,
            "body": body,
        }
        with open(jsonl_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    print(f"Sent #{next_id} to {args.topic} (from {args.sender} -> {args.to}).")


def cmd_read(args):
    jsonl_path, cursors_path, lock_path = topic_paths(args.dir, args.topic)
    with locked(lock_path):
        entries = load_entries(jsonl_path)
        cursors = load_cursors(cursors_path)
        cursor = 0 if args.all else int(cursors.get(args.reader, 0))
        matched = filter_unread(entries, args.reader, cursor, include_all=args.all)
        if entries and not args.peek and not args.all:
            cursors[args.reader] = entries[-1]["id"]
            save_cursors(cursors_path, cursors)

    if not matched:
        print(f"No unread messages in {args.topic} (for {args.reader}).")
        return
    print(format_entries(matched))


def cmd_wait(args):
    deadline = None if args.timeout <= 0 else (time.monotonic() + args.timeout)
    jsonl_path, cursors_path, lock_path = topic_paths(args.dir, args.topic)
    while True:
        with locked(lock_path):
            entries = load_entries(jsonl_path)
            cursors = load_cursors(cursors_path)
            cursor = int(cursors.get(args.reader, 0))
            matched = filter_unread(entries, args.reader, cursor, include_all=False)
            if matched:
                cursors[args.reader] = entries[-1]["id"]
                save_cursors(cursors_path, cursors)
                print(format_entries(matched))
                return
        if deadline is not None and time.monotonic() >= deadline:
            print(f"Timed out waiting for messages in {args.topic} (for {args.reader}).")
            return
        time.sleep(0.5)


def cmd_clear(args):
    jsonl_path, cursors_path, lock_path = topic_paths(args.dir, args.topic)
    with locked(lock_path):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        archived = False
        for p in (jsonl_path, cursors_path):
            if p.exists():
                p.rename(p.with_name(f"{p.name}.old.{stamp}"))
                archived = True
    if archived:
        print(f"Archived {args.topic} in {jsonl_path.parent}.")
    else:
        print(f"Nothing to archive for {args.topic}.")


def build_parsers():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--topic", default="main", type=lambda v: valid_token(v, "topic"), help="Channel topic (default: main)")
    common.add_argument("--dir", default=".", help="Workspace directory (default: current directory)")

    parsers = {}

    s = argparse.ArgumentParser(prog="channels2.py send", parents=[common], description="Post a full Markdown message.")
    s.add_argument("sender", type=lambda v: valid_token(v, "sender"), help="Your window name (e.g. agy, claude, codex, reviewer)")
    s.add_argument("--to", default="*", type=lambda v: "*" if v == "*" else valid_token(v, "recipient"), help="Recipient name or '*' (default: *)")
    s.add_argument("--file", help="Read message body from file instead of stdin/argument")
    s.add_argument("message", nargs="?", help="Message text (if omitted, reads from stdin)")
    s.set_defaults(func=cmd_send)
    parsers["send"] = s

    r = argparse.ArgumentParser(prog="channels2.py read", parents=[common], description="Read unread messages as Markdown.")
    r.add_argument("reader", type=lambda v: valid_token(v, "reader"), help="Your window name")
    r.add_argument("--all", action="store_true", help="Show all messages without advancing cursor")
    r.add_argument("--peek", action="store_true", help="Show unread messages without advancing cursor")
    r.set_defaults(func=cmd_read)
    parsers["read"] = r

    w = argparse.ArgumentParser(prog="channels2.py wait", parents=[common], description="Wait until a new message arrives for this window.")
    w.add_argument("reader", type=lambda v: valid_token(v, "reader"), help="Your window name")
    w.add_argument("--timeout", type=int, default=300, help="Timeout in seconds, 0 for no timeout (default: 300)")
    w.set_defaults(func=cmd_wait)
    parsers["wait"] = w

    c = argparse.ArgumentParser(prog="channels2.py clear", parents=[common], description="Archive the current topic and start fresh.")
    c.set_defaults(func=cmd_clear)
    parsers["clear"] = c

    return parsers


def main():
    parsers = build_parsers()
    if len(sys.argv) < 2 or sys.argv[1] not in parsers:
        top = argparse.ArgumentParser(description="channels2: lightweight shared Markdown clipboard between chat windows.")
        top.add_argument("command", choices=tuple(parsers))
        top.parse_args(sys.argv[1:2])
        return
    args = parsers[sys.argv[1]].parse_intermixed_args(sys.argv[2:])
    args.func(args)


if __name__ == "__main__":
    main()
