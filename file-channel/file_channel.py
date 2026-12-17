#!/usr/bin/env python3
"""file-channel: a leader and its workers, each in its own directory, pass files and short messages on one task.

  join CLIENT leader|worker [--task N] [--new] [--again]   enter a task; prints ME and the rules
  resume ME                                                print them again; writes nothing
  put ME TO PATH 'what it is' [--name N] [--base N]        publish a file, a directory (as one zip) or a zip
  get ME REF [DEST] [--force]                              copy a file, or unpack a bundle, into your directory
  send ME TO ['text']                                      a short message; the text may come on stdin
  read ME                                                  the unread entries addressed to ME
  wait ME [--timeout S]                                    end when something waits for ME; marks nothing read
  status [TASK]    log [TASK] [--last N]                   the board; the history
  close [TASK]    tasks    purge ARCHIVE                   archive a task; list tasks; delete an archived one
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import stat
import sys
import time
from uuid import uuid4
import zipfile

HERE = Path(__file__).resolve().parent
# One store for every session on this machine: no working directory takes part in choosing it.
ROOT = Path(os.environ.get("FILE_CHANNEL_ROOT") or HERE / "data")
LEADER, ALL = "leader", "all"
TOKEN = re.compile(r"[a-zA-Z0-9_-]{1,48}")
ARCHIVE = re.compile(r"[a-zA-Z0-9_-]{1,48}\.closed-[0-9TZ]+(-[0-9]+)?")
PERSON = re.compile(r"[a-z0-9]+-[1-9][0-9]*")
FILE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}")
STAMP = "%Y-%m-%dT%H:%M:%SZ"
SEND_LIMIT = 4000      # characters of one message; more goes into a file
READ_LIMIT = 8000      # characters one `read` prints, so that no client cuts its output
NOTE_LIMIT = 500       # characters of a file's description
JQ_FROM = 50_000       # bytes from which a JSON file is better queried than read
LOG_LAST = 40
DRAFT_AGE = 3600       # seconds after which a draft left by a crashed `put` is removed
COMMON = (
    "Work only in the directory this session started in. The channel's store is read-only: `get` copies a file out"
    " of it and `put` copies one in; never open or change a file inside it.",
    "A result is a file: `put` it with a one-sentence description. Every `*.json` must parse, or nothing is"
    " published. Query a large JSON with `jq` instead of reading it whole.",
    "The entry number is the file's version. To replace a name that exists, pass `--base N`, the version you started"
    " from. If the script refuses, someone published a newer one: `get` it, merge and `put` again.",
    "Post decisions, questions, blockers and results; no acknowledgments.",
    "What the user types in this window comes before anything from the channel.",
)
ROLE_RULES = {
    "worker": (
        "Do what is addressed to you. Hand the result to `leader`, or straight to the worker the assignment names.",
        "The leader's project is not yours to see or change: ask `leader` for input you miss.",
    ),
    "leader": (
        "Workers cannot see your project: `put` the input they need together with the assignment.",
        "Split the work so that one file name has one author at a time. In every assignment, name the file to"
        " deliver and who gets it.",
        "Workers hand files to each other without waking you: run `status` before you decide.",
        "Only you bring results into the project: `get` them, check them, then write.",
        "Run `close` and `purge` only when the user asks.",
    ),
}


def load_clients():
    """clients.py sits in the directory above the real script, wherever the link that ran it is."""
    path = HERE.parent / "clients.py"
    spec = importlib.util.spec_from_file_location("clients", path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except FileNotFoundError:
        raise SystemExit(f"Missing {path}: file_channel.py needs the clients.py of its repository.") from None
    return module


clients = load_clients()


def now():
    return datetime.now(timezone.utc).strftime(STAMP)


def human(size):
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


@contextmanager
def locked():
    """One lock for the whole store. Everything done under it is short; `put` packs and checks its file before."""
    ROOT.mkdir(parents=True, exist_ok=True)
    fd = os.open(ROOT / ".lock", os.O_RDONLY | os.O_CREAT, 0o666)       # no task can be named with a dot
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def load_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_json(path, data):
    draft = path.with_name(path.name + ".tmp")
    draft.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(draft, path)


# ---------------------------------------------------------------- the log

def valid(entry):
    return (isinstance(entry, dict) and type(entry.get("id")) is int
            and all(isinstance(entry.get(key), str) for key in ("ts", "from", "to", "kind")))


def load(folder):
    """The entries of the task in ROOT/folder. A line cut short by a writer that crashed costs only itself."""
    entries = []
    try:
        with open(ROOT / folder / "log.jsonl", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if valid(entry):
                    entries.append(entry)
    except FileNotFoundError:
        raise SystemExit(f"Task {folder} is closed or was never opened. Stop listening and tell the user.") from None
    return entries


def append(task, entries, sender, to, kind, **fields):
    entry = {"id": entries[-1]["id"] + 1 if entries else 1, "ts": now(), "from": sender, "to": to, "kind": kind,
             **fields}
    with open(ROOT / task / "log.jsonl", "a+b") as stream:
        # Do not glue this entry onto a line that a crashed writer left without its newline.
        if stream.seek(0, os.SEEK_END):
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                stream.write(b"\n")
        stream.write(json.dumps(entry, ensure_ascii=False).encode("utf-8") + b"\n")
    entries.append(entry)
    return entry


def people(entries):
    """Each participant's join entry, and the ID of the one who leads: the last to join as leader."""
    folk, leader = {}, None
    for entry in entries:
        if entry["kind"] == "join":
            folk[entry["from"]] = entry
            if entry.get("role") == LEADER:
                leader = entry["from"]
    return folk, leader


