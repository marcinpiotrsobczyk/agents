#!/usr/bin/env python3
"""Link the channel skill into Claude Code and Codex configuration directories."""
import argparse
import os
from pathlib import Path
import pwd
import sys

SKILL = Path(__file__).resolve().parent / "skill"
NAME = "channel"
MARKERS = (".credentials.json", "history.jsonl")
DEPTH = 3
# Tests only: a stand-in for the home directory from the password database.
TEST_HOME = "CHANNEL_INSTALL_TEST_HOME"


def real_home():
    return Path(os.environ.get(TEST_HOME) or pwd.getpwuid(os.getuid()).pw_dir)


def env_root(name):
    value = os.environ.get(name)
    return Path(value) if value else None


def marked_claude_dirs(home):
    """Yield each .claude directory at most DEPTH levels below home that holds a login or history file."""
    level = [home]
    for _ in range(DEPTH):
        below = []
        for parent in level:
            try:
                with os.scandir(parent) as scan:
                    entries = sorted(scan, key=lambda entry: entry.name)
            except OSError:
                continue
            for entry in entries:
                try:
                    if entry.name == ".claude":
                        if any(os.path.isfile(os.path.join(entry.path, marker)) for marker in MARKERS):
                            yield Path(entry.path)
                    elif entry.is_dir(follow_symlinks=False):
                        below.append(entry.path)
                except OSError:
                    continue
        level = below


def roots(args):
    if args.claude or args.codex:
        return [("claude", root) for root in args.claude] + [("codex", root) for root in args.codex]
    home = real_home()
    found = [("claude", root) for root in [env_root("CLAUDE_CONFIG_DIR")] if root]
    found += [("claude", root) for root in marked_claude_dirs(home)]
    codex = env_root("CODEX_HOME")
    if codex or (home / ".codex").is_dir():
        found.append(("codex", codex or home / ".codex"))
    return found


def describe(path):
    if path.is_symlink():
        return f"a symlink to {os.readlink(path)}"
    return "a directory" if path.is_dir() else "a file"


def preflight(targets):
    """Check every target before anything is written; return the links to create, existing links and conflicts."""
    create, present, conflicts, seen = [], [], [], set()
    for client, root in targets:
        root = Path(os.path.abspath(root))
        skills = root / "skills"
        link = skills / NAME
        key = Path(os.path.realpath(skills)) / NAME
        if key in seen:
            continue
        seen.add(key)
        if not root.is_dir():
            conflicts.append((client, root, "not an existing directory"))
        elif os.path.lexists(skills) and not skills.is_dir():
            conflicts.append((client, skills, f"{describe(skills)}, not a directory"))
        elif link.is_symlink() and Path(os.path.realpath(link)) == SKILL:
            present.append((client, link))
        elif os.path.lexists(link):
            conflicts.append((client, link, f"{describe(link)}; move it away yourself to install here"))
        else:
            create.append((client, link))
    return create, present, conflicts


def main():
    parser = argparse.ArgumentParser(
        description=f"Link ROOT/skills/{NAME} to {SKILL}. Without --claude or --codex, find the roots automatically.")
    parser.add_argument("--dry-run", action="store_true", help="show the planned links and conflicts, write nothing")
    parser.add_argument("--claude", metavar="ROOT", action="append", default=[],
                        help="a Claude Code configuration directory; repeatable")
    parser.add_argument("--codex", metavar="ROOT", action="append", default=[],
                        help="a Codex home directory; repeatable")
    args = parser.parse_args()
    if not (SKILL / "SKILL.md").is_file():
        sys.exit(f"Missing {SKILL / 'SKILL.md'}; run install.py from the channel repository.")
    targets = roots(args)
    if not targets:
        sys.exit("Found no Claude Code or Codex configuration directory; name one with --claude ROOT or --codex ROOT.")
    create, present, conflicts = preflight(targets)
    for client, link in present:
        print(f"already linked ({client}): {link}")
    for client, path, reason in conflicts:
        print(f"conflict ({client}): {path} is {reason}")
    if args.dry_run:
        for client, link in create:
            print(f"would link ({client}): {link} -> {SKILL}")
    if conflicts:
        sys.exit("Nothing was written because of the conflicts above.")
    if args.dry_run:
        return
    for client, link in create:
        try:
            link.parent.mkdir(exist_ok=True)
            link.symlink_to(SKILL, target_is_directory=True)
        except OSError as error:
            sys.exit(f"Cannot link {link}: {error}. Links reported above as created stay in place.")
        print(f"linked ({client}): {link} -> {SKILL}")


if __name__ == "__main__":
    main()
