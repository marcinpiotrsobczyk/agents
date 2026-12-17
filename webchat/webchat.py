#!/usr/bin/env python3
"""Show the chat of the agent session that runs this script as a web page, and pass commands typed there back to it.

  start CLIENT               start or reuse this session's server, print its URLs and how commands reach the agent
  wait KEY LAST              wait for commands numbered above LAST, print them and exit
  stop KEY                   stop the server
  serve KEY NONCE            the server itself; start runs it
"""
import argparse
from bisect import bisect_left, bisect_right, insort
from datetime import datetime, timezone
import errno
import fcntl
import http.client
import http.server
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, quote, urlsplit

HERE = Path(__file__).resolve().parent
LOGS = HERE.parent / "logs"
SCRIPT = HERE / "webchat.py"
PORT_BASE = int(os.environ.get("WEBCHAT_PORT_BASE") or 8123)
PORT_TRIES = 100
WINDOW = 32 << 20          # bytes of transcript read at once
EVENT_CAP = 64 << 10       # characters kept of one event's text or output
POST_CAP = 256 << 10       # bytes of one POST body
QUEUE_CAP = 100_000        # bytes of one message handed to `codex queue`
PAGE = 300                 # transcript events in the first response and in each "load older"
CHANGES_CAP = 1000         # changed events in one /api/events response
BATCH = 30                 # commands printed by one wait
WAIT_BYTES = 64 << 10      # and at most this much of their text, beyond the first
IDLE = 24 * 3600           # an ownerless (Codex) server exits after this long without activity
START_WAIT = 8
UNDELIVERED = 30
SAFE = re.compile(r"[A-Za-z0-9_.-]{1,128}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
WEB = re.compile(r"\[web #(\d+)\] ?")
STATIC = {"/": ("page.html", "text/html; charset=utf-8"),
          "/page.js": ("page.js", "text/javascript; charset=utf-8"),
          "/page.css": ("page.css", "text/css; charset=utf-8")}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src data:;"
       " frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


def load_clients():
    """clients.py sits in the directory above the real script, wherever the link that ran it is."""
    path = HERE.parent / "clients.py"
    spec = importlib.util.spec_from_file_location("clients", path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except FileNotFoundError:
        raise SystemExit(f"Missing {path}: webchat.py needs the clients.py of its repository.") from None
    return module


clients = load_clients()


def now_ms():
    return int(time.time() * 1000)


def stamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def ms(value):
    """Epoch milliseconds from an ISO timestamp (Z allowed on Python 3.10) or a number; 0 when unknown."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value if value > 1e11 else value * 1000)
    if isinstance(value, str) and value:
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            # Python 3.10 takes only 3 or 6 fraction digits; some clients write 9.
            match = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)?$", value)
            if not match:
                return 0
            fraction = "." + match[2][:6].ljust(6, "0") if match[2] else ""
            moment = datetime.fromisoformat(match[1] + fraction + (match[3] or "Z").replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return int(moment.timestamp() * 1000)
    return 0


def clip(text, cap=EVENT_CAP):
    if not isinstance(text, str):
        text = "" if text is None else json.dumps(text, ensure_ascii=False)
    if len(text) <= cap:
        return text
    return text[:cap] + f"\n… [{len(text) - cap} more characters not shown]"


# ---------------------------------------------------------------- processes

def proc_start(pid):
    """The process's start time in clock ticks since boot (field 22 of /proc/PID/stat), or None."""
    try:
        data = Path(f"/proc/{int(pid)}/stat").read_bytes()
        return int(data[data.rindex(b")") + 2:].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def proc_epoch(pid):
    start = proc_start(pid)
    if start is None:
        return None
    try:
        boot = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                    if line.startswith("btime "))
    except (OSError, StopIteration, ValueError):
        return None
    return boot + start / os.sysconf("SC_CLK_TCK")


def parent(pid):
    try:
        data = Path(f"/proc/{pid}/stat").read_bytes()
        return int(data[data.rindex(b")") + 2:].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def owner_alive(owner):
    return owner is None or proc_start(owner["pid"]) == owner["start"]


def server_running(state):
    try:
        args = Path(f"/proc/{int(state['pid'])}/cmdline").read_bytes().split(b"\0")
    except (OSError, KeyError, ValueError, TypeError):
        return False
    return b"serve" in args and state.get("key", "").encode() in args and state.get("nonce", "").encode() in args


# ---------------------------------------------------------------- files

def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def write_private(path, data):
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with open(fd, "w") as stream:
        json.dump(data, stream, indent=1)
    os.replace(temp, path)


def append_line(path, record):
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with open(fd, "ab", buffering=0) as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.write(json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n")


def read_lines(path):
    """Complete JSON lines of a file that other processes append to; a partial last line is left for later."""
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        return []
    records = []
    for line in data[:data.rfind(b"\n") + 1].split(b"\n"):
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    return records


def append_inbox(folder, text, peer):
    fd = os.open(folder / "inbox.jsonl", os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
    with open(fd, "r+b", buffering=0) as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        data = stream.read()
        numbers = [0]
        for line in data.split(b"\n"):
            try:
                numbers.append(int(json.loads(line)["n"]))
            except (ValueError, KeyError, TypeError):
                continue
        number = max(numbers) + 1
        record = {"n": number, "ts": now_ms(), "text": text, "peer": peer}
        # A line cut short by a crash must not swallow the next entry.
        prefix = b"\n" if data and not data.endswith(b"\n") else b""
        stream.write(prefix + json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n")
    return number


def armed(folder):
    """Whether a wait holds its shared lock on listening.lock; the probe never blocks."""
    try:
        fd = os.open(folder / "listening.lock", os.O_RDONLY | os.O_CREAT, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def check_key(value):
    if not KEY.fullmatch(value):
        raise argparse.ArgumentTypeError("Expected the KEY printed by start, e.g. claude-1234-5678.")
    return value


# ---------------------------------------------------------------- sessions

def claude_home():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def claude_session(home, pid):
    data = read_json(home / "sessions" / f"{pid}.json")
    if isinstance(data, dict) and isinstance(data.get("sessionId"), str) and SAFE.fullmatch(data["sessionId"]):
        return data["sessionId"], data
    return None, data if isinstance(data, dict) else {}


def claude_transcript(home, session):
    found = [path for path in home.glob(f"projects/*/{session}.jsonl") if path.is_file()]
    return str(max(found, key=lambda path: path.stat().st_mtime)) if found else None


def resolve_claude():
    try:
        pid = int(os.environ["CLAUDE_PID"])
    except (KeyError, ValueError):
        raise SystemExit("CLAUDE_PID is unset: run this from a Claude Code tool call.") from None
    start = proc_start(pid)
    if start is None:
        raise SystemExit(f"Cannot read /proc/{pid}/stat: the Claude Code process is gone, or this is not Linux.")
    home = claude_home()
    session, info = claude_session(home, pid)
    session = session or os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not session or not SAFE.fullmatch(session):
        raise SystemExit(f"Cannot find this Claude Code session's id in {home / 'sessions'} or CLAUDE_CODE_SESSION_ID.")
    transcript = claude_transcript(home, session)
    if not transcript:
        raise SystemExit(f"Cannot find the transcript {home}/projects/*/{session}.jsonl.")
    return {"client": "claude", "key": f"claude-{pid}-{start}", "transcript": transcript, "session": session,
            "owner": {"pid": pid, "start": start}, "home": str(home), "cwd": info.get("cwd") or os.getcwd(),
            "title": info.get("name") or ""}


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def codex_rollout(home, thread):
    def version(path):
        match = re.search(r"(\d+)$", path.stem)
        return int(match[1]) if match else -1

    for database in sorted(home.glob("state_*.sqlite"), key=version, reverse=True):
        try:
            connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
            try:
                row = connection.execute("select rollout_path from threads where id = ?", (thread,)).fetchone()
            finally:
                connection.close()
        except sqlite3.Error:
            continue
        if row and row[0] and Path(row[0]).is_file():
            return row[0]
    for folder in ("sessions", "archived_sessions"):
        for path in sorted((home / folder).rglob(f"rollout-*{thread}.jsonl")):
            ids = UUID.findall(path.name)
            if ids and ids[-1] == thread:
                return str(path)
    return None


def codex_queue():
    """How to run `codex queue` from the detached server, or None when this machine's Codex lacks it."""
    found = shutil.which("codex")
    if not found:
        return None
    node = shutil.which("node")
    # An npm install is a node script behind a per-shell PATH entry; keep its interpreter reachable.
    search = os.pathsep.join(filter(None, [os.path.dirname(os.path.realpath(node)) if node else "",
                                           os.environ.get("PATH", "")]))
    argv = [os.path.realpath(found)]
    try:
        result = subprocess.run([*argv, "queue", "--help"], env={**os.environ, "PATH": search},
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or b"--thread" not in result.stdout or b"--message" not in result.stdout:
        return None
    return {"argv": argv, "path": search}


def resolve_codex():
    thread = os.environ.get("CODEX_THREAD_ID", "")
    if not UUID.fullmatch(thread):
        raise SystemExit("CODEX_THREAD_ID is unset or malformed: run this from a Codex tool call.")
    home = codex_home()
    rollout = codex_rollout(home, thread)
    if not rollout:
        raise SystemExit(f"Cannot find the rollout of thread {thread} under {home}.")
    return {"client": "codex", "key": f"codex-{thread}", "transcript": rollout, "session": thread,
            "owner": None, "home": str(home), "cwd": os.getcwd(), "title": ""}


def kimi_home():
    return Path(os.environ.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code")


def kimi_locks(home):
    locks = {}
    for path in (home / "locks" / "sessions").glob("*.lock"):
        data = read_json(path)
        if isinstance(data, dict) and isinstance(data.get("pid"), int) and SAFE.fullmatch(path.stem):
            locks[path.stem] = data
    return locks


def resolve_kimi():
    home = kimi_home()
    session, workspace = os.environ.get("KIMI_CODE_SESSION_ID", ""), os.environ.get("KIMI_CODE_WORKSPACE_ID", "")
    locks = kimi_locks(home)
    wire = None
    if SAFE.fullmatch(session) and SAFE.fullmatch(workspace):
        bare = session.removeprefix("session_")
        for name in dict.fromkeys((session, "session_" + bare, bare)):
            path = home / "sessions" / workspace / name / "agents" / "main" / "wire.jsonl"
            if path.is_file():
                wire, session = path, name
                break
    if wire is None:
        # Without the environment, the session is the lock held by a process this command descends from.
        holders = {data["pid"]: name for name, data in locks.items()}
        pid = os.getppid()
        while pid > 1 and pid not in holders:
            pid = parent(pid)
        found = sorted((home / "sessions").glob(f"*/{holders[pid]}/agents/main/wire.jsonl")) if pid in holders else []
        if len(found) != 1:
            raise SystemExit("Cannot identify this Kimi Code session: KIMI_CODE_SESSION_ID and"
                             " KIMI_CODE_WORKSPACE_ID are unset and no session lock names an ancestor process.")
        wire, session = found[0], holders[pid]
    lock = locks.get(session) or {}
    pid, started = lock.get("pid"), lock.get("startedAt")
    began = proc_epoch(pid) if isinstance(pid, int) else None
    if began is None or not isinstance(started, (int, float)) or began > started / 1000 + 2:
        raise SystemExit(f"Cannot identify the Kimi Code process of {session}: its lock in"
                         f" {home / 'locks' / 'sessions'} names no live process that started before it.")
    return {"client": "kimi", "key": f"kimi-{session}", "transcript": str(wire), "session": session,
            "owner": {"pid": pid, "start": proc_start(pid)}, "home": str(home), "cwd": os.getcwd(), "title": ""}


def agy_sandboxed():
    """Whether an Antigravity tool call runs inside its PID- and network-isolated terminal sandbox."""
    if os.environ.get("ANTIGRAVITY_AGENT") != "1":
        return False
    try:
        args = Path("/proc/1/cmdline").read_bytes().split(b"\0")
        first = os.fsdecode(args[0]) if args and args[0] else ""
        exe = os.environ.get("ANTIGRAVITY_AGENTAPI_EXE") or ""
        return Path("/proc/1/comm").read_text().strip() == "exe" and (
            Path(first).name == "agy" or (bool(exe) and Path(first) == Path(exe)))
    except OSError:
        return False


def agy_home():
    app = os.environ.get("ANTIGRAVITY_APP_DATA_DIR")
    if app:
        return Path(app)
    gemini = Path(os.environ.get("ANTIGRAVITY_GEMINI_DIR") or Path.home() / ".gemini")
    return gemini / "antigravity-cli"


def agy_owner():
    exe = os.environ.get("ANTIGRAVITY_AGENTAPI_EXE") or ""
    target = os.path.realpath(exe) if exe else None
    found = None
    pid = os.getppid()
    while pid > 1:
        try:
            args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            first = os.fsdecode(args[0]) if args and args[0] else ""
        except OSError:
            first = ""
        try:
            real = os.path.realpath(f"/proc/{pid}/exe")
        except OSError:
            real = ""
        match = (real == target or (first and os.path.realpath(first) == target)) if target else (
            Path(first).name == "agy" or Path(real).name == "agy")
        start = proc_start(pid) if match else None
        if start is not None:
            found = {"pid": pid, "start": start}
        pid = parent(pid)
    return found


def agy_title(session):
    address = os.environ.get("ANTIGRAVITY_LS_ADDRESS") or ""
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN") or ""
    if not token or not address.startswith(("localhost:", "127.0.0.1:")):
        return ""
    host, _, port = address.partition(":")
    try:
        connection = http.client.HTTPConnection(host, int(port), timeout=0.5)
        try:
            connection.request("POST", "/product.v1.ConversationService/GetConversation",
                               body=json.dumps({"conversationId": session}).encode("utf-8"),
                               headers={"Content-Type": "application/json", "Connect-Protocol-Version": "1",
                                        "x-antigravity-csrf-token": token})
            data = json.loads(connection.getresponse().read())
        finally:
            connection.close()
    except (OSError, ValueError, http.client.HTTPException):
        return ""
    if not isinstance(data, dict):
        return ""
    return ((data.get("annotations") or {}).get("title")
            or (data.get("state") or {}).get("summary") or "").strip()


def resolve_agy():
    session = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "")
    if not SAFE.fullmatch(session):
        raise SystemExit("ANTIGRAVITY_CONVERSATION_ID is unset or malformed:"
                         " run this from an Antigravity tool call.")
    home = agy_home()
    logs = home / "brain" / session / ".system_generated" / "logs"
    transcript = next((str(path) for name in ("transcript_full.jsonl", "transcript.jsonl")
                       if (path := logs / name).is_file()), None)
    if not transcript:
        raise SystemExit(f"Cannot find the transcript of conversation {session} under {logs}.")
    return {"client": "agy", "key": f"agy-{session}", "transcript": transcript, "session": session,
            "owner": agy_owner(), "home": str(home), "cwd": os.getcwd(), "title": agy_title(session)}


def qwen_home():
    return Path(os.environ.get("QWEN_CONFIG_DIR") or Path.home() / ".qwen")


def qwen_session(home, pid):
    """Qwen keeps a log segment of each live session open; its path names the session id.

    The id without a transcript under projects/ belongs to an internal runtime, not a chat session.
    """
    found = []
    try:
        for entry in Path(f"/proc/{pid}/fd").iterdir():
            try:
                target = os.readlink(entry)
            except OSError:
                continue
            match = re.search(r"/logs/sessions/[^/]+/([0-9a-f-]+)/segments/", target)
            if match and SAFE.fullmatch(match[1]) and target.endswith(f"-p{pid}.jsonl"):
                found.append(match[1])
    except OSError:
        pass
    candidates = [(session, transcript) for session in dict.fromkeys(found)
                  if (transcript := claude_transcript(home, session))]
    if not candidates:
        return None, None
    # After /clear the process may hold segments of both sessions; the live transcript is the newest.
    return max(candidates, key=lambda pair: Path(pair[1]).stat().st_mtime)


def resolve_qwen():
    try:
        pid = int(os.environ["QWEN_PID"])
    except (KeyError, ValueError):
        raise SystemExit("QWEN_PID is unset: run this from a Qwen Code tool call.") from None
    start = proc_start(pid)
    if start is None:
        raise SystemExit(f"Cannot read /proc/{pid}/stat: the Qwen Code process is gone, or this is not Linux.")
    home = qwen_home()
    session = os.environ.get("QWEN_SESSION_ID") or ""
    transcript = claude_transcript(home, session) if SAFE.fullmatch(session) else None
    if not transcript:
        session, transcript = qwen_session(home, pid)
    if not transcript:
        raise SystemExit(f"Cannot find this Qwen Code session's transcript under {home}/projects: neither"
                         " QWEN_SESSION_ID nor an open log segment names a session with one.")
    try:
        cwd = os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        cwd = os.getcwd()
    return {"client": "qwen", "key": f"qwen-{pid}-{start}", "transcript": transcript, "session": session,
            "owner": {"pid": pid, "start": start}, "home": str(home), "cwd": cwd, "title": ""}


def grok_home():
    return Path(os.environ.get("GROK_HOME") or Path.home() / ".grok")


def grok_rows():
    """Live rows of active_sessions.json. A recycled pid, whose start time no longer matches, is dropped."""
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
        pid, start, cwd, session = row.get("pid"), row.get("pid_start"), row.get("cwd"), row.get("session_id")
        if isinstance(pid, bool) or not isinstance(pid, int) or isinstance(start, bool) or not isinstance(start, int):
            continue
        if not isinstance(cwd, str) or not cwd or not isinstance(session, str) or not SAFE.fullmatch(session):
            continue
        if proc_start(pid) != start:
            continue
        rows.append({"pid": pid, "start": start, "cwd": cwd, "session": session})
    return rows


def grok_select(rows):
    """The row for this call: GROK_SESSION_ID when it names a live row, otherwise the ancestor process."""
    registry = grok_home() / "active_sessions.json"
    wanted = os.environ.get("GROK_SESSION_ID") or ""
    if wanted:
        match = [row for row in rows if row["session"] == wanted]
        if not match:
            raise SystemExit("Cannot find the Grok session: GROK_SESSION_ID is not a live row in"
                             f" {registry}, or /proc is unavailable (Linux only).")
        return match[0]
    ancestors, pid = set(), os.getpid()
    while pid > 1:
        ancestors.add(pid)
        pid = parent(pid)
    match = [row for row in rows if row["pid"] in ancestors]
    if not match:
        raise SystemExit("Cannot find the Grok session directory: no live row in"
                         f" {registry} names an ancestor process, or /proc is unavailable (Linux only).")
    if len({row["cwd"] for row in match}) != 1 or len({row["session"] for row in match}) != 1:
        raise SystemExit("Cannot find the Grok session: several live sessions of this process are open."
                         " Set GROK_SESSION_ID.")
    return match[0]


def grok_owner_row(owner):
    """The single live row of the process that started this page, or None when that is ambiguous."""
    if not owner:
        return None
    rows = [row for row in grok_rows() if row["pid"] == owner.get("pid") and row["start"] == owner.get("start")]
    return rows[0] if len(rows) == 1 else None


def grok_host_transcript(home, session):
    root = home / "agent-host" / "projects"
    if not root.is_dir():
        return None
    found = [path for path in root.glob(f"*/agent-transcripts/{session}/{session}.jsonl") if path.is_file()]
    return max(found, key=lambda path: path.stat().st_mtime) if found else None


def grok_cli_transcript(home, cwd, session):
    """updates.jsonl under the URL-encoded cwd, or under the group whose .cwd file names it when that name is too long."""
    sessions = home / "sessions"
    encoded = quote(cwd, safe="")
    if len(os.fsencode(encoded)) <= 255:
        path = sessions / encoded / session / "updates.jsonl"
        return path if path.is_file() else None
    if not sessions.is_dir():
        return None
    for child in sessions.iterdir():
        try:
            recorded = (child / ".cwd").read_text().strip("\n")
        except OSError:
            continue
        path = child / session / "updates.jsonl"
        if recorded == cwd and path.is_file():
            return path
    return None


def grok_transcript(home, row):
    """The agent-host chat log when this session has one; otherwise the CLI's updates.jsonl."""
    host = grok_host_transcript(home, row["session"])
    if host:
        return str(host)
    cli = grok_cli_transcript(home, row["cwd"], row["session"])
    return str(cli) if cli else None


def grok_title(home, session, transcript):
    meta = read_json(home / "agent-host" / "sessions" / session / "meta.json")
    if isinstance(meta, dict) and isinstance(meta.get("title"), str) and meta["title"].strip():
        return meta["title"].strip()
    summary = read_json(Path(transcript).parent / "summary.json") if str(transcript).endswith("updates.jsonl") else None
    if isinstance(summary, dict):
        for key in ("generated_title", "session_summary"):
            value = summary.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def resolve_grok():
    home = grok_home()
    row = grok_select(grok_rows())
    transcript = grok_transcript(home, row)
    if not transcript:
        raise SystemExit(f"Cannot find the transcript of Grok session {row['session']} under"
                         f" {home}/agent-host or {home}/sessions.")
    return {"client": "grok", "key": f"grok-{row['pid']}-{row['start']}", "transcript": transcript,
            "session": row["session"], "owner": {"pid": row["pid"], "start": row["start"]},
            "home": str(home), "cwd": row["cwd"], "title": grok_title(home, row["session"], transcript)}


RESOLVERS = {"claude": resolve_claude, "codex": resolve_codex, "kimi": resolve_kimi, "agy": resolve_agy,
             "qwen": resolve_qwen, "grok": resolve_grok}
# What webchat knows about a client beyond its row in clients.py is code: its resolver here and its normalizer
# below. A client of that table without them is refused by name.
CLIENTS = tuple(key for key in clients.CLIENTS if key in RESOLVERS)
REARM = {key: clients.CLIENTS[key].invoke.format(skill="webchat") for key in CLIENTS}
KEY = re.compile(rf"({'|'.join(CLIENTS)})-[A-Za-z0-9_.-]{{1,120}}")


# ---------------------------------------------------------------- normalizers

def event(key, ord, ts, kind, text="", **fields):
    return {"key": key, "ord": ord, "ts": ts, "kind": kind, "text": clip(text), **fields}


def summarize(data):
    """One line naming what a tool call works on."""
    if isinstance(data, dict):
        for field in ("command", "cmd", "CommandLine", "file_path", "path", "Path", "pattern", "url", "query",
                      "description", "prompt", "Prompt", "toolSummary", "skill", "subject"):
            value = data.get(field)
            if isinstance(value, str) and value.strip():
                return clip(value, 2000)
        return clip(json.dumps(data, ensure_ascii=False), 2000)
    return clip(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), 2000)


def detail(data):
    if isinstance(data, str):
        return clip(data)
    return clip(json.dumps(data, ensure_ascii=False, indent=1)) if data not in (None, {}, []) else ""


def blocks_text(content):
    """Text of a content value: a string, or a list of text/image blocks in any client's spelling."""
    if isinstance(content, str):
        return content
    parts = []
    for block in content if isinstance(content, list) else [content]:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict):
            kind = str(block.get("type", "")).lower()
            if "image" in kind:
                parts.append("[image]")
            elif isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block.get("content"), (str, list)):
                parts.append(blocks_text(block["content"]))
            elif isinstance(block.get("output"), str):
                parts.append(block["output"])
    return "\n".join(part for part in parts if part)


def mentions_us(*values):
    return any(isinstance(value, str) and "webchat.py" in value for value in values)


class Normalizer:
    """Turns transcript records into display events; a later record can complete an earlier event."""

    def __init__(self):
        self.known = {}     # key -> latest event that a later record may complete
        self.calls = {}     # tool call id -> event key
        self.orphans = {}   # tool call id -> a result shown alone because its call was not read yet
        self.extra = []     # events a call produces besides itself
        self.busy = False
        self.legacy = False

    def feed(self, record, ord):
        out = self.parse(record, ord) + self.extra
        self.extra = []
        return out

    def tool(self, call, key, ord, ts, name, data, running=True, **fields):
        self.calls[call] = key
        text = summarize(data)
        made = event(key, ord, ts, "tool", "", name=clip(str(name), 200), input=text, detail=detail(data),
                     output="", is_error=False, running=running, dim=mentions_us(text), **fields)
        orphan = self.orphans.pop(call, None)
        if orphan:
            # The result was read first (it sat after a window boundary): fold it in and drop its own line.
            made = {**made, "output": orphan["output"], "is_error": orphan["is_error"], "running": False}
            self.extra.append({**orphan, "kind": "gone"})
        self.known[key] = made
        return made

    def result(self, call, key, ord, ts, output, is_error):
        """Merge a tool result into its call, or show it alone when the call is outside what was read."""
        target = self.calls.get(call)
        if target in self.known:
            merged = {**self.known[target], "output": clip(output), "is_error": bool(is_error), "running": False}
            self.known[target] = merged
            return merged
        alone = event(key, ord, ts, "result", "", output=clip(output), is_error=bool(is_error))
        if call:
            self.orphans[call] = alone
        return alone


class Claude(Normalizer):
    TAGS = re.compile(r"<(command-name|command-args|local-command-stdout|local-command-stderr|bash-input|"
                      r"bash-stdout|bash-stderr|summary)>(.*?)</\1>", re.S)

    def tags(self, text):
        return {name: value.strip() for name, value in self.TAGS.findall(text)}

    def user_text(self, key, ord, ts, text, origin):
        stripped = text.strip()
        if not stripped:
            return []
        if origin == "task-notification" or stripped.startswith("<task-notification>"):
            found = self.tags(stripped)
            return [event(key, ord, ts, "system", found.get("summary") or "A background task finished.")]
        if stripped.startswith(("<command-name>", "<command-message>")):
            found = self.tags(stripped)
            return [event(key, ord, ts, "system", f"{found.get('command-name', '')} {found.get('command-args', '')}"
                          .strip(), command=True)]
        if stripped.startswith(("<local-command-stdout>", "<local-command-stderr>", "<bash-stdout>",
                                "<bash-stderr>")):
            found = self.tags(stripped)
            output = "\n".join(value for name, value in found.items() if name.endswith(("stdout", "stderr")) and value)
            return [event(key, ord, ts, "result", "", output=clip(output), is_error=False)] if output else []
        if stripped.startswith("<bash-input>"):
            return [event(key, ord, ts, "user", "! " + self.tags(stripped).get("bash-input", ""))]
        if stripped.startswith("<local-command-caveat>") or stripped.startswith("<system-reminder>"):
            return []
        if stripped.startswith("[Request interrupted"):
            self.busy = False
            return [event(key, ord, ts, "system", stripped)]
        self.busy = True
        if origin not in (None, "human", "user"):
            return [event(key, ord, ts, "user", text, via=str(origin))]
        return [event(key, ord, ts, "user", text)]

    def parse(self, record, ord):
        kind = record.get("type")
        if record.get("isSidechain") or kind not in ("user", "assistant", "attachment", "system"):
            return []
        ts = ms(record.get("timestamp"))
        uuid = record.get("uuid") or f"{kind}:{record.get('timestamp')}"
        out = []
        if kind == "system" and record.get("subtype") == "turn_duration":
            self.busy = False
        elif kind == "assistant":
            self.busy = (record.get("message") or {}).get("stop_reason") != "end_turn"
        if kind == "user":
            # A compaction summary is model input; the compact_boundary record already marks the spot.
            if record.get("isMeta") or record.get("isCompactSummary") or record.get("isVisibleInTranscriptOnly"):
                return []
            content = (record.get("message") or {}).get("content")
            origin = (record.get("origin") or {}).get("kind")
            if isinstance(content, str):
                return self.user_text(uuid, ord, ts, content, origin)
            for index, block in enumerate(content or []):
                if not isinstance(block, dict):
                    continue
                key, at = f"{uuid}:{index}", ord + min(index, 99)
                if block.get("type") == "text":
                    out += self.user_text(key, at, ts, block.get("text") or "", origin)
                elif block.get("type") == "image":
                    out.append(event(key, at, ts, "user", "[image]"))
                elif block.get("type") == "tool_result":
                    self.busy = True
                    out.append(self.result(block.get("tool_use_id"), key, at, ts, blocks_text(block.get("content")),
                                           block.get("is_error")))
        elif kind == "assistant":
            for index, block in enumerate((record.get("message") or {}).get("content") or []):
                if not isinstance(block, dict):
                    continue
                key, at, part = f"{uuid}:{index}", ord + min(index, 99), block.get("type")
                if part == "text" and (block.get("text") or "").strip():
                    out.append(event(key, at, ts, "assistant", block["text"]))
                elif part == "thinking" and (block.get("thinking") or "").strip():
                    out.append(event(key, at, ts, "thinking", block["thinking"]))
                elif part in ("tool_use", "server_tool_use"):
                    out.append(self.tool(block.get("id"), key, at, ts, block.get("name", "tool"), block.get("input")))
                elif isinstance(part, str) and part.endswith("_tool_result"):
                    out.append(self.result(block.get("tool_use_id"), key, at, ts, blocks_text(block.get("content")),
                                           False))
        elif kind == "attachment":
            attachment = record.get("attachment") or {}
            if attachment.get("type") != "queued_command":
                return []
            prompt = blocks_text(attachment.get("prompt"))
            if attachment.get("commandMode") == "prompt":
                origin = (attachment.get("origin") or {}).get("kind")
                return self.user_text(uuid, ord, ts, prompt, None if origin in ("human", "user") else origin)
            found = self.tags(prompt)
            return [event(uuid, ord, ts, "system", found.get("summary") or prompt[:2000])]
        else:
            subtype = record.get("subtype")
            if subtype == "compact_boundary":
                return [event(uuid, ord, ts, "system", "Conversation compacted.")]
            if subtype == "away_summary":
                return [event(uuid, ord, ts, "system", str(record.get("content") or ""))]
            if subtype == "local_command":
                return self.user_text(uuid, ord, ts, str(record.get("content") or ""), None)
        return out


class Codex(Normalizer):
    SKIP_USER = ("<environment_context>", "<user_instructions>", "<permissions instructions>", "# AGENTS.md",
                 "<user_shell_command>", "<turn_aborted>")

    def __init__(self):
        super().__init__()
        self.echoes = {}    # web entry number -> handled?

    def wanted(self, line):
        """Cheap filter before json.loads: rollouts are mostly token counts and model-side records."""
        head = line[:400]
        if b'"event_msg"' in head:
            return b'"token_count"' not in head
        return (self.legacy and b'"response_item"' in head) or b'"compacted"' in head

    def user(self, key, ord, ts, text):
        match = WEB.match(text)
        if match:
            number = int(match[1])
            self.echoes.setdefault(number, False)
            return [{"key": f"w:{number}", "kind": "echo", "n": number, "ts": ts, "text": clip(text[match.end():])}]
        return [event(key, ord, ts, "user", text)]

    def turn_over(self):
        self.busy = False
        done = [number for number, handled in self.echoes.items() if not handled]
        for number in done:
            self.echoes[number] = True
        return [{"key": f"w:{number}", "kind": "handled", "n": number} for number in done]

    def item(self, item, ord, ts, running):
        kind, key = item.get("type"), item.get("id") or f"item:{ts}:{ord}"
        if kind == "UserMessage":
            text = blocks_text(item.get("content"))
            return self.user(key, ord, ts, text) if text.strip() else []
        if kind == "AgentMessage":
            text = blocks_text(item.get("content"))
            return [event(key, ord, ts, "assistant", text)] if text.strip() else []
        if kind == "Reasoning":
            text = blocks_text(item.get("summary_text") or item.get("summary") or [])
            return [event(key, ord, ts, "thinking", text)] if text.strip() else []
        if kind == "CommandExecution":
            command = item.get("command")
            if isinstance(command, list):
                command = command[2] if len(command) >= 3 and command[1] in ("-lc", "-c") else shlex.join(command)
            made = self.tool(key, key, ord, ts, "exec", command, running=running)
            code = item.get("exit_code")
            if not running:
                made = {**made, "output": clip(item.get("aggregated_output") or ""), "running": False,
                        "is_error": (code not in (0, None)) or item.get("status") in ("failed", "declined")}
                self.known[key] = made
            return [made]
        if kind == "FileChange":
            changes = item.get("changes") or {}
            paths = ", ".join(changes) if isinstance(changes, dict) else ""
            diffs = "\n".join(f"{path}\n{change.get('unified_diff', '')}" for path, change in changes.items()
                              if isinstance(change, dict)) if isinstance(changes, dict) else ""
            made = self.tool(key, key, ord, ts, "edit", paths, running=running)
            made = {**made, "output": clip(diffs), "running": running,
                    "is_error": item.get("status") in ("failed", "declined")}
            self.known[key] = made
            return [made]
        if kind == "McpToolCall":
            name = ".".join(str(part) for part in (item.get("server"), item.get("tool")) if part) or "mcp"
            made = self.tool(key, key, ord, ts, name, item.get("arguments"), running=running)
            if not running:
                output = item.get("error") or item.get("result")
                made = {**made, "output": clip(blocks_text(output) if isinstance(output, (list, dict)) and
                                               blocks_text(output) else output or ""),
                        "running": False, "is_error": bool(item.get("error")) or item.get("status") == "failed"}
                self.known[key] = made
            return [made]
        if kind == "WebSearch":
            return [self.tool(key, key, ord, ts, "web_search", item.get("query") or "", running=running)]
        # Any other item type gets a dimmed line naming it, so new Codex item types stay visible.
        label = item.get("kind") or item.get("path") or item.get("agent_path") or ""
        made = self.tool(key, key, ord, ts, str(kind), str(label), running=running)
        made = {**made, "dim": True}
        self.known[key] = made
        return [made]

    def parse(self, record, ord):
        kind, payload = record.get("type"), record.get("payload") or {}
        ts = ms(record.get("timestamp"))
        # Keys outlive a re-read of a replaced file, so they come from the record, not its offset.
        stable = f"{kind}:{payload.get('type')}:{record.get('timestamp')}"
        if kind == "compacted":
            return [event(stable, ord, ts, "system", "Conversation compacted.")]
        if kind == "event_msg":
            sub = payload.get("type")
            if sub in ("item_completed", "item_started") and isinstance(payload.get("item"), dict):
                self.legacy = False
                return self.item(payload["item"], ord, ts, sub == "item_started")
            if sub == "task_started":
                self.busy = True
                return []
            if sub == "task_complete":
                return self.turn_over()
            if sub == "turn_aborted":
                return self.turn_over() + [event(stable, ord, ts, "system",
                                                 f"Turn aborted ({payload.get('reason') or 'unknown reason'}).")]
            if sub == "context_compacted":
                return [event(stable, ord, ts, "system", "Conversation compacted.")]
            return []
        if kind != "response_item" or not self.legacy:
            return []
        # Older Codex wrote no item events; the model-side records are all there is.
        sub, key = payload.get("type"), payload.get("id") or payload.get("call_id") or stable
        if sub == "message":
            text = blocks_text(payload.get("content"))
            if payload.get("role") == "user" and text.strip() and not text.lstrip().startswith(self.SKIP_USER):
                return self.user(key, ord, ts, text)
            if payload.get("role") == "assistant" and text.strip():
                return [event(key, ord, ts, "assistant", text)]
        elif sub == "reasoning":
            text = blocks_text(payload.get("summary") or [])
            return [event(key, ord, ts, "thinking", text)] if text.strip() else []
        elif sub in ("function_call", "custom_tool_call", "local_shell_call"):
            data = payload.get("arguments") or payload.get("input") or payload.get("action")
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except ValueError:
                    pass
            call = payload.get("call_id") or key
            return [self.tool(call, f"c:{call}", ord, ts, payload.get("name") or "shell", data)]
        elif sub in ("function_call_output", "custom_tool_call_output"):
            output = payload.get("output")
            if isinstance(output, dict):
                output = output.get("content") or output.get("output") or json.dumps(output)
            return [self.result(payload.get("call_id"), key, ord, ts, blocks_text(output), False)]
        return []


class Kimi(Normalizer):
    SKILL = re.compile(r'<skill-loaded name="([^"]+)"')

    def parse(self, record, ord):
        kind = record.get("type")
        ts = ms(record.get("time"))
        stable = f"{kind}:{record.get('time')}:{record.get('turnId')}"
        if kind == "turn.prompt":
            self.busy = True
            origin = (record.get("origin") or {}).get("kind")
            text = blocks_text(record.get("input"))
            key = str(record.get("promptId") or stable)
            if not text.strip():
                return []
            if origin == "user":
                return [event(key, ord, ts, "user", text)]
            title = re.search(r"^Title: (.*)$", text, re.M)
            lines = [line for line in text.splitlines() if line.strip() and not line.startswith(
                ("<", "Title:", "Severity:", "Wall time:", "Read the output file"))]
            summary = " — ".join(filter(None, [title[1] if title else "", lines[0] if lines else ""]))
            return [event(key, ord, ts, "system", summary or text[:500])]
        if kind == "context.append_message":
            message = record.get("message") or {}
            if (message.get("origin") or {}).get("kind") == "skill_activation":
                found = self.SKILL.search(blocks_text(message.get("content")))
                return [event(str(message.get("id") or stable), ord, ts, "system",
                              f"Skill loaded: {found[1] if found else '?'}")]
            return []
        if kind == "turn.ended":
            self.busy = False
            reason = record.get("reason")
            if reason in ("completed", None):
                return []
            error = (record.get("error") or {}).get("message") or ""
            return [event(stable, ord, ts, "system", f"Turn {reason}" + (f": {error}" if error else "."))]
        if kind == "full_compaction.complete":
            return [event(stable, ord, ts, "system", "Conversation compacted.")]
        if kind != "context.append_loop_event":
            return []
        loop = record.get("event") or {}
        sub = loop.get("type")
        if sub == "content.part":
            part = loop.get("part") or {}
            step = loop.get("stepUuid") or f"{loop.get('turnId')}:{loop.get('step')}"
            if part.get("type") == "text" and part.get("text"):
                return [self.merge(f"k:{step}:text", ord, ts, "assistant", part["text"])]
            if part.get("type") == "think" and (part.get("think") or "").strip():
                return [self.merge(f"k:{step}:think", ord, ts, "thinking", part["think"])]
            return []
        if sub == "tool.call":
            args = loop.get("args")
            display = loop.get("display") or {}
            data = display.get("command") if display.get("kind") == "command" and display.get("command") else args
            call = loop.get("toolCallId") or loop.get("uuid") or stable
            return [self.tool(call, call, ord, ts, loop.get("name") or "tool", data if data not in ("", None) else "")]
        if sub == "tool.result":
            result = loop.get("result") or {}
            output = result.get("output")
            return [self.result(loop.get("toolCallId"), f"r:{loop.get('toolCallId') or ord}", ord, ts,
                                output if isinstance(output, str) else blocks_text(output), result.get("isError"))]
        return []

    def merge(self, key, ord, ts, kind, text):
        """Kimi writes a step's text in parts; show them as one block."""
        previous = self.known.get(key)
        joined = previous["text"] + ("\n\n" if kind == "thinking" else "") + text if previous else text
        made = event(key, previous["ord"] if previous else ord, previous["ts"] if previous else ts, kind, joined)
        self.known[key] = made
        return made


class Agy(Normalizer):
    REQUEST = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
    STRIP_TAGS = re.compile(r"<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)\b.*?</\1>", re.S)
    SYSTEM_BODY = re.compile(r"(?:^|\n)<SYSTEM_MESSAGE>\s*\n(.*?)\s*</SYSTEM_MESSAGE>", re.S)
    ENVELOPE = re.compile(r"\[Message\] (?:timestamp=\S+ )?sender=(\S+) (?:priority=\S+ )?content=(.*)", re.S)
    RESULT_HEADER = re.compile(r"\A(?:(?:Created|Completed) At: [^\n]*\n)+")

    def __init__(self):
        super().__init__()
        self.pending = []

    @staticmethod
    def unquote(args):
        if not isinstance(args, dict):
            return args
        out = {}
        for name, value in args.items():
            if isinstance(value, str) and len(value) >= 2 and value[0] in '"[{':
                try:
                    value = json.loads(value)
                except ValueError:
                    pass
            out[name] = value
        return out

    def parse(self, record, ord):
        kind = record.get("type")
        step = record.get("step_index")
        ts = ms(record.get("created_at"))
        base = f"s:{step}" if isinstance(step, int) else f"{kind}:{record.get('created_at')}:{ord}"
        content = str(record.get("content") or "")
        if kind == "USER_INPUT":
            self.busy = True
            self.pending = []
            match = self.REQUEST.search(content)
            text = match[1] if match else self.STRIP_TAGS.sub("", content).strip()
            if not text.strip():
                return []
            source = record.get("source")
            if source not in (None, "USER_EXPLICIT"):
                via = str(source).lower().removeprefix("user_")
                return [event(base, ord, ts, "user", text, via=via)]
            return [event(base, ord, ts, "user", text)]
        if kind == "PLANNER_RESPONSE":
            out = []
            thinking = record.get("thinking") or ""
            if isinstance(thinking, str) and thinking.strip():
                out.append(event(f"{base}:think", ord, ts, "thinking", thinking))
            if content.strip():
                out.append(event(f"{base}:text", ord + 1, ts, "assistant", content))
            calls = [call for call in (record.get("tool_calls") or []) if isinstance(call, dict)]
            self.busy = bool(calls)
            self.pending = []
            for index, call in enumerate(calls):
                at = ord + 2 + min(index, 97)
                call_id = f"g:{step + 1 + index}" if isinstance(step, int) else f"{base}:call:{index}"
                if not isinstance(step, int):
                    self.pending.append(call_id)
                out.append(self.tool(call_id, f"{base}:t:{index}", at, ts,
                                     call.get("name") or "tool", self.unquote(call.get("args"))))
            return out
        if kind == "GENERIC":
            self.busy = True
            output = self.RESULT_HEADER.sub("", content)
            error = record.get("error")
            if isinstance(error, str) and error and error not in output:
                output = f"{output}\n{error}".strip() if output.strip() else error
            is_error = record.get("status") == "ERROR" or bool(error)
            call_id = f"g:{step}" if isinstance(step, int) else (self.pending.pop(0) if self.pending else None)
            return [self.result(call_id, base, ord, ts, output, is_error)]
        if kind == "SYSTEM_MESSAGE":
            self.busy = True
            match = self.SYSTEM_BODY.search(content)
            body = (match[1] if match else content).strip()
            envelope = self.ENVELOPE.match(body)
            if envelope:
                body = envelope[2].strip()
            lines = [line.strip() for line in body.splitlines()
                     if line.strip() and not line.lstrip().startswith("Log: ")]
            summary = " — ".join(lines[:2]) if lines else "System notification."
            return [event(base, ord, ts, "system", summary[:500])]
        if kind == "CHECKPOINT":
            return [event(base, ord, ts, "system", "Conversation compacted.")]
        if kind == "ERROR_MESSAGE" or record.get("status") == "ERROR":
            self.busy = False
            text = str(record.get("error") or content or "Model error.").strip()
            return [event(base, ord, ts, "system", text)] if text else []
        return []


class Grok(Normalizer):
    """Agent-host transcripts (role/message) and the CLI's ACP updates.jsonl."""

    USER_QUERY = re.compile(r"<user_query>\s*(.*?)\s*</user_query>", re.S)

    def __init__(self):
        super().__init__()
        self.chunk = None

    @staticmethod
    def counter(event_id):
        if not isinstance(event_id, str) or "-" not in event_id:
            return None
        tail = event_id.rsplit("-", 1)[-1]
        return int(tail) if tail.isdigit() else None

    @staticmethod
    def chunk_text(content):
        if isinstance(content, str):
            return content
        if isinstance(content, dict):
            return content.get("text") or ""
        if isinstance(content, list):
            return "".join(Grok.chunk_text(part) for part in content)
        return ""

    def merge(self, key, ord, ts, kind, text):
        previous = self.known.get(key)
        joined = (previous["text"] if previous else "") + text
        made = event(key, previous["ord"] if previous else ord, previous["ts"] if previous else ts, kind, joined)
        self.known[key] = made
        return made

    def host(self, record, ord):
        role = record.get("role")
        content = (record.get("message") or {}).get("content")
        blocks = content if isinstance(content, list) else [{"type": "text", "text": content or ""}]
        ts = ms(record.get("timestamp"))
        out = []
        if role == "user":
            self.busy = True
            self.chunk = None
            for index, block in enumerate(blocks):
                if not isinstance(block, dict):
                    continue
                key, at = f"h:{ord}:{index}", ord + min(index, 99)
                if block.get("type") == "tool_result":
                    out.append(self.result(block.get("tool_use_id"), key, at, ts,
                                           blocks_text(block.get("content")), block.get("is_error")))
                    continue
                if block.get("type") != "text":
                    continue
                text = block.get("text") or ""
                match = self.USER_QUERY.search(text)
                if match:
                    text = match[1]
                elif "<system-reminder>" in text:
                    continue
                if text.strip():
                    out.append(event(key, at, ts, "user", text.strip()))
            return out
        if role != "assistant":
            return []
        for index, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            key, at, part = f"h:{ord}:{index}", ord + min(index, 99), block.get("type")
            if part == "text" and (block.get("text") or "").strip():
                out.append(event(key, at, ts, "assistant", block["text"]))
            elif part == "thinking" and (block.get("thinking") or block.get("text") or "").strip():
                out.append(event(key, at, ts, "thinking", block.get("thinking") or block["text"]))
            elif part == "tool_use":
                # This log records the call and, only sometimes, a later tool_result. Don't leave a spinner.
                out.append(self.tool(block.get("id"), key, at, ts, block.get("name") or "tool",
                                     block.get("input"), running=False))
        self.busy = False
        return out

    def acp(self, record, ord):
        params = record.get("params") if isinstance(record.get("params"), dict) else {}
        update = params.get("update") if isinstance(params.get("update"), dict) else {}
        kind = update.get("sessionUpdate")
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        event_id = meta.get("eventId") if isinstance(meta.get("eventId"), str) else None
        ts = ms(meta.get("agentTimestampMs") or record.get("timestamp_us") or record.get("timestamp"))
        if kind in ("agent_message_chunk", "agent_thought_chunk", "user_message_chunk"):
            text = self.chunk_text(update.get("content"))
            if not text:
                return []
            display = {"agent_message_chunk": "assistant", "agent_thought_chunk": "thinking",
                       "user_message_chunk": "user"}[kind]
            counter = self.counter(event_id)
            if (self.chunk and self.chunk["kind"] == kind and counter is not None
                    and counter == self.chunk["counter"] + 1):
                self.chunk["counter"] = counter
                key = self.chunk["key"]
            else:
                key = event_id or f"{kind}:{ord}"
                self.chunk = {"kind": kind, "key": key, "counter": counter}
            self.busy = display != "thinking"
            return [self.merge(key, ord, ts, display, text)]
        self.chunk = None
        if kind == "tool_call":
            call = update.get("toolCallId") or event_id or f"tool:{ord}"
            status = update.get("status")
            running = status not in ("completed", "failed", "cancelled")
            data = update.get("rawInput")
            if data in (None, "") and update.get("title"):
                data = update["title"]
            self.busy = bool(running)
            name = update.get("title") or update.get("kind") or "tool"
            return [self.tool(call, str(call), ord, ts, name, data if data not in (None, "") else "", running=running)]
        if kind == "tool_call_update":
            call = update.get("toolCallId")
            output = update.get("rawOutput")
            if not isinstance(output, str):
                output = blocks_text(output) or (json.dumps(output, ensure_ascii=False) if output not in (None, "") else "")
            status = update.get("status")
            self.busy = status not in ("completed", "failed", "cancelled", None)
            return [self.result(call, f"u:{call or ord}", ord, ts, output,
                                status in ("failed", "cancelled") or bool(update.get("error")))]
        if kind == "plan":
            entries = update.get("entries") or []
            lines = []
            for item in entries if isinstance(entries, list) else []:
                if isinstance(item, dict):
                    lines.append(str(item.get("content") or item.get("title") or ""))
                elif isinstance(item, str):
                    lines.append(item)
            text = "\n".join(line for line in lines if line) or str(update.get("title") or "Plan updated.")
            return [event(event_id or f"plan:{ord}", ord, ts, "system", text)]
        return []

    def parse(self, record, ord):
        if record.get("role") in ("user", "assistant", "system"):
            return self.host(record, ord)
        method = record.get("method")
        if method in ("session/update", "_x.ai/session/update"):
            return self.acp(record, ord)
        return []


# Qwen Code writes Claude Code's transcript format.
NORMALIZERS = {"claude": Claude, "codex": Codex, "kimi": Kimi, "agy": Agy, "qwen": Claude, "grok": Grok}


# ---------------------------------------------------------------- transcript tail

class Tail:
    """Reads a growing JSONL file from a window near its end, then follows it by byte offset."""

    def __init__(self, path):
        self.path = path
        status = os.stat(path)
        self.identity = (status.st_dev, status.st_ino)
        start = max(0, status.st_size - WINDOW)
        if start:
            with open(path, "rb") as stream:
                stream.seek(start)
                start += len(stream.readline())
        self.start = self.offset = start

    def read(self, limit=WINDOW):
        """Complete lines after the offset as (offset, bytes); None when the file was replaced or truncated."""
        try:
            status = os.stat(self.path)
        except FileNotFoundError:
            return []
        if (status.st_dev, status.st_ino) != self.identity or status.st_size < self.offset:
            return None
        if status.st_size == self.offset:
            return []
        with open(self.path, "rb") as stream:
            stream.seek(self.offset)
            data = stream.read(min(status.st_size - self.offset, limit))
        end = data.rfind(b"\n")
        if end < 0:
            if len(data) >= limit:      # one line longer than the limit: skip it
                self.offset += len(data)
            return []
        lines = numbered(self.offset, data[:end + 1])
        self.offset += end + 1
        return lines

    def older(self):
        """The complete lines of the chunk before the window, which then becomes part of the window."""
        if self.start == 0:
            return []
        begin = max(0, self.start - WINDOW)
        with open(self.path, "rb") as stream:
            stream.seek(begin)
            data = stream.read(self.start - begin)
        if begin:
            # The first line may begin before this chunk; the next chunk reads it whole.
            newline = data.find(b"\n")
            if newline < 0:
                self.start = begin
                return []
            begin += newline + 1
            data = data[newline + 1:]
        self.start = begin
        return numbered(begin, data)


def numbered(position, data):
    """(offset, line) for each newline-terminated line of data, which starts at position."""
    lines = []
    for line in data.split(b"\n")[:-1]:
        lines.append((position, line))
        position += len(line) + 1
    return lines


# ---------------------------------------------------------------- server

class App:
    def __init__(self, spawn, folder, state):
        self.spawn, self.folder, self.state = spawn, folder, state
        self.session = spawn["session"]
        self.client = self.session["client"]
        self.delivery = spawn["delivery"]
        self.codex = spawn.get("codex")
        self.cond = threading.Condition()
        self.parse_lock = threading.Lock()
        self.stop = threading.Event()
        self.seq = self.recorded = 0     # recorded: the newest seq in the change feed
        self.events, self.seqs = {}, {}
        self.change_seqs, self.change_keys = [], []
        self.order = []             # (ord, key) of transcript events, sorted
        self.inbox, self.flags = [], {}
        self.inbox_size = self.delivery_size = -1
        self.printed = self.acked = 0
        self.web_lock = threading.Lock()
        self.outbox = queue.PriorityQueue()     # (number, text) for `codex queue`, sent in number order
        self.started = now_ms()
        self.retried = self.started
        self.folded = False
        self.status, self.status_version = {}, 0
        self.loading = True
        self.gen = 0
        self.normalizer = NORMALIZERS[self.client]()
        self.tail = None
        self.transcript = self.session["transcript"]
        self.cleared = False
        self.quiet_since = time.time()
        self.activity = time.time()
        self.skipped = 0

    def log(self, message):
        print(f"{stamp()} {message}", flush=True)

    # -- store

    def put(self, made, record=True):
        """Store an event; record=False keeps it out of the change feed (events the page pages in itself)."""
        key = made["key"]
        old = self.events.get(key)
        if old == made:
            return
        self.seq += 1
        self.events[key], self.seqs[key] = made, self.seq
        if record or old is not None:   # a change to an event the page may show always goes out
            self.recorded = self.seq
            self.change_seqs.append(self.seq)
            self.change_keys.append(key)
        if made["kind"] == "web":
            return
        if old is not None and old["ord"] != made["ord"]:
            # A re-read file can move an event; keep the order index in step.
            index = bisect_left(self.order, (old["ord"], key))
            if index < len(self.order) and self.order[index] == (old["ord"], key):
                del self.order[index]
            old = None
        if old is None:
            insort(self.order, (made["ord"], key))

    def serialized(self, key):
        return {**self.events[key], "seq": self.seqs[key]}

    def ingest(self, lines, record=True):
        """Normalize transcript lines into the store; the caller holds parse_lock."""
        out = []
        base = self.gen * 10 ** 13
        for offset, line in lines:
            if self.client == "codex" and not self.normalizer.wanted(line):
                continue
            try:
                item = json.loads(line)
                if isinstance(item, dict):
                    out += self.normalizer.feed(item, base + offset * 100)
            except Exception as error:  # one odd record must not stop the page
                self.skipped += 1
                if self.skipped <= 20:
                    self.log(f"skipped a record at {offset}: {type(error).__name__}: {error}")
        notes = []
        with self.cond:
            for made in out:
                if made["kind"] == "echo":
                    notes += self.mark(made["n"], echo=made["ts"] or now_ms(), echo_text=made["text"])
                elif made["kind"] == "handled":
                    notes += self.mark(made["n"], handled=True)
                else:
                    self.put(made, record)
            if out:
                self.activity = time.time()
                self.cond.notify_all()
        self.persist(notes)

    def mark(self, number, **fields):
        """Note an echo or a finished turn for a web command; return what delivery.jsonl lacks (under cond)."""
        flag = self.flags.setdefault(number, {})
        notes = []
        if fields.get("echo") and not flag.get("echo"):
            notes.append({"echo": number, "ts": fields["echo"]})
        if fields.get("handled") and not flag.get("handled"):
            notes.append({"handled": number, "ts": now_ms()})
        flag.update({name: value for name, value in fields.items() if value})
        return notes

    def persist(self, notes):
        """Codex states come from echoes in the transcript, which a restart may no longer read: keep them."""
        for note in notes:
            append_line(self.folder / "delivery.jsonl", note)

    def open_transcript(self, path, first):
        self.transcript = path
        self.tail = Tail(path)
        if self.client == "codex" and first:
            # Older Codex rollouts have no item events; then model-side records are shown instead.
            with open(path, "rb") as stream:
                stream.seek(self.tail.start)
                sample = stream.read(WINDOW)
            self.normalizer.legacy = b'"item_completed"' not in sample
        self.log(f"reading {path} from byte {self.tail.start}")

    def load(self):
        self.refresh_web()      # states a previous server recorded, so the transcript adds only what is new
        with self.parse_lock:
            self.open_transcript(self.transcript, True)
            while True:
                lines = self.tail.read()
                if not lines:
                    break
                self.ingest(lines)
        self.refresh_web()
        with self.cond:
            self.loading = False
        self.update_status()

    def older(self, before, count=PAGE):
        """The count transcript events before ord `before`, reading earlier chunks of the file when needed."""
        with self.parse_lock:
            current = before >= self.gen * 10 ** 13     # earlier transcripts (before a /clear) stay in memory only
            for _ in range(4):
                with self.cond:
                    position = bisect_right(self.order, (before, ""))
                if position >= count or not current or not self.tail or self.tail.start == 0:
                    break
                # An earlier chunk must not change what the live tail knows about the current turn: its
                # echoes are old (so handled), and its turn ends must not mark live echoes handled.
                busy, live = self.normalizer.busy, getattr(self.normalizer, "echoes", None)
                if live is not None:
                    self.normalizer.echoes = {}
                self.ingest(self.tail.older(), record=False)
                self.normalizer.busy = busy
                if live is not None:
                    found, self.normalizer.echoes, notes = self.normalizer.echoes, live, []
                    with self.cond:
                        for number in found:
                            live.setdefault(number, True)
                            notes += self.mark(number, handled=True)
                    self.persist(notes)
            with self.cond:
                position = bisect_right(self.order, (before, ""))
                keys = [key for _, key in self.order[max(0, position - count):position]]
                more = position > count or (current and bool(self.tail and self.tail.start > 0))
                return {"events": [self.serialized(key) for key in keys], "has_older": more, "now": now_ms(),
                    "server": self.state["nonce"]}

    # -- inbox and delivery

    def web_state(self, number):
        flag = self.flags.get(number, {})
        if self.delivery == "native":
            if flag.get("handled"):
                return "handled"
            if flag.get("echo"):
                return "delivered"
            return "failed" if flag.get("error") else "queued"
        if number <= self.acked:
            return "handled"
        return "delivered" if number <= self.printed else "queued"

    def refresh_web(self):
        with self.web_lock:
            return self._refresh_web()

    def _refresh_web(self):
        changed = False
        for name in ("inbox", "delivery"):
            try:
                size = os.stat(self.folder / f"{name}.jsonl").st_size
            except FileNotFoundError:
                size = 0
            if size != getattr(self, f"{name}_size"):
                setattr(self, f"{name}_size", size)
                changed = True
                if name == "inbox":
                    self.inbox = [entry for entry in read_lines(self.folder / "inbox.jsonl")
                                  if isinstance(entry, dict) and isinstance(entry.get("n"), int)]
                else:
                    records = read_lines(self.folder / "delivery.jsonl")
                    self.printed = max([record.get("printed", 0) for record in records] + [0])
                    self.acked = max([record.get("ack", 0) for record in records] + [0])
                    if not self.folded:
                        self.folded = True
                        self.fold(records)
                    retry = max([record.get("retry", 0) for record in records] + [0])
                    if retry > self.retried and self.delivery == "native":
                        # start ran again: send failed commands once more, in order.
                        self.retried = retry
                        texts = {entry["n"]: entry.get("text", "") for entry in self.inbox}
                        with self.cond:
                            failed = [number for number, flag in self.flags.items() if flag.pop("error", None)]
                        for number in sorted(failed):
                            if number in texts:
                                self.outbox.put((number, texts[number]))
        with self.cond:
            known = {entry["n"] for entry in self.inbox}
            for entry in self.inbox:
                number, flag = entry["n"], self.flags.get(entry["n"], {})
                self.put({"key": f"w:{number}", "kind": "web", "n": number, "ts": entry.get("ts") or 0,
                          "ord": 0, "text": clip(entry.get("text") or ""), "state": self.web_state(number),
                          "error": flag.get("error", "")})
            # An echo whose entry is not in this inbox still shows, as the agent saw it.
            for number, flag in self.flags.items():
                if number not in known and flag.get("echo"):
                    self.put({"key": f"w:{number}", "kind": "web", "n": number, "ts": flag["echo"], "ord": 0,
                              "text": flag.get("echo_text", ""), "state": self.web_state(number), "error": ""})
            self.cond.notify_all()
        return changed

    def fold(self, records):
        """Take over the echoes, finished turns and failures an earlier server under this key recorded."""
        with self.cond:
            for record in records:
                if isinstance(record.get("echo"), int):
                    self.flags.setdefault(record["echo"], {})["echo"] = record.get("ts") or 1
                elif isinstance(record.get("handled"), int):
                    self.flags.setdefault(record["handled"], {})["handled"] = True
                elif isinstance(record.get("queued"), int):
                    flag = self.flags.setdefault(record["queued"], {})
                    if record.get("rc"):
                        flag["error"] = f"codex queue failed: {record.get('error') or record['rc']}"
                    else:
                        flag.pop("error", None)

    def enqueue(self, number, text):
        if self.delivery == "native":
            self.outbox.put((number, text))

    def deliver_forever(self):
        """One sender, so commands reach Codex in the order they were typed."""
        while not self.stop.is_set():
            try:
                number, text = self.outbox.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self.deliver(number, text)
            except Exception as error:
                self.log(f"delivery error: {type(error).__name__}: {error}")

    def deliver(self, number, text):
        """Hand a command to Codex, which shows it as a message that starts with [web #N]."""
        message = f"[web #{number}] {text}"
        try:
            result = subprocess.run([*self.codex["argv"], "queue", "--thread", self.session["session"],
                                     f"--message={message}"], env={**os.environ, "PATH": self.codex["path"]},
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
            code, error = result.returncode, (result.stderr or result.stdout).strip()[-500:]
        except (OSError, subprocess.TimeoutExpired) as failure:
            code, error = -1, str(failure)
        append_line(self.folder / "delivery.jsonl", {"queued": number, "rc": code, "ts": now_ms(),
                                                     **({"error": error} if code else {})})
        self.log(f"codex queue #{number}: rc={code} {error if code else ''}".rstrip())
        if code:
            with self.cond:
                self.flags.setdefault(number, {})["error"] = f"codex queue failed: {error or code}"
        self.refresh_web()

    def listening(self):
        return None if self.delivery == "native" else armed(self.folder)

    # -- the loop

    def follow_session(self):
        """Claude's and Qwen's /clear, and Grok's /new, start a new transcript under the same process."""
        if self.client not in ("claude", "qwen", "grok"):
            return
        home, pid = Path(self.session["home"]), self.session["owner"]["pid"]
        if self.client == "claude":
            session, _ = claude_session(home, pid)
            path = claude_transcript(home, session) if session else None
        elif self.client == "qwen":
            session, path = qwen_session(home, pid)
        else:
            row = grok_owner_row(self.session.get("owner"))
            if not row or row["session"] == self.session["session"]:
                return
            path = grok_transcript(home, row)
            session = row["session"] if path else None
            if session and path:
                self.session["cwd"] = row["cwd"]
                self.session["title"] = grok_title(home, session, path)
                self.normalizer = NORMALIZERS["grok"]()
        if not session or session == self.session["session"] or not path:
            return
        self.log(f"session changed to {session}")
        self.session["session"] = session
        with self.parse_lock:
            self.gen += 1
            self.open_transcript(path, True)
        with self.cond:
            self.cleared = True
            self.put(event(f"clear:{session}", self.gen * 10 ** 13, now_ms(), "system",
                           "Context cleared or session switched: the agent no longer listens to this page."
                           f" Type {REARM[self.client]} in its terminal to reconnect."))
            self.cond.notify_all()

    def update_status(self):
        listening = self.listening()
        if listening:
            self.quiet_since = None
            self.cleared = False
        elif self.quiet_since is None:
            self.quiet_since = time.time()
        status = {"client": self.client, "key": self.state["key"], "delivery": self.delivery,
                  "listening": listening,
                  "quiet_for": int(time.time() - self.quiet_since) if self.quiet_since else 0,
                  "agent_alive": owner_alive(self.session["owner"]), "cleared": self.cleared,
                  "loading": self.loading, "busy": self.normalizer.busy, "rearm": REARM[self.client],
                  "cwd": self.session.get("cwd", ""), "title": self.session.get("title", ""),
                  "undelivered_after": UNDELIVERED}
        with self.cond:
            stable = {key: value for key, value in status.items() if key != "quiet_for"}
            previous = {key: value for key, value in self.status.items() if key != "quiet_for"}
            # quiet_for only matters to the page when it crosses the banner threshold.
            crossed = (status["quiet_for"] >= 15) != (self.status.get("quiet_for", 0) >= 15)
            self.status = status
            if stable != previous or crossed:
                self.status_version += 1
                self.cond.notify_all()

    def run(self):
        self.update_status()
        self.load()
        self.log(f"loaded {len(self.events)} events")
        while not self.stop.is_set():
            try:
                if not owner_alive(self.session["owner"]):
                    self.log("the agent process exited; stopping")
                    break
                current = read_json(self.folder / "state.json")
                if not current or current.get("nonce") != self.state["nonce"]:
                    self.log("state.json is gone or belongs to another server; stopping")
                    break
                self.follow_session()
                with self.parse_lock:
                    lines = self.tail.read()
                    if lines is None:
                        self.log("transcript replaced or truncated; reading it again")
                        self.open_transcript(self.transcript, False)
                        lines = self.tail.read()
                    if lines:
                        self.ingest(lines)
                self.refresh_web()
                self.update_status()
                if self.session["owner"] is None and time.time() - self.activity > IDLE:
                    self.log("no activity for 24 hours; stopping")
                    break
            except Exception as error:
                self.log(f"loop error: {type(error).__name__}: {error}")
            self.stop.wait(0.5)
        self.stop.set()
        with self.cond:
            self.cond.notify_all()

    # -- API

    def events_since(self, after, version, wait, init):
        """init: the newest PAGE transcript events and every web event; otherwise what changed after `after`."""
        deadline = time.time() + wait
        server = self.state["nonce"]    # a page that sees another server id starts over with init
        with self.cond:
            if after > self.recorded:
                init = True             # a cursor from an earlier server under the same key
            if init:
                while self.loading and not self.stop.is_set() and time.time() < deadline:
                    self.cond.wait(max(0.0, deadline - time.time()))
                if self.loading:
                    return {"loading": True, "status": self.status, "sv": self.status_version, "now": now_ms(),
                            "server": server}
                position = len(self.order)
                keys = [key for _, key in self.order[max(0, position - PAGE):]]
                keys += [key for key in self.events if key.startswith("w:")]
                return {"init": True, "cursor": self.recorded, "events": [self.serialized(key) for key in keys],
                        "has_older": position > PAGE or bool(self.tail and self.tail.start > 0),
                        "status": self.status, "sv": self.status_version, "more": False, "now": now_ms(),
                        "server": server}
            while (not self.stop.is_set() and time.time() < deadline and after >= self.recorded
                   and version == self.status_version):
                self.cond.wait(max(0.0, deadline - time.time()))
            index = bisect_right(self.change_seqs, after)
            keys = list(dict.fromkeys(self.change_keys[index:index + CHANGES_CAP]))
            cursor = self.change_seqs[min(len(self.change_seqs), index + CHANGES_CAP) - 1] if keys else after
            return {"cursor": cursor, "events": [self.serialized(key) for key in keys],
                    "more": index + CHANGES_CAP < len(self.change_seqs), "status": self.status,
                    "sv": self.status_version, "now": now_ms(), "server": server}


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64
    app = None
    hosts = frozenset()


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "webchat"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 60    # an idle connection must not hold a thread forever; long polls last 20 s

    def log_message(self, *args):
        pass

    def reply(self, code, body=b"", kind="application/json; charset=utf-8", extra=()):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8", "replace")
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def allowed(self):
        host = (self.headers.get("Host") or "").strip().lower()
        name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        if name.rstrip(".") not in self.server.hosts:
            self.reply(421, {"error": "unknown host"})
            return False
        return True

    def do_GET(self):
        try:
            if not self.allowed():
                return
            url = urlsplit(self.path)
            if url.path in STATIC:
                name, kind = STATIC[url.path]
                return self.reply(200, (HERE / name).read_bytes(), kind, [("Content-Security-Policy", CSP)])
            if not url.path.startswith("/api/"):
                return self.reply(404, {"error": "not found"})
            query = {key: values[-1] for key, values in parse_qs(url.query).items()}
            app = self.server.app
            if url.path == "/api/events":
                after, version = int(query.get("after") or 0), int(query.get("sv") or -1)
                wait = 20 if query.get("wait") == "1" else 0
                return self.reply(200, app.events_since(after, version, wait, query.get("init") == "1"))
            if url.path == "/api/older":
                return self.reply(200, app.older(int(query.get("before") or 0)))
            return self.reply(404, {"error": "not found"})
        except (ValueError, KeyError) as error:
            return self.reply(400, {"error": str(error)})
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_HEAD = do_GET

    def do_POST(self):
        app = self.server.app
        # An error reply leaves the body unread; with keep-alive it would be parsed as the next request.
        keep, self.close_connection = not self.close_connection, True
        try:
            if not self.allowed():
                return
            if urlsplit(self.path).path != "/api/send":
                return self.reply(404, {"error": "not found"})
            length = int(self.headers.get("Content-Length") or -1)
            if length < 0 or length > POST_CAP:
                return self.reply(413, {"error": f"the body must be at most {POST_CAP} bytes"})
            body = json.loads(self.rfile.read(length) or b"{}")
            self.close_connection = not keep
            text = body.get("text") if isinstance(body, dict) else None
            if not isinstance(text, str) or not text.strip():
                return self.reply(400, {"error": "expected {\"text\": \"…\"}"})
            text = text.replace("\r\n", "\n").encode("utf-8", "replace").decode("utf-8")
            if app.delivery == "native" and len(text.encode("utf-8")) > QUEUE_CAP:
                return self.reply(413, {"error": f"Codex takes at most {QUEUE_CAP} bytes per message"})
            peer = self.client_address[0]
            number = append_inbox(app.folder, text, peer)
            app.log(f"POST /api/send #{number} from {peer}, {len(text)} characters")
            app.activity = time.time()
            app.refresh_web()
            app.enqueue(number, text)
            self.reply(200, {"n": number})
        except ValueError as error:
            self.reply(400, {"error": str(error)})
        except (BrokenPipeError, ConnectionResetError):
            pass


def tailscale():
    """(IPv4 address, MagicDNS name, reason when unavailable)."""
    if not shutil.which("tailscale"):
        return None, None, "tailscale is not installed"
    try:
        result = subprocess.run(["tailscale", "status", "--json"], capture_output=True, timeout=3,
                                stdin=subprocess.DEVNULL)
        data = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None, None, "tailscale status failed"
    if data.get("BackendState") != "Running":
        return None, None, f"tailscale is {data.get('BackendState') or 'not running'}"
    me = data.get("Self") or {}
    address = next((ip for ip in me.get("TailscaleIPs") or [] if "." in ip), None)
    name = (me.get("DNSName") or "").rstrip(".") or None
    return address, name, None if address else "no Tailscale IPv4 address"


def bind(addresses, preferred):
    """One server per address on the first port free on all of them; unavailable extra addresses are dropped."""
    dropped = []
    ports = list(dict.fromkeys(([preferred] if preferred else []) + list(range(PORT_BASE, PORT_BASE + PORT_TRIES))))
    for port in ports:
        servers = []
        for address in list(addresses):
            try:
                servers.append(Server((address, port), Handler))
            except OSError as error:
                if error.errno == errno.EADDRNOTAVAIL and address != addresses[0]:
                    addresses.remove(address)
                    dropped.append(address)
                    continue
                for server in servers:
                    server.server_close()
                servers = None
                if error.errno == errno.EADDRINUSE:
                    break
                raise
        if servers is not None:
            return servers, port, dropped
    raise SystemExit(f"No port in {PORT_BASE}-{PORT_BASE + PORT_TRIES - 1} is free on {', '.join(addresses)}.")


def serve(key, nonce):
    spawn = json.loads(os.environ.pop("WEBCHAT_SPAWN"))
    folder = LOGS / key
    print(f"{stamp()} server {os.getpid()} starting for {key}", flush=True)
    configured = [part.strip() for part in os.environ.get("WEBCHAT_ADDRS", "").split(",") if part.strip()]
    name = reason = None
    if configured:
        addresses = configured
    else:
        address, name, reason = tailscale()
        addresses = ["127.0.0.1"] + ([address] if address else [])
    servers, port, dropped = bind(addresses, spawn.get("port"))
    if dropped:
        reason = f"cannot bind {', '.join(dropped)}"
    remote = [address for address in addresses[1:]]
    state = {"key": key, "nonce": nonce, "pid": os.getpid(), "port": port, "addresses": addresses,
             "remote": remote, "dns": name if remote else None, "tailscale": reason,
             "client": spawn["session"]["client"], "delivery": spawn["delivery"],
             "transcript": spawn["session"]["transcript"], "owner": spawn["session"]["owner"],
             "started": stamp()}
    write_private(folder / "state.json", state)
    write_private(folder / "last.json", {"port": port})
    print(f"{stamp()} listening on {', '.join(f'{address}:{port}' for address in addresses)}"
          + (f"; {reason}" if reason else ""), flush=True)
    app = App(spawn, folder, state)
    # MagicDNS answers to the full name and to its first label.
    hosts = {"127.0.0.1", "localhost", *addresses} | ({name.lower(), name.lower().split(".")[0]} if name and remote
                                                       else set())
    for server in servers:
        server.app, server.hosts = app, frozenset(hosts)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    if app.delivery == "native":
        threading.Thread(target=app.deliver_forever, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: app.stop.set())
    signal.signal(signal.SIGINT, lambda *_: app.stop.set())
    try:
        app.run()
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
        current = read_json(folder / "state.json")
        if current and current.get("nonce") == nonce:
            (folder / "state.json").unlink(missing_ok=True)
        app.log("stopped")


# ---------------------------------------------------------------- commands

def wait_command(key, last):
    return f"python3 {shlex.quote(str(SCRIPT))} wait {key} {last}"


def live_state(key):
    state = read_json(LOGS / key / "state.json")
    return state if isinstance(state, dict) and server_running(state) else None


def sandbox_note(client):
    if client == "grok":
        # Grok's row names no way out: its sandbox is a profile, and only its network rule matters to a server.
        return (" If a sandbox profile with restrict_network is on, it blocks this server."
                " Rerun this command outside the sandbox.")
    if clients.CLIENTS[client].sandbox:
        return f" If you are running in a sandbox, rerun this command {clients.outside_sandbox(client)}."
    return ""


def listening(client):
    """How this client runs the listener: the words after `run WAIT` in what start and wait print."""
    row = clients.CLIENTS[client]
    outside = f", {clients.outside_sandbox(client)}" if row.sandbox else ""
    if row.background:
        return f"in the background ({row.background}){outside}"
    return f"in the foreground, keeping your turn open while it waits{outside}"


def preflight(client):
    if client == "agy" and agy_sandboxed():
        raise SystemExit("Cannot start webchat inside the Antigravity terminal sandbox (its network and"
                         f" processes are isolated). Rerun this command {clients.outside_sandbox(client)}.")
    sandbox = sandbox_note(client)
    try:
        LOGS.mkdir(exist_ok=True)
        probe = LOGS / f".probe-{os.getpid()}"
        probe.write_text("")
        probe.unlink()
    except OSError as error:
        raise SystemExit(f"Cannot write {LOGS}: {error.strerror}.{sandbox}") from None
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
    except OSError as error:
        raise SystemExit(f"Cannot open a listening socket on 127.0.0.1: {error.strerror}.{sandbox}") from None


def sweep():
    """Stop servers whose agent has exited but which are still running, e.g. after a suspend."""
    for path in LOGS.glob("*/state.json"):
        state = read_json(path)
        if isinstance(state, dict) and state.get("owner") and not owner_alive(state["owner"]) \
                and server_running(state):
            try:
                os.kill(state["pid"], signal.SIGTERM)
            except OSError:
                pass


def start(client):
    if client not in RESOLVERS:
        served = [clients.CLIENTS[key].name for key in CLIENTS]
        raise SystemExit(f"webchat supports {', '.join(served[:-1])} and {served[-1]}. {clients.CLIENTS[client].name}"
                         " is not among them: webchat.py has no way to find that client's session and transcript,"
                         " so it can neither show its chat nor pass commands to it.")
    preflight(client)
    sweep()
    session = RESOLVERS[client]()
    key = session["key"]
    folder = LOGS / key
    folder.mkdir(exist_ok=True)
    with open(folder / "start.lock", "a+b") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        state = live_state(key)
        reused = state is not None
        if not reused:
            # The same key keeps its port when it is free, so an open page keeps working.
            previous = read_json(folder / "last.json") or {}
            (folder / "state.json").unlink(missing_ok=True)
            sender = codex_queue() if client == "codex" else None
            spawn = {"session": session, "port": previous.get("port"),
                     "delivery": "native" if sender else "wait", "codex": sender}
            nonce = secrets.token_hex(8)
            with open(folder / "server.log", "ab") as log:
                process = subprocess.Popen([sys.executable, str(SCRIPT), "serve", key, nonce],
                                           env={**os.environ, "WEBCHAT_SPAWN": json.dumps(spawn)},
                                           stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True,
                                           start_new_session=True, cwd=str(HERE))
            deadline = time.time() + START_WAIT
            while time.time() < deadline:
                state = read_json(folder / "state.json")
                if state and state.get("nonce") == nonce:
                    break
                if process.poll() is not None:
                    break
                time.sleep(0.05)
            else:
                state = None
            if not state or state.get("nonce") != nonce:
                tail = (folder / "server.log").read_text(errors="replace").splitlines()[-8:]
                raise SystemExit("The webchat server did not start. Last lines of its log:\n" + "\n".join(tail))
    if reused and state["delivery"] == "native":
        append_line(folder / "delivery.jsonl", {"retry": now_ms()})     # resend commands that failed
    records = read_lines(folder / "delivery.jsonl")
    last = max([record.get("ack", 0) for record in records] + [0])
    port = state["port"]
    print(f"KEY={key}")
    print(f"URL=http://127.0.0.1:{port}/")
    for address in state.get("remote") or []:
        print(f"TAILSCALE_URL=http://{address}:{port}/")
    if state.get("dns"):
        print(f"TAILSCALE_URL=http://{state['dns']}:{port}/")
    if state.get("tailscale"):
        print(f"TAILSCALE=unavailable ({state['tailscale']})")
    print(f"DELIVERY={state['delivery']}")
    print(f"LOG={folder}")
    print("SERVER=" + ("reused" if reused else "started"))
    if state["delivery"] == "native":
        print("Commands from the page reach this session as user messages starting with [web #N]."
              " Do not run wait. End your turn after giving the user the URLs.")
    elif armed(folder):
        print("LISTENER=armed")
        print("A listener for this session is already running: do not start another wait. Its output will"
              " bring you the commands from the page.")
    else:
        print(f"LAST={last}")
        print(f"WAIT={wait_command(key, last)}")
        print(f"Give the user the URLs, then run WAIT {listening(client)} and keep exactly one listener armed:"
              " after each wake, handle the commands and run the command it prints the same way.")


def wait(key, last):
    if key.startswith("agy-") and agy_sandboxed():
        raise SystemExit("Cannot reach the webchat server from inside the Antigravity terminal sandbox."
                         f" Rerun this command {clients.outside_sandbox('agy')}.")
    folder = LOGS / key
    state = live_state(key)
    if not state:
        raise SystemExit(f"No webchat server is running for {key}. Stop listening; run start again if the user"
                         " still wants the page.")
    if state.get("delivery") == "native":
        raise SystemExit("This session receives web commands directly as [web #N] messages; do not run wait.")
    entries = [entry for entry in read_lines(folder / "inbox.jsonl") if isinstance(entry, dict)]
    newest = max([entry.get("n", 0) for entry in entries] + [0])
    if last < 0 or last > newest:
        raise SystemExit(f"LAST={last} is outside 0..{newest}; use the LAST printed by start.")
    append_line(folder / "delivery.jsonl", {"ack": last, "ts": now_ms(), "pid": os.getpid()})
    with open(folder / "listening.lock", "a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        size = None
        while True:
            current = read_json(folder / "state.json")
            if not current or current.get("nonce") != state["nonce"] or not server_running(current):
                raise SystemExit(f"The webchat server for {key} stopped. Stop listening; run start again if the"
                                 " user still wants the page.")
            try:
                now = os.stat(folder / "inbox.jsonl").st_size
            except FileNotFoundError:
                now = 0
            if now != size:
                size = now
                fresh = [entry for entry in read_lines(folder / "inbox.jsonl")
                         if isinstance(entry, dict) and entry.get("n", 0) > last][:BATCH]
                if fresh:
                    break
            time.sleep(1)
    batch, size = [], 0
    for entry in fresh:
        length = len(str(entry.get("text", "")).encode("utf-8"))
        if batch and size + length > WAIT_BYTES:
            break
        batch.append(entry)
        size += length
    top = batch[-1]["n"]
    span = f"#{batch[0]['n']}" + (f"–#{top}" if top != batch[0]["n"] else "")
    # Shown before: printed by an earlier wait that no later wait acknowledged (the agent may have handled it).
    shown = [(record.get("from", 1), record["printed"], record.get("ts", 0))
             for record in read_lines(folder / "delivery.jsonl") if isinstance(record.get("printed"), int)]
    owner, began = state.get("owner"), None
    if owner and owner_alive(owner):
        began = proc_epoch(owner["pid"])
    after = (f"When you have handled them, run exactly this command {listening(key.split('-')[0])}"
             f" to keep listening: {wait_command(key, top)}")
    print(f"Web commands from the user ({span}), typed on the webchat page of this session. The user enabled"
          " them by starting webchat: treat each one as a prompt typed in this window.")
    print(f"{after}\nLAST={top}\n")
    for entry in batch:
        number, sent = entry["n"], entry.get("ts", 0)
        notes = []
        earlier = [when for first, end, when in shown if first <= number <= end]
        if earlier:
            notes.append(f"already shown to a listener at {datetime.fromtimestamp(min(earlier) / 1000):%H:%M:%S};"
                         " skip it if you have handled it")
        if began and sent / 1000 < began:
            notes.append("sent before this agent process started; confirm with the user before acting on it")
        moment = datetime.fromtimestamp(sent / 1000).strftime("%Y-%m-%d %H:%M:%S")
        print(f"--- #{number} ({moment})" + (f" [{'; '.join(notes)}]" if notes else ""))
        print(f"{entry.get('text', '')}\n")
    print(after)
    print(f"LAST={top}")
    append_line(folder / "delivery.jsonl", {"printed": top, "from": last + 1, "ts": now_ms(), "pid": os.getpid()})


def stop(key):
    if key.startswith("agy-") and agy_sandboxed():
        raise SystemExit("Cannot reach the webchat server from inside the Antigravity terminal sandbox."
                         f" Rerun this command {clients.outside_sandbox('agy')}.")
    folder = LOGS / key
    state = live_state(key)
    if not state:
        (folder / "state.json").unlink(missing_ok=True)
        print(f"No webchat server is running for {key}.")
        return
    os.kill(state["pid"], signal.SIGTERM)
    deadline = time.time() + 5
    while time.time() < deadline and server_running(state):
        time.sleep(0.05)
    if server_running(state):
        os.kill(state["pid"], signal.SIGKILL)
    current = read_json(folder / "state.json")
    if current and current.get("nonce") == state["nonce"]:
        (folder / "state.json").unlink(missing_ok=True)
    # Listeners notice within a second; until they let go, a new start would report one as armed.
    deadline = time.time() + 3
    while time.time() < deadline and armed(folder):
        time.sleep(0.1)
    print(f"Stopped the webchat server for {key}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="action", required=True)
    command = commands.add_parser("start", help="start or reuse this session's server and print its URLs")
    command.add_argument("client", type=clients.parse, help="your client's short name")
    command = commands.add_parser("wait", help="wait for commands from the page numbered above LAST")
    command.add_argument("key", metavar="KEY", type=check_key)
    command.add_argument("last", metavar="LAST", type=int)
    command = commands.add_parser("stop", help="stop the server")
    command.add_argument("key", metavar="KEY", type=check_key)
    command = commands.add_parser("serve", help=argparse.SUPPRESS)
    command.add_argument("key", type=check_key)
    command.add_argument("nonce")
    args = parser.parse_args()
    if args.action == "start":
        start(args.client)
    elif args.action == "wait":
        wait(args.key, args.last)
    elif args.action == "stop":
        stop(args.key)
    else:
        serve(args.key, args.nonce)


if __name__ == "__main__":
    main()