def member(me, task):
    entries = load(task)
    folk, leader = people(entries)
    if me not in folk:
        raise SystemExit(f"{me} is not in the current task {task}: it may have been closed and opened again."
                         " Stop using this ME and tell the user; `join` enters the current task.")
    return entries, folk, leader


def unread(entries, cursors, name, leading):
    """What waits for name. Entries to `leader` have a place of their own, which the next leader inherits."""
    own, shared = cursors.get(name, 0), cursors.get(LEADER, 0)
    return [entry for entry in entries if entry["from"] != name
            and ((entry["to"] in (name, ALL) and entry["id"] > own)
                 or (leading and entry["to"] == LEADER and entry["id"] > shared))]


def cursors_of(task):
    return {name: value for name, value in load_json(ROOT / task / "cursors.json").items() if type(value) is int}


def active():
    try:
        return sorted(path.name for path in ROOT.iterdir()
                      if TOKEN.fullmatch(path.name) and (path / "log.jsonl").is_file())
    except FileNotFoundError:
        return []


def pick(value, archives=False):
    """The task a command without ME means: the named one, or the only active one."""
    names = active()
    if value:
        value = value.split("@")[-1]
        if value in names or (archives and ARCHIVE.fullmatch(value) and (ROOT / value / "log.jsonl").is_file()):
            return value
        raise SystemExit(f"No {'' if archives else 'active '}task named {value}."
                         f" Active: {', '.join(names) or 'none'}.")
    if len(names) != 1:
        raise SystemExit(f"Name the task: {', '.join(names)} are active." if names else "No active task.")
    return names[0]


def archive(task):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target, attempt = ROOT / f"{task}.closed-{stamp}", 1
    while os.path.lexists(target):
        attempt += 1
        target = ROOT / f"{task}.closed-{stamp}-{attempt}"
    (ROOT / task).rename(target)
    return target


