#!/usr/bin/env python3
import argparse
from collections import deque, namedtuple
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parent / "channels"
EXPIRY = 30 * 86400
WORKER_WAIT = 5 * 60
BATCH = 30
LEADER = "leader"
BACKGROUND = (
    "- Keep `wait` in the background ({how}), always armed, also while working. The client resumes the session when"
    " `wait` ends, also after the turn has ended: run `read` then. Start a new `wait` only after the previous one has"
    " ended and that `read` has returned, never two at once: a `wait` started before the `read` reports the same"
    " entries again. A manual `read` (for example before a decision that depends on another participant)"
    " is allowed at any time and does not arm a new `wait`; a `wait` that ends right after it may leave nothing new"
    " to read.\n"
    "- To stop listening, stop that background task."
)
FOREGROUND = (
    "- When you wait, including right after joining without a task and after sending a result, keep the turn active"
    " and run `wait` in a long tool wait. As the leader, also in plan mode, wait this way for a worker's result until"
    " the reply arrives. If the client returns the ID of a running process, wait for the result of that same process."
    " When `wait` ends, run `read` before you wait again.\n"
    "- While working, call `read` roughly once a minute at the nearest break between operations and before a decision"
    " that depends on another participant. React at that read to an assignment, priority change or blocker addressed"
    " to you.\n"
    "- The channel file does not by itself resume a turn the client has ended.\n"
    "- To stop listening, run no further `wait`."
)
BASH = "Bash with `run_in_background: true`"
# Everything the channel knows about a client is its row here; PROTOCOL.md names no client.
#   waiting    how the client keeps `wait` running and stops it
#   subagents  what its mechanism for starting subagents is called
#   pid_var    the variable holding the client's process ID, when its shell does not stay in the session directory
#   sandbox    how it runs a command outside its sandbox
#   more       further rules of its own
Client = namedtuple("Client", "name waiting subagents pid_var sandbox more", defaults=(None, None, None, ()))
CLIENTS = {
    "claude": Client("Claude Code", BACKGROUND.format(how=BASH), "`Agent`", "CLAUDE_PID"),
    "codex": Client("Codex", FOREGROUND, "the tool for starting subagents", more=(
        "In an assigned worktree, run project commands with the worktree as `workdir`, and the original"
        " `<AGENTS>/channel.py` from the session directory as always.",)),
    "kimi": Client("Kimi Code", BACKGROUND.format(how=BASH)),
    "vibe": Client("Vibe", FOREGROUND),
    "agy": Client("Antigravity", BACKGROUND.format(how="`run_command` with `WaitMsBeforeAsync: 500`"),
                  "`invoke_subagent`", sandbox="`BypassSandbox: true`"),
    "qwen": Client("Qwen Code", BACKGROUND.format(how=BASH), pid_var="QWEN_PID"),
    # Grok's shell can run each command in a different directory; grok_session_dir() reads its session registry.
    "grok": Client("Grok", BACKGROUND.format(how="Shell or `run_terminal_command` with `block_until_ms: 0`"),
                   "`spawn_subagent` or the Task tool"),
}
SENDER = re.compile(rf"({'|'.join(CLIENTS)})-[0-9a-f]{{12}}")
MISSING = "Channel is missing or archived. Stop listening and report this to the user."
# A channel file is named <topic>-<12 hex>.txt; shared files are named <channel stem>.<name>.
CHANNEL_NAME = re.compile(r"[a-zA-Z0-9_-]{1,48}-[0-9a-f]{12}\.txt(\.part)?")
SHARED_NAME = re.compile(r"([a-zA-Z0-9_-]{1,48}-[0-9a-f]{12})\..+")


class Missing(Exception):
    """The channel file is gone, or its path now names another file."""


def token(value):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", value):
        raise argparse.ArgumentTypeError("Use 1-48 letters, digits, dashes or underscores.")
    return value


def client(value):
    if value not in CLIENTS:
        raise argparse.ArgumentTypeError(
            "Unknown client. Use one of: " + ", ".join(f"{key} ({row.name})" for key, row in CLIENTS.items()) + ".")
    return value


