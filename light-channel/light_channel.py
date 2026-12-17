#!/usr/bin/env python3
"""light-channel: one Markdown mailbox shared by every agent window on this machine."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import errno
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time

# One directory for all windows: no working directory takes part in choosing it.
ROOT = Path(os.environ.get("LIGHT_CHANNEL_ROOT") or (Path(__file__).resolve().parent / "data"))
TOKEN = re.compile(r"[a-zA-Z0-9_-]{1,48}")
STAMP = "%Y-%m-%dT%H:%M:%SZ"
# One `read` prints at most this many characters of message text, so that no client cuts its output.
# A longer message goes to a file of its own.
INLINE_LIMIT = 8000
POINTER = 300  # What the pointer to such a file costs of that limit.
# A name that reads a topic for the first time starts this far back, not at the topic's first message.
FRESH = timedelta(hours=24)
LISTED = 50


def load_clients():
    """clients.py sits in the directory above the real script. Only `rules` and a denied write read it, so that
    sending and reading depend on nothing but this file."""
    path = Path(__file__).resolve().parent.parent / "clients.py"
    spec = importlib.util.spec_from_file_location("clients", path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except FileNotFoundError:
        raise SystemExit(f"Missing {path}: light_channel.py needs the clients.py of its repository.") from None
    return module


def token(kind):
    def parse(value):
        if not TOKEN.fullmatch(value):
            raise argparse.ArgumentTypeError(f"Invalid {kind} {value!r}: use 1-48 letters, digits, '-' or '_'.")
        return value
    return parse


def recipient(value):
    return value if value == "*" else token("recipient")(value)


def paths(topic):
    ROOT.mkdir(parents=True, exist_ok=True)
    return ROOT / f"{topic}.jsonl", ROOT / f"{topic}.cursors.json", ROOT / f"{topic}.lock"


@contextmanager
def locked(lock_path):
    with open(lock_path, "a+") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def valid(entry):
    return (isinstance(entry, dict) and type(entry.get("id")) is int
            and all(isinstance(entry.get(key), str) for key in ("ts", "sender", "to", "body")))


def load_entries(jsonl_path):
    entries = []
    try:
        with open(jsonl_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue  # A line cut short by a writer that crashed.
                if valid(entry):
                    entries.append(entry)
    except FileNotFoundError:
        pass
    return entries


def append_entry(jsonl_path, entry):
    with open(jsonl_path, "a+b") as f:
        # Do not glue this entry onto a line that a crashed writer left without its newline.
        if f.seek(0, os.SEEK_END):
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.write(b"\n")
        f.write(json.dumps(entry, ensure_ascii=False).encode("utf-8") + b"\n")


def load_cursors(cursors_path):
    try:
        data = json.loads(cursors_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {name: value for name, value in data.items() if type(value) is int}


def save_cursors(cursors_path, cursors):
    tmp = cursors_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cursors, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, cursors_path)


def addressed(to, name):
    """`claude` addresses the window `claude` and every `claude-<project>` window. A name with a dash is one
    window: `claude-agents` must not reach `claude-agents-wt-roles`."""
    return to == "*" or name == to or ("-" not in to and name.startswith(to + "-"))


def unread(entries, cursors, reader):
    """The messages waiting for reader, and how many older ones a first-time name skips."""
    cursor = cursors.get(reader)
    oldest = "" if cursor is not None else (datetime.now(timezone.utc) - FRESH).strftime(STAMP)
    waiting, skipped = [], 0
    for e in entries:
        if e["id"] <= (cursor or 0) or e["sender"] == reader or not addressed(e["to"], reader):
            continue
        if e["ts"] < oldest:
            skipped += 1
        else:
            waiting.append(e)
    return waiting, skipped


def header(e):
    return f"### [#{e['id']}] from `{e['sender']}` -> `{e['to']}` ({e['ts']})"


def spill(topic, e):
    """Save a message too long for one output to its own file, which the reader opens with its file tool."""
    path = ROOT / f"{topic}.{e['id']}.md"
    tmp = path.with_suffix(".part")
    tmp.write_text(e["body"] + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def render(topic, entries):
    """Markdown for the leading entries that fit one output, and how many entries that is."""
    blocks, used = [], 0
    for e in entries:
        long = len(e["body"]) > INLINE_LIMIT
        cost = POINTER if long else len(e["body"])
        if blocks and used + cost > INLINE_LIMIT:
            break
        used += cost
        body = e["body"]
        if long:
            body = (f"This message has {len(body)} characters, too many to show here."
                    f" It is saved in full in this file; read the whole file:\n\n{spill(topic, e)}")
        blocks.append(f"{header(e)}\n\n{body}")
    return "\n\n---\n\n".join(blocks), len(blocks)


def listing(topic, entries):
    if not entries:
        return f"No messages in {topic}."
    lines = [f"{len(entries) - LISTED} earlier messages are not listed."] if len(entries) > LISTED else []
    for e in entries[-LISTED:]:
        first = (e["body"].strip().splitlines() or [""])[0][:80]
        lines.append(f"#{e['id']}  {e['ts']}  {e['sender']} -> {e['to']}  {len(e['body'])} chars  {first}")
    return "\n".join(lines)


def cmd_send(args):
    if args.to == args.sender:
        raise SystemExit("Error: a message to your own name reaches no one.")
    try:
        if args.file:
            body = Path(args.file).read_text(encoding="utf-8")
        elif args.message is not None:
            body = args.message
        else:
            body = sys.stdin.read()
    except (OSError, UnicodeDecodeError) as error:
        raise SystemExit(f"Error: cannot read the message body: {error}") from None

    body = body.rstrip("\n")
    if not body.strip():
        raise SystemExit("Error: message body is empty.")

    jsonl_path, cursors_path, lock_path = paths(args.topic)
    with locked(lock_path):
        entries = load_entries(jsonl_path)
        entry = {
            "id": (entries[-1]["id"] + 1) if entries else 1,
            "ts": datetime.now(timezone.utc).strftime(STAMP),
            "sender": args.sender,
            "to": args.to,
            "body": body,
        }
        append_entry(jsonl_path, entry)
        names = ({e["sender"] for e in entries} | set(load_cursors(cursors_path))) - {args.sender}

    print(f"Sent #{entry['id']} to {args.topic} (from {args.sender} -> {args.to}).")
    if args.to != "*" and not any(addressed(args.to, name) for name in names):
        print(f"Note: no window named `{args.to}` has used {args.topic} yet. It gets this message once it reads"
              f" under that name. Names seen here: {', '.join(sorted(names)) or 'none'}.")


def cmd_read(args):
    jsonl_path, cursors_path, lock_path = paths(args.topic)
    with locked(lock_path):
        entries = load_entries(jsonl_path)
        if args.list:
            print(listing(args.topic, entries))
            return
        if args.id is not None:
            found = [e for e in entries if e["id"] == args.id]
            if not found:
                raise SystemExit(f"Error: no message #{args.id} in {args.topic}.")
            print(render(args.topic, found)[0])
            return
        cursors = load_cursors(cursors_path)
        waiting, skipped = unread(entries, cursors, args.reader)
        text, shown = render(args.topic, waiting)
        left = len(waiting) - shown
        if entries and not args.peek:
            # Only what was printed counts as read.
            cursors[args.reader] = waiting[shown - 1]["id"] if left else entries[-1]["id"]
            save_cursors(cursors_path, cursors)

    print(text or f"No unread messages in {args.topic} (for {args.reader}).")
    if left:
        print(f"\n{left} more unread: run `read` again.")
    if skipped:
        print(f"\n{skipped} older messages are not shown: they were sent more than"
              f" {int(FRESH.total_seconds() // 3600)} hours before `{args.reader}` first read {args.topic}."
              f" `read {args.reader} --list` lists them and `--id N` opens one.")


def cmd_wait(args):
    """Block until a message waits for this name, then say so. Only `read` shows messages and moves the cursor,
    so a wait whose output nobody sees loses nothing."""
    jsonl_path, cursors_path, lock_path = paths(args.topic)
    deadline = time.monotonic() + args.timeout if args.timeout > 0 else None
    with open(ROOT / f"{args.topic}.{args.reader}.wait", "a+") as guard:
        try:
            fcntl.flock(guard.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            guard.seek(0)
            raise SystemExit(
                f"Error: process {guard.read().strip() or '?'} already waits as `{args.reader}` in {args.topic}."
                " Two windows must not share a name. If that wait is this window's own, stop it first;"
                " otherwise use a distinct name."
            ) from None
        guard.truncate(0)
        guard.write(f"{os.getpid()}\n")
        guard.flush()
        seen = False
        while True:
            try:
                stat = jsonl_path.stat()
                state = (stat.st_ino, stat.st_size)
            except FileNotFoundError:
                state = None
            if state != seen:
                seen = state
                with locked(lock_path):
                    waiting, _ = unread(load_entries(jsonl_path), load_cursors(cursors_path), args.reader)
                if waiting:
                    print(f"{len(waiting)} unread in {args.topic} for {args.reader}: run `read {args.reader}` now.")
                    return
            if deadline is not None and time.monotonic() >= deadline:
                raise SystemExit(f"No message for {args.reader} in {args.topic} within {args.timeout} s.")
            time.sleep(0.5)


def cmd_clear(args):
    jsonl_path, cursors_path, lock_path = paths(args.topic)
    with locked(lock_path):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        suffix, attempt = f".old.{stamp}", 1
        while any(os.path.lexists(p.with_name(p.name + suffix)) for p in (jsonl_path, cursors_path)):
            attempt += 1
            suffix = f".old.{stamp}-{attempt}"
        archived = False
        for p in (jsonl_path, cursors_path):
            if p.exists():
                p.rename(p.with_name(p.name + suffix))
                archived = True
        # Copies of long messages; the archive keeps their text.
        for p in ROOT.glob(f"{args.topic}.*"):
            if re.fullmatch(r"\d+\.(md|part)", p.name[len(args.topic) + 1:]):
                p.unlink(missing_ok=True)
    if archived:
        print(f"Archived {args.topic} in {ROOT} for every window.")
    else:
        print(f"Nothing to archive for {args.topic}.")


def cmd_rules(args):
    """What differs between clients: this window's default name and how its client waits and leaves its sandbox."""
    clients = load_clients()
    try:
        clients.parse(args.client)
    except argparse.ArgumentTypeError as error:
        raise SystemExit(f"Error: {error}") from None
    row = clients.CLIENTS[args.client]
    project = re.sub(r"[^a-zA-Z0-9_-]", "-", Path.cwd().name)[:48 - len(args.client) - 1]
    print(f"NAME={args.client}-{project}" if project else f"NAME={args.client}")
    print(f"RULES for {row.name}:")
    print("- `NAME` is this window's name when the user gave none: your client and the folder this command ran in.")
    if row.background:
        print(f"- To wait for a reply, run `wait <me>` in the background ({row.background}). When it ends, run"
              " `read`, and start the next `wait` only after that `read` has returned. To stop waiting, stop that"
              " background task.")
    else:
        print("- To wait for a reply, run `wait <me>` in the foreground in a long tool wait and keep the turn open."
              " When it ends, run `read`. Nothing resumes this client once its turn has ended.")
    if row.sandbox:
        print("- If a sandbox denies writing to the mailbox, run `light_channel.py` calls"
              f" {clients.outside_sandbox(args.client)}.")