def listens(folder, name):
    """Whether a `wait` holds name's guard. Called under the store lock, as the guard is taken, so the probe
    cannot make a starting `wait` believe another one is running."""
    try:
        fd = os.open(ROOT / folder / f"{name}.wait", os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


# ---------------------------------------------------------------- what the agent is told

def briefing(me, task, key, leader):
    row, full, role = clients.CLIENTS[key], f"{me}@{task}", LEADER if me == leader else "worker"
    rules = [*COMMON, *ROLE_RULES[role]]
    if row.background:
        rules.append(f"Keep `wait {full}` running in the background ({row.background}), also while you work. When"
                     " it ends, run `read`; start the next `wait` only after that `read` has returned, never two at"
                     " once. To stop listening, stop that background task.")
    else:
        rules.append(f"Nothing resumes this client once its turn has ended: with nothing to do, run `wait {full}`"
                     " in the foreground in a long tool wait and keep the turn open, then `read`. While you work,"
                     " run `read` about once a minute, between operations.")
    if row.sandbox:
        rules.append("If a sandbox denies writing to the store, run `file_channel.py` calls"
                     f" {clients.outside_sandbox(key)}.")
    return "\n".join([
        f"ME={full}", f"ROLE={role}", f"LEADER={leader}",
        f"RUN=python3 {shlex.quote(os.path.abspath(sys.argv[0]))}", "",
        "Commands, each after RUN:",
        f"  read {full}    entries addressed to you that `read` has not shown yet",
        f"  wait {full}    ends when something waits for you; it shows nothing, so run `read` then",
        f"  put {full} TO PATH 'what it is'    hand over a file, a directory (it travels as one zip) or a zip",
        f"  get {full} REF [DEST]    copy a file, or unpack a bundle, into your directory; REF is the entry number"
        " or the file name",
        f"  send {full} TO 'text'    a short message; over {SEND_LIMIT} characters it has to be a file",
        "  status    who takes part, who listens, which files exist and whether they were read",
        "TO is `leader`, `all` or a participant's ID such as `codex-1`.", "",
        f"RULES for {row.name} as {role}:", *(f"- {rule}" for rule in rules)])


def facts(entry):
    parts = [f"bundle of {entry['members']} files"] if entry.get("members") else []
    parts += [human(entry.get("size", 0)), *([entry["shape"]] if entry.get("shape") else [])]
    if entry.get("base"):
        parts.append(f"replaces #{entry['base']}")
    return ", ".join(parts)


def render(entry, full):
    head = f"#{entry['id']} {entry['from']} -> {entry['to']} {entry['ts']}"
    if entry["kind"] == "join":
        after = f", taking over from {entry['previous']}" if entry.get("previous") else ""
        row = clients.CLIENTS.get(entry.get("client"))
        return (f"{head}\nJoined as {entry.get('role')}{after} ({row.name if row else entry.get('client')},"
                f" working in {entry.get('dir')}).")
    if entry["kind"] == "file":
        large = entry.get("shape") and entry.get("size", 0) >= JQ_FROM
        return (f"{head}\nFILE {entry.get('name')} ({facts(entry)}): {entry.get('text', '')}\n"
                f"Fetch it: get {full} {entry['id']}"
                + ("\nIt is large: query it with `jq` instead of reading it whole." if large else ""))
    return f"{head}\n{entry.get('text', '')}"


def line(entry):
    if entry["kind"] == "join":
        text = f"joined as {entry.get('role')} in {entry.get('dir')}"
    elif entry["kind"] == "file":
        text = f"FILE {entry.get('name')} ({facts(entry)}): {entry.get('text', '')}"
    else:
        text = " ".join(entry.get("text", "").split())
    return f"#{entry['id']} {entry['ts']} {entry['from']} -> {entry['to']}  {text[:160]}"


# ---------------------------------------------------------------- files

def strict_json(data, label):
    def refuse(constant):
        raise ValueError(f"{constant} is not JSON")
    try:
        return json.loads(data, parse_constant=refuse)
    except (ValueError, RecursionError) as error:
        raise SystemExit(f"{label} is not valid JSON ({error}). Nothing was published.") from None


def shape(value):
    if isinstance(value, dict):
        return f"object, {len(value)} key{'' if len(value) == 1 else 's'}"
    if isinstance(value, list):
        return f"array, {len(value)} item{'' if len(value) == 1 else 's'}"
    return {str: "string", bool: "boolean", type(None): "null"}.get(type(value), "number")


def safe_member(name):
    parts = PurePosixPath(name).parts
    return bool(parts) and not name.startswith("/") and "\\" not in name and ".." not in parts \
        and ":" not in parts[0]


def pack(source, draft):
    """Zip the regular files under source, with paths relative to it; return how many links were left out."""
    skipped = 0
    with zipfile.ZipFile(draft, "w", zipfile.ZIP_DEFLATED) as bundle:
        for top, dirs, files in os.walk(source):
            dirs.sort()
            skipped += sum(os.path.islink(os.path.join(top, name)) for name in dirs)     # walk does not enter them
            for name in sorted(files):
                path = Path(top) / name
                if path.is_symlink() or not path.is_file():
                    skipped += 1
                else:
                    bundle.write(path, path.relative_to(source).as_posix())
    return skipped


def check_bundle(path):
    """Refuse a zip that is damaged, would unpack outside its target or holds a JSON that does not parse."""
    count = 0
    try:
        with zipfile.ZipFile(path) as bundle:
            damaged = bundle.testzip()
            if damaged:
                raise SystemExit(f"The zip is damaged at {damaged}. Nothing was published.")
            for item in bundle.infolist():
                if not safe_member(item.filename) or stat.S_ISLNK(item.external_attr >> 16):
                    raise SystemExit(f"The zip holds {item.filename!r}: absolute paths, `..` and links are not"
                                     " accepted. Nothing was published.")
                if item.is_dir():
                    continue
                count += 1
                if item.filename.lower().endswith(".json"):
                    strict_json(bundle.read(item), item.filename)
    except zipfile.BadZipFile as error:
        raise SystemExit(f"Not a readable zip ({error}). Nothing was published.") from None
    if not count:
        raise SystemExit("There is no file to publish in it. Nothing was published.")
    return count


def stage(task, source, name):
    """Copy or pack source into a draft inside the store and check it there; return (draft, name, facts)."""
    info = {}
    if source.is_dir():
        name = name or f"{source.resolve().name}.zip"
    elif source.is_file():
        name = name or source.name
    else:
        raise SystemExit(f"{source} is neither a file nor a directory. Nothing was published.")
    bundle = name.lower().endswith(".zip")
    if not FILE_NAME.fullmatch(name):
        raise SystemExit(f"Invalid name {name!r}: use letters, digits, '.', '-' and '_', at most 100, and pass it"
                         " with --name.")
    if source.is_dir() and not bundle:
        raise SystemExit("A directory travels as one zip: its --name must end in .zip.")
    draft = ROOT / task / "files" / f".part-{os.getpid()}-{uuid4().hex[:8]}"
    try:
        if source.is_dir():
            info["skipped"] = pack(source, draft)
        else:
            shutil.copyfile(source, draft)
        if bundle:
            info["members"] = check_bundle(draft)
        elif name.lower().endswith(".json"):
            info["shape"] = shape(strict_json(draft.read_bytes(), name))
        digest = hashlib.sha256()
        with open(draft, "rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
        info.update(size=draft.stat().st_size, sha256=digest.hexdigest())
    except BaseException:
        draft.unlink(missing_ok=True)
        raise
    return draft, name, info


def newest(entries, name):
    found = [entry for entry in entries if entry["kind"] == "file" and entry.get("name") == name]
    return found[-1] if found else None


def version_gate(entries, name, base):
    """Refuse a `put` that would silently replace a version its author has not seen."""
    last = newest(entries, name)
    if last is None:
        if base is not None:
            raise SystemExit(f"There is no {name} yet, so --base {base} names nothing. Nothing was published.")
        return
    held = f"{last['from']} published #{last['id']} at {last['ts']}"
    if base is None:
        raise SystemExit(f"{name} exists: {held}. To replace it, pass --base {last['id']} if #{last['id']} is the"
                         " version you changed; otherwise `get` it first and merge your change. To keep both, pass"
                         " another --name. Nothing was published.")
    if base != last["id"]:
        raise SystemExit(f"--base {base} is not the newest {name}: {held}. `get` that version, merge your change"
                         f" and pass --base {last['id']}. Nothing was published.")


def recipient(to, me, folk, leader):
    if to == me or (to == LEADER and me == leader):
        raise SystemExit("That addresses you: it would reach no one. Nothing was written.")
    if to not in (LEADER, ALL) and to not in folk:
        raise SystemExit(f"{to} has not joined this task. Use `leader`, `all` or one of:"
                         f" {', '.join(name for name in folk if name != me) or 'nobody else yet'}."
                         " Nothing was written.")


def same(target, data):
    return target.is_file() and not target.is_symlink() and target.read_bytes() == data


def write(target, data):
    target.parent.mkdir(parents=True, exist_ok=True)
    draft = target.with_name(target.name + ".part")
    draft.write_bytes(data)
    os.replace(draft, target)


def unpack(source, dest, force):
    """Write the bundle's files under dest and nowhere else; an existing file that differs needs --force."""
    dest.mkdir(parents=True, exist_ok=True)
    base = dest.resolve()
    with zipfile.ZipFile(source) as bundle:
        plan = []
        for item in bundle.infolist():
            if item.is_dir():
                continue
            target = dest / item.filename
            inside = target.parent.resolve()
            if not safe_member(item.filename) or base not in (inside, *inside.parents):
                raise SystemExit(f"{item.filename!r} would land outside {dest}. Nothing was unpacked.")
            plan.append((item, target))
        clash = [str(target) for item, target in plan
                 if os.path.lexists(target) and not same(target, bundle.read(item))]
        if clash and not force:
            raise SystemExit(f"{len(clash)} files exist and differ: {', '.join(clash[:10])}"
                             f"{' …' if len(clash) > 10 else ''}. Pass --force to overwrite them, or another DEST."
                             " Nothing was unpacked.")
        for item, target in plan:
            write(target, bundle.read(item))
    return [target for _, target in plan]


# ---------------------------------------------------------------- commands

def cmd_join(args):
    here, archived = os.getcwd(), None
    with locked():
        names = active()
        if args.role == LEADER:
            task = args.task or "main"
            if args.new and task in names:
                archived = archive(task).name
            (ROOT / task / "files").mkdir(parents=True, exist_ok=True)
            (ROOT / task / "log.jsonl").touch()
        elif args.new:
            raise SystemExit("--new opens a fresh task, which only a leader does.")
        elif not names:
            raise SystemExit("No active task: the leader joins first. Tell the user; nothing was written.")
        elif args.task and args.task not in names:
            raise SystemExit(f"No active task named {args.task}. Active: {', '.join(names)}. Nothing was written.")
        elif not args.task and len(names) > 1:
            raise SystemExit(f"Several tasks are active: {', '.join(names)}. Ask the user which one and pass"
                             " --task NAME. Nothing was written.")
        else:
            task = args.task or names[0]
        entries = load(task)
        folk, leader = people(entries)
        twins = [name for name, entry in folk.items() if entry.get("client") == args.client
                 and entry.get("dir") == here]
        if twins and not args.again:
            raise SystemExit(
                f"{twins[-1]} joined {task} from this directory already. If that was this session, continue with"
                f" `resume {twins[-1]}@{task}`. Pass --again only for a second {clients.CLIENTS[args.client].name}"
                " session in this directory. Nothing was written.")
        for draft in (ROOT / task / "files").glob(".part-*"):
            if time.time() - draft.stat().st_mtime > DRAFT_AGE:
                draft.unlink(missing_ok=True)
        # A number is never given twice under one task name, also after `close` or `--new`: the ME of a session
        # left over from the earlier task must not fit a participant of this one.
        numbers = load_json(ROOT / "numbers.json")
        mine = numbers.get(task) if isinstance(numbers.get(task), dict) else {}
        taken = [int(name.rsplit("-", 1)[1]) for name in folk if name.rsplit("-", 1)[0] == args.client]
        last = mine.get(args.client)
        mine[args.client] = max([last if type(last) is int else 0, *taken]) + 1
        numbers[task] = mine
        save_json(ROOT / "numbers.json", numbers)
        me = f"{args.client}-{mine[args.client]}"
        took = {"previous": leader} if args.role == LEADER and leader else {}
        append(task, entries, me, ALL if args.role == LEADER else LEADER, "join", role=args.role,
               client=args.client, dir=here, **took)
        leader = me if args.role == LEADER else leader
    print(briefing(me, task, args.client, leader))
    if archived:
        print(f"\nArchived the previous {task} as {archived}.")
    if took:
        print(f"\nYou took over from {took['previous']}: run `status`, then `read`.")
    elif args.role == LEADER:
        print(f"\nTask {task} is open. Tell the user: each worker joins it from its own directory.")
    else:
        print("\nRun `read` now: it shows what was posted for everyone before you joined.")


def cmd_resume(args):
    me, task = args.me
    with locked():
        entries, folk, leader = member(me, task)
        waiting = unread(entries, cursors_of(task), me, me == leader)
    print(briefing(me, task, folk[me].get("client"), leader))
    print(f"\n{len(waiting)} unread." + (" Run `read` now." if waiting else ""))


def cmd_put(args):
    me, task = args.me
    note = " ".join(args.note.split())
    if not note or len(note) > NOTE_LIMIT:
        raise SystemExit(f"Describe the file in one sentence, at most {NOTE_LIMIT} characters. Nothing was published.")
    with locked():
        entries, folk, leader = member(me, task)
        recipient(args.to, me, folk, leader)
    draft, name, info = stage(task, Path(args.path), args.name)     # the slow part, outside the lock
    skipped = info.pop("skipped", 0)
    try:
        with locked():
            entries, folk, leader = member(me, task)
            recipient(args.to, me, folk, leader)
            version_gate(entries, name, args.base)
            number = entries[-1]["id"] + 1
            stored = ROOT / task / "files" / f"{number}-{name}"
            draft.chmod(0o444)
            draft.rename(stored)
            try:
                append(task, entries, me, args.to, "file", name=name, text=note,
                       **({"base": args.base} if args.base else {}), **info)
            except BaseException:
                stored.unlink(missing_ok=True)
                raise
    finally:
        draft.unlink(missing_ok=True)
    print(f"Published #{number} {name} ({facts(entries[-1])}) from {me} to {args.to}.")
    if skipped:
        print(f"{skipped} links or special files in the directory were left out.")


def cmd_get(args):
    me, task = args.me
    with locked():
        entries, _, _ = member(me, task)
    if args.ref.isdigit():
        found = [entry for entry in entries if entry["id"] == int(args.ref)]
        if not found or found[0]["kind"] != "file":
            raise SystemExit(f"#{args.ref} is not a file in {task}. `status` lists the files.")
        entry = found[0]
    else:
        entry = newest(entries, args.ref)
        if entry is None:
            names = sorted({e["name"] for e in entries if e["kind"] == "file"})
            raise SystemExit(f"No file named {args.ref} in {task}. Files: {', '.join(names) or 'none'}.")
    source, name = ROOT / task / "files" / f"{entry['id']}-{entry['name']}", entry["name"]
    if entry.get("members"):
        dest = Path(args.dest) if args.dest else Path.cwd() / name[:-len(".zip")]
        written = unpack(source, dest, args.force)
        print(f"Unpacked #{entry['id']} {name} into {dest}: {len(written)} files.")
        for target in written[:20]:
            print(f"  {target}")
        if len(written) > 20:
            print(f"  … and {len(written) - 20} more")
        return
    target = Path(args.dest) if args.dest else Path.cwd() / name
    if args.dest and (target.is_dir() or args.dest.endswith(os.sep)):
        target = target / name
    data = source.read_bytes()
    if os.path.lexists(target) and not same(target, data) and not args.force:
        raise SystemExit(f"{target} exists and differs from #{entry['id']} {name}. Pass --force to overwrite it,"
                         " or another DEST. Nothing was written.")
    write(target, data)
    print(f"Copied #{entry['id']} {name} ({facts(entry)}) to {target}.")
    if entry.get("shape") and entry.get("size", 0) >= JQ_FROM:
        print("It is large: query it with `jq` instead of reading it whole.")


def cmd_send(args):
    me, task = args.me
    text = (args.text if args.text is not None else sys.stdin.read()).strip()
    if not text:
        raise SystemExit("Empty message. Nothing was written.")
    if len(text) > SEND_LIMIT:
        raise SystemExit(f"{len(text)} characters is over the limit of {SEND_LIMIT}: write it to a file and `put`"
                         " that file instead. Nothing was written.")
    with locked():
        entries, folk, leader = member(me, task)
        recipient(args.to, me, folk, leader)
        entry = append(task, entries, me, args.to, "text", text=text)
    print(f"Sent #{entry['id']} from {me} to {args.to}.")


def cmd_read(args):
    me, task = args.me
    with locked():
        entries, _, leader = member(me, task)
        cursors = cursors_of(task)
        waiting = unread(entries, cursors, me, me == leader)
        blocks, used = [], 0
        for entry in waiting:
            block = render(entry, f"{me}@{task}")
            if blocks and used + len(block) > READ_LIMIT:
                break
            blocks.append(block)
            used += len(block)
        left = len(waiting) - len(blocks)
        if entries:
            # Only what was printed counts as read. A place never moves back: a leader that took over starts
            # behind the place it inherited, and a capped read must not return that place to the backlog.
            seen = waiting[len(blocks) - 1]["id"] if left else entries[-1]["id"]
            fresh = {name: max(cursors.get(name, 0), seen) for name in ((me, LEADER) if me == leader else (me,))}
            if any(cursors.get(name) != value for name, value in fresh.items()):
                save_json(ROOT / task / "cursors.json", {**cursors, **fresh})
    print("\n\n".join(blocks) or f"Nothing unread for {me}@{task}.")
    if left:
        print(f"\n{left} more unread: run `read` again.")


def cmd_wait(args):
    """Block until something waits for ME, then say so. Only `read` shows entries and moves the place, so a wait
    whose output nobody sees loses nothing."""
    me, task = args.me
    log = ROOT / task / "log.jsonl"
    deadline = time.monotonic() + args.timeout if args.timeout > 0 else None
    gone = SystemExit(f"Task {task} was closed. Stop listening and tell the user.")
    with locked():
        member(me, task)
        guard = open(ROOT / task / f"{me}.wait", "a+")
        try:
            fcntl.flock(guard.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            guard.seek(0)
            raise SystemExit(f"Process {guard.read().strip() or '?'} already waits as {me}@{task}. If that wait is"
                             " this session's own, let it run or stop it first; otherwise another session uses"
                             " this ME: tell the user.") from None
        guard.truncate(0)
        guard.write(f"{os.getpid()}\n")
        guard.flush()
        opened = os.stat(log)
    with guard:
        size = None
        while True:
            try:
                current = os.stat(log)
            except FileNotFoundError:
                raise gone from None
            if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
                raise gone       # closed and opened again under the same name
            if current.st_size != size:
                size = current.st_size
                with locked():
                    entries, _, leader = member(me, task)
                    waiting = unread(entries, cursors_of(task), me, me == leader)
                if waiting:
                    print(f"{len(waiting)} unread for {me}@{task}: run `read {me}@{task}` now.")
                    return
            if deadline is not None and time.monotonic() >= deadline:
                print(f"Nothing for {me}@{task} in {args.timeout} s.")
                return
            time.sleep(0.5)


def cmd_status(args):
    with locked():
        task = pick(args.task, archives=True)
        entries = load(task)
        folk, leader = people(entries)
        cursors = cursors_of(task)
        live = {name for name in folk if listens(task, name)}
    print(f"TASK {task}: leader {leader}, {len(entries)} entries, store {ROOT / task}")
    print("PARTICIPANTS")
    for name, entry in folk.items():
        waiting = len(unread(entries, cursors, name, name == leader))
        print(f"  {name}  {LEADER if name == leader else 'worker'}  {'listening' if name in live else 'not listening'}"
              f"  {waiting} unread  {entry.get('dir')}")
    files = [entry for entry in entries if entry["kind"] == "file"]
    current = {entry["name"]: entry for entry in files}
    print(f"FILES, the newest version of each name ({len(files)} versions in all)" if files else "FILES none")
    for entry in sorted(current.values(), key=lambda entry: entry["id"]):
        if entry["to"] == ALL:
            others = [name for name in folk if name != entry["from"]]
            state = f"read by {sum(cursors.get(name, 0) >= entry['id'] for name in others)}/{len(others)}"
        else:
            state = "read" if cursors.get(entry["to"], 0) >= entry["id"] else "unread"
        print(f"  #{entry['id']} {entry['name']}  {entry['from']} -> {entry['to']}  {facts(entry)}  {state}")


def cmd_log(args):
    with locked():
        task = pick(args.task, archives=True)
        entries = load(task)
    if len(entries) > args.last:
        print(f"{len(entries) - args.last} earlier entries are not listed; --last N lists more.")
    print("\n".join(line(entry) for entry in entries[-args.last:]) or f"No entries in {task}.")


def cmd_close(args):
    with locked():
        target = archive(pick(args.task))
    print(f"Closed. Archived as {target.name} in {ROOT}; `purge {target.name}` deletes it.")


def cmd_tasks(args):
    with locked():
        folders = sorted(path for path in ROOT.iterdir()
                         if (TOKEN.fullmatch(path.name) or ARCHIVE.fullmatch(path.name))
                         and (path / "log.jsonl").is_file())
        rows = []
        for folder in folders:
            entries = load(folder.name)
            size = sum(path.lstat().st_size for path in folder.rglob("*") if path.is_file())
            rows.append(f"{folder.name}  {'active' if TOKEN.fullmatch(folder.name) else 'closed'}"
                        f"  {len(people(entries)[0])} participants  {len(entries)} entries"
                        f"  {sum(entry['kind'] == 'file' for entry in entries)} files  {human(size)}"
                        f"  last {entries[-1]['ts'] if entries else '-'}")
    print("\n".join(rows) or f"No tasks in {ROOT}.")


def cmd_purge(args):
    with locked():
        if not ARCHIVE.fullmatch(args.archive) or not (ROOT / args.archive).is_dir():
            raise SystemExit(f"{args.archive} is not an archived task. `tasks` lists them; `close` archives an"
                             " active one first. Nothing was deleted.")
        shutil.rmtree(ROOT / args.archive)
    print(f"Deleted {args.archive}.")


# ---------------------------------------------------------------- command line

def token(kind):
    def parse(value):
        if not TOKEN.fullmatch(value):
            raise argparse.ArgumentTypeError(f"Invalid {kind} {value!r}: use 1-48 letters, digits, '-' or '_'.")
        return value
    return parse


def me_type(value):
    name, _, task = value.partition("@")
    if not PERSON.fullmatch(name) or not TOKEN.fullmatch(task):
        raise argparse.ArgumentTypeError("Expected the ME printed by join, e.g. kimi-1@main.")
    return name, task


def to_type(value):
    if value not in (LEADER, ALL) and not PERSON.fullmatch(value):
        raise argparse.ArgumentTypeError("Use `leader`, `all` or a participant's ID such as codex-1.")
    return value


def build_parsers():
    parsers = {}

    def command(name, function, description, me=True):
        parser = argparse.ArgumentParser(prog=f"file_channel.py {name}", description=description)
        parser.set_defaults(function=function)
        if me:
            parser.add_argument("me", metavar="ME", type=me_type, help="the ME that join printed")
        parsers[name] = parser
        return parser

    p = command("join", cmd_join, "Enter a task: a leader opens or takes over one, a worker joins one.", me=False)
    p.add_argument("client", type=clients.parse, help="your client's short name")
    p.add_argument("role", choices=(LEADER, "worker"))
    p.add_argument("--task", type=token("task"), help="the task's name (a leader's default: main)")
    p.add_argument("--new", action="store_true", help="leader only: archive the task of that name, open a fresh one")
    p.add_argument("--again", action="store_true", help="a second session of this client in this directory")
    command("resume", cmd_resume, "Print the rules again and how much is unread; writes nothing.")
    p = command("put", cmd_put, "Publish a file, a directory (as one zip) or a zip, and announce it to TO.")
    p.add_argument("to", metavar="TO", type=to_type)
    p.add_argument("path", metavar="PATH")
    p.add_argument("note", metavar="DESCRIPTION", help="one sentence: what the file is")
    p.add_argument("--name", help="the name to publish under (default: the file's own, or DIRECTORY.zip)")
    p.add_argument("--base", type=int, metavar="N", help="the version this one replaces: the newest of that name")
    p = command("get", cmd_get, "Copy a file, or unpack a bundle, into the caller's directory.")
    p.add_argument("ref", metavar="REF", help="an entry number, or a file name for its newest version")
    p.add_argument("dest", metavar="DEST", nargs="?",
                   help="where to (default: ./NAME for a file, ./BUNDLE-NAME/ for a bundle)")
    p.add_argument("--force", action="store_true", help="overwrite existing files that differ")
    p = command("send", cmd_send, "Post a short message.")
    p.add_argument("to", metavar="TO", type=to_type)
    p.add_argument("text", nargs="?", help="the message (if omitted, read from stdin)")
    command("read", cmd_read, "Show the unread entries addressed to ME and mark the shown ones read.")
    p = command("wait", cmd_wait, "Wait until something is unread for ME; `read` then shows it.")
    p.add_argument("--timeout", type=int, default=0, metavar="S", help="stop waiting after S seconds (default: never)")
    p = command("status", cmd_status, "Participants and files of a task.", me=False)
    p.add_argument("task", metavar="TASK", nargs="?", help="default: the only active task")
    p = command("log", cmd_log, "The history of a task; marks nothing read.", me=False)
    p.add_argument("task", metavar="TASK", nargs="?", help="default: the only active task")
    p.add_argument("--last", type=int, default=LOG_LAST, metavar="N", help=f"how many entries (default: {LOG_LAST})")
    p = command("close", cmd_close, "Archive a task; every `wait` on it ends.", me=False)
    p.add_argument("task", metavar="TASK", nargs="?", help="default: the only active task")
    command("tasks", cmd_tasks, "List active and archived tasks with their sizes.", me=False)
    p = command("purge", cmd_purge, "Delete an archived task and its files.", me=False)
    p.add_argument("archive", metavar="ARCHIVE", help="an archive name that `tasks` lists")
    return parsers


def main():
    parsers = build_parsers()
    if len(sys.argv) < 2 or sys.argv[1] not in parsers:
        top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
        top.add_argument("command", choices=tuple(parsers))
        top.parse_args(sys.argv[1:2])
        return
    args = parsers[sys.argv[1]].parse_intermixed_args(sys.argv[2:])
    try:
        args.function(args)
    except OSError as error:
        inside = True
        if isinstance(error.filename, (str, os.PathLike)):
            path = Path(os.path.abspath(error.filename))
            inside = ROOT.absolute() in (path, *path.parents)
        if error.errno == errno.ENOENT and inside:
            raise SystemExit("The task was closed meanwhile. Stop listening and tell the user.") from None
        if error.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise
        # Only a denied write to the store is the sandbox's doing; a source or target of the caller's is not.
        if not inside:
            raise SystemExit(f"Cannot use {path}: {error.strerror}.") from None
        key = getattr(args, "client", None) or getattr(args, "me", ("",))[0].rsplit("-", 1)[0]
        raise SystemExit(f"Cannot write the store {ROOT}: {error}. If a sandbox denies it, run file_channel.py"
                         f" calls {clients.outside_sandbox(key)}.") from None


if __name__ == "__main__":
    main()