def rules(agent):
    """What PROTOCOL.md leaves to the client: printed by join, and by `rules` for a session that resumes without it."""
    row = CLIENTS[agent]
    text = [f"RULES for {row.name}:", row.waiting,
            f"- Subagents: {row.subagents or 'the mechanism of this client, if it has one'}."]
    if row.sandbox:
        text.append("- If the terminal sandbox denies writing to `<AGENTS>/channels/`, run `channel.py` calls outside"
                    f" the sandbox ({row.sandbox}).")
    text += [f"- {rule}" for rule in row.more]
    return "\n".join(text)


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


def proc_start(pid):
    """The process's start time in clock ticks since boot (field 22 of /proc/PID/stat), or None."""
    try:
        data = Path(f"/proc/{int(pid)}/stat").read_bytes()
        return int(data[data.rindex(b")") + 2:].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def parent_pid(pid):
    try:
        data = Path(f"/proc/{int(pid)}/stat").read_bytes()
        return int(data[data.rindex(b")") + 2:].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def grok_home():
    return Path(os.environ.get("GROK_HOME") or Path.home() / ".grok")


def grok_rows():
    """Live rows of active_sessions.json: a recycled pid (start time no longer matches) is dropped."""
    try:
        data = json.loads((grok_home() / "active_sessions.json").read_text())
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    rows = []
    for row in data:
        if not isinstance(row, dict):
            continue
        pid, start, cwd = row.get("pid"), row.get("pid_start"), row.get("cwd")
        session = row.get("session_id")
        if isinstance(pid, bool) or not isinstance(pid, int) or isinstance(start, bool) or not isinstance(start, int):
            continue
        if not isinstance(cwd, str) or not cwd or proc_start(pid) != start:
            continue
        rows.append({"pid": pid, "start": start, "cwd": cwd, "session": session if isinstance(session, str) else ""})
    return rows


def grok_session_dir():
    """The session cwd from the registry. Grok's shell can run each command in a different directory."""
    registry = grok_home() / "active_sessions.json"
    rows = grok_rows()
    wanted = os.environ.get("GROK_SESSION_ID") or ""
    if wanted:
        match = [row for row in rows if row["session"] == wanted]
        if not match:
            raise SystemExit(
                "Cannot find the Grok session directory: GROK_SESSION_ID is not a live row in"
                f" {registry}, or /proc is unavailable (Linux only)."
            )
        return Path(match[0]["cwd"])
    ancestors, pid = set(), os.getpid()
    while pid > 1:
        ancestors.add(pid)
        pid = parent_pid(pid)
    match = [row for row in rows if row["pid"] in ancestors]
    if not match:
        raise SystemExit(
            "Cannot find the Grok session directory: no live row in"
            f" {registry} names an ancestor process, or /proc is unavailable (Linux only)."
        )
    directories = {row["cwd"] for row in match}
    if len(directories) != 1:
        raise SystemExit(
            "Cannot find the Grok session directory: several live sessions of this process"
            " name different directories. Set GROK_SESSION_ID."
        )
    return Path(next(iter(directories)))


def session_dir(agent):
    if agent == "grok":
        return grok_session_dir()
    row = CLIENTS[agent]
    if row.pid_var is None:
        return Path.cwd()
    # This client's shell follows every `cd`; its process keeps the directory the session started in.
    try:
        return Path(os.readlink(f"/proc/{int(os.environ[row.pid_var])}/cwd"))
    except (KeyError, ValueError, OSError):
        raise SystemExit(
            f"Cannot find the {row.name} session directory: {row.pid_var} is unset or stale,"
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
        # A queued operation may acquire the lock after another process archives or replaces the channel.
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


def cursor_file(path, sender):
    """Kept beside the channel like a shared file, so archiving and expiry treat it as one."""
    return path.with_name(f"{path.stem}.{sender}.cursor")


def cursor(path, sender, rows):
    """The last line `read` showed this sender; before its first read, the end of its own join."""
    try:
        value = int(cursor_file(path, sender).read_text())
        if 0 <= value <= len(rows):
            return value
    except (OSError, ValueError):
        pass
    for number, line in enumerate(rows, 1):
        if fields(line)[1:] == [sender, "*", "JOIN"]:
            taken_over = number < len(rows) and fields(rows[number])[1:] == [sender, "*", f"LEADER {sender}"]
            return number + taken_over
    raise SystemExit(f"{sender} has not joined this channel; give the line to read from.")


def save_cursor(path, sender, value):
    target = cursor_file(path, sender)
    draft = target.with_name(target.name + ".part")
    draft.write_text(f"{value}\n")
    draft.replace(target)


def wakes(line, sender):
    parts = fields(line)
    return len(parts) >= 4 and parts[1] != sender and parts[2] in (sender, "*")


def show(rows, previous):
    for number, line in rows:
        print(number, line.rstrip("\n"), sep="\t")
        previous = number
    print(f"LAST={previous}")


@contextmanager
def channel_list_lock():
    """Serialize channel selection, creation and archival across joins; never hold this while polling."""
    ROOT.mkdir(exist_ok=True)
    fd = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def archive(path):
    """Called under both the channel-list lock and the channel's exclusive lock."""
    target = path.with_suffix(".old.txt")
    if os.path.lexists(target):
        raise SystemExit(f"Archive already exists: {target}. Both files were kept.")
    return path.rename(target)


def expire():
    """Archive inactive conversations and clean up abandoned drafts and orphaned attachments."""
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
                    if path.suffix == ".part":
                        path.unlink()
                    elif not os.path.lexists(path.with_suffix(".old.txt")):
                        archive(path)
        except (FileNotFoundError, Missing):
            pass
    # Archived conversations keep their attachments under the original names.
    for path in ROOT.glob("*/*"):
        if CHANNEL_NAME.fullmatch(path.name):
            continue
        shared = SHARED_NAME.fullmatch(path.name)
        if shared and not any(path.with_name(shared[1] + suffix).exists() for suffix in (".txt", ".old.txt")):
            if path.is_symlink() or not path.is_dir():
                path.unlink(missing_ok=True)
            else:
                shutil.rmtree(path, ignore_errors=True)
    for folder in ROOT.glob("*"):
        try:
            folder.rmdir()  # Removes only an empty folder, so a channel created meanwhile keeps its own.
        except OSError:
            pass


def create(folder, topic, directory, record, previous):
    """Stage the first entry before rotating the previous conversation."""
    path = folder / f"{topic}-{uuid4().hex[:12]}.txt"
    draft = path.with_suffix(".txt.part")
    folder.mkdir(parents=True, exist_ok=True)
    with draft.open("xb") as stream:
        stream.write(f"# cwd = {directory}\n".encode("utf-8") + record)
    try:
        if previous is None:
            return draft.rename(path)
        with opened(previous, True):
            archived = archive(previous)
            try:
                return draft.rename(path)
            except OSError:
                archived.rename(previous)
                raise
    finally:
        draft.unlink(missing_ok=True)


def channel_path(value):
    """Resolve a CHANNEL argument; any session directory's channel qualifies, a draft or shared file does not."""
    path = value.resolve()
    if value.name.endswith(".old.txt"):
        raise SystemExit("Expected the CHANNEL path returned by join. This is an archive.")
    if path.parent.parent != ROOT or path.suffix != ".txt" or not CHANNEL_NAME.fullmatch(path.name):
        raise SystemExit("Expected the CHANNEL path returned by join.")
    return path


def newest_channel(folder, topic):
    candidates = []
    for path in folder.glob("*.txt"):
        if not CHANNEL_NAME.fullmatch(path.name) or path.is_symlink():
            continue
        if topic is not None and path.stem.rsplit("-", 1)[0] != topic:
            continue
        try:
            candidates.append((path.stat().st_mtime_ns, path))
        except FileNotFoundError:
            continue
    return max(candidates)[1] if candidates else None


def join(args):
    directory = session_dir(args.agent)
    folder = workspace(directory)
    sender = f"{args.agent}-{uuid4().hex[:12]}"
    leader = args.leader or args.new is not None
    explicit = channel_path(args.channel) if args.channel else None
    deadline = time.monotonic() + WORKER_WAIT
    with channel_list_lock():
        expire()
    while True:
        with channel_list_lock():
            path = explicit or newest_channel(folder, args.named)
            if args.new is not None or (leader and path is None):
                path = create(folder, args.new or args.named or "main", directory, entry(sender, "*", "JOIN"), path)
                with opened(path, False) as stream:
                    rows = lines(stream)
                break
            if path is not None:
                try:
                    with opened(path, True) as stream:
                        record = entry(sender, "*", "JOIN")
                        if leader:
                            record += entry(sender, "*", f"LEADER {sender}")
                        stream.write(record)
                        rows = lines(stream)
                    break
                except Missing:
                    if explicit:
                        raise
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SystemExit("No active channel appeared within 5 minutes. Ask the leader to start one.")
        time.sleep(min(1, remaining))
    # DIR is the project the channel serves: the directory recorded when it was created.
    header = rows[0].rstrip("\n") if rows else ""
    if header.startswith("# cwd = "):
        directory = header[len("# cwd = "):]
    print(f"CHANNEL={path}\nSENDER={sender}\nDIR={directory}")
    show(deque(enumerate(rows, 1), maxlen=20), 0)
    print(rules(args.agent))


def wait(path, sender, last):
    """Report that entries wait for the sender. Only `read` shows them and moves the cursor, so a wait whose output
    nobody sees loses nothing."""
    size = None
    while True:
        try:
            current = path.stat().st_size
        except FileNotFoundError:
            raise Missing from None
        if current != size:
            size = current
            with opened(path, False) as stream:
                rows = lines(stream)
                # A manual `read` may have moved the cursor since the last check.
                rows = after(rows, cursor(path, sender, rows) if last is None else last)
            if any(wakes(line, sender) for _, line in rows):
                print(f"NEW={len(rows)}\nRun `read` to see the new entries.")
                return
        time.sleep(1)


def read(path, sender, last):
    with opened(path, False) as stream:
        rows = lines(stream)
        start = cursor(path, sender, rows) if last is None else last
        batch = after(rows, start)[:BATCH]
        show(batch, start)
        end = batch[-1][0] if batch else start
        if end < len(rows):
            print(f"MORE={len(rows) - end}")
        # A line given by the caller always becomes the new place; a join and an empty read store nothing.
        if last is not None or end != start:
            save_cursor(path, sender, end)


def operate(args):
    path = channel_path(args.channel)
    if args.action == "wait":
        return wait(path, args.sender, args.last)
    if args.action == "read":
        return read(path, args.sender, args.last)
    with opened(path, True) as stream:
        rows = lines(stream)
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
p.add_argument("agent", type=client)
roles = p.add_mutually_exclusive_group()
roles.add_argument("--worker", action="store_true", help="join an active channel, waiting up to five minutes (default)")
roles.add_argument("--leader", action="store_true", help="take over an active channel or create one")
g = p.add_mutually_exclusive_group()
g.add_argument("--new", metavar="TOPIC", nargs="?", const="main", type=token)
g.add_argument("--named", metavar="TOPIC", nargs="?", const="main", type=token)
g.add_argument("--channel", metavar="CHANNEL", type=Path)
p = commands.add_parser("archive", help="rename an active channel to .old.txt")
p.add_argument("channel", metavar="CHANNEL", type=Path)
p = commands.add_parser("rules", help="print the rules join printed for this client; writes nothing")
p.add_argument("agent", type=client)
for action in ["send", "read", "wait"]:
    p = commands.add_parser(action)
    p.add_argument("channel", metavar="CHANNEL", type=Path)
    p.add_argument("sender", metavar="SENDER", type=sender_id)
    if action == "send":
        p.add_argument("recipient", metavar="RECIPIENT", type=recipient_id,
                       help="'*' for everyone, 'leader' for the current leader, or a participant's SENDER")
        p.add_argument("message", metavar="MESSAGE")
    if action in ("read", "wait"):
        p.add_argument("last", metavar="LAST", type=int, nargs="?",
                       help="the line to continue after, instead of the last line read showed this SENDER")
args = parser.parse_args()
try:
    if args.action == "join":
        if args.worker and args.new is not None:
            parser.error("--new creates a channel and cannot be used with --worker")
        join(args)
    elif args.action == "rules":
        print(rules(args.agent))
    elif args.action == "archive":
        path = channel_path(args.channel)
        with channel_list_lock(), opened(path, True):
            print(archive(path))
    else:
        operate(args)
except Missing:
    raise SystemExit(MISSING) from None
except OSError as error:
    if error.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
        raise
    agent = getattr(args, "agent", None) or getattr(args, "sender", "").split("-")[0]
    how = CLIENTS[agent].sandbox if agent in CLIENTS else None
    raise SystemExit(f"Cannot write channel data: {error}. If a sandbox denies it, run channel.py calls outside the"
                     f" sandbox{f' ({how})' if how else ''}.") from None