def build_parsers():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--topic", default="main", type=token("topic"), help="Topic (default: main)")

    parsers = {}

    s = argparse.ArgumentParser(prog="light_channel.py send", parents=[common],
                                description="Post a full Markdown message.")
    s.add_argument("sender", type=token("sender"), help="Your window name (e.g. claude-myproject, codex-myproject)")
    s.add_argument("--to", default="*", type=recipient,
                   help="A window name, a client name for all its windows (claude reaches claude-*), or '*' (default)")
    s.add_argument("--file", help="Read message body from file instead of stdin/argument")
    s.add_argument("message", nargs="?", help="Message text (if omitted, reads from stdin)")
    s.set_defaults(func=cmd_send)
    parsers["send"] = s

    r = argparse.ArgumentParser(prog="light_channel.py read", parents=[common], description="Read unread messages as Markdown.")
    r.add_argument("reader", type=token("reader"), help="Your window name")
    mode = r.add_mutually_exclusive_group()
    mode.add_argument("--peek", action="store_true", help="Show unread messages without marking them read")
    mode.add_argument("--list", action="store_true", help=f"One line per message, the newest {LISTED}; marks nothing read")
    mode.add_argument("--id", type=int, metavar="N", help="Show message #N again; marks nothing read")
    r.set_defaults(func=cmd_read)
    parsers["read"] = r

    w = argparse.ArgumentParser(prog="light_channel.py wait", parents=[common],
                                description="Wait until a message arrives for this window; `read` then shows it.")
    w.add_argument("reader", type=token("reader"), help="Your window name")
    w.add_argument("--timeout", type=int, default=0, help="Give up with an error after this many seconds (default: never)")
    w.set_defaults(func=cmd_wait)
    parsers["wait"] = w

    c = argparse.ArgumentParser(prog="light_channel.py clear", parents=[common],
                                description="Archive the topic for every window and start fresh.")
    c.set_defaults(func=cmd_clear)
    parsers["clear"] = c

    u = argparse.ArgumentParser(prog="light_channel.py rules",
                                description="Print this window's default name and how this client waits.")
    u.add_argument("client", help="Your client's short name; an unknown one lists the valid names")
    u.set_defaults(func=cmd_rules)
    parsers["rules"] = u

    return parsers


def main():
    parsers = build_parsers()
    if len(sys.argv) < 2 or sys.argv[1] not in parsers:
        top = argparse.ArgumentParser(description="light-channel: one Markdown mailbox shared by every agent window.")
        top.add_argument("command", choices=tuple(parsers))
        top.parse_args(sys.argv[1:2])
        return
    args = parsers[sys.argv[1]].parse_intermixed_args(sys.argv[2:])
    try:
        args.func(args)
    except OSError as error:
        if error.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise
        name = getattr(args, "sender", None) or getattr(args, "reader", None) or ""
        how = "outside the sandbox"
        try:
            how = load_clients().outside_sandbox(name.split("-")[0])
        except SystemExit:
            pass        # The advice below still holds without the client table.
        raise SystemExit(f"Error: cannot write the mailbox in {ROOT}: {error}. If a sandbox denies it, run"
                         f" light_channel.py calls {how}.") from None


if __name__ == "__main__":
    main()
