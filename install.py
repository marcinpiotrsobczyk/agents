#!/usr/bin/env python3
"""Link the channel, light-channel and webchat skills into Claude Code, Codex, Kimi Code, Vibe, Antigravity, Qwen Code
and Grok configuration directories, or remove those links with --uninstall."""
import argparse
import os
from pathlib import Path
import pwd
import shutil
import sys

REPO = Path(__file__).resolve().parent
# (name under ROOT/skills, directory in this repository)
SKILLS = (("channel", "skill"), ("light-channel", "light-channel"), ("webchat", "webchat"))
MARKERS = (".credentials.json", "history.jsonl")
EXTRA_ROOTS = "CHANNEL_INSTALL_EXTRA_ROOTS"
MATERIALIZE_ENV = "CHANNEL_INSTALL_MATERIALIZE"
# Tests only: a stand-in for the home directory from the password database.
TEST_HOME = "CHANNEL_INSTALL_TEST_HOME"


def real_home():
    return Path(os.environ.get(TEST_HOME) or pwd.getpwuid(os.getuid()).pw_dir)


def default_materialize_dir():
    override = os.environ.get(MATERIALIZE_ENV)
    if override:
        return Path(override)
    data = os.environ.get("XDG_DATA_HOME")
    base = Path(data) if data else real_home() / ".local" / "share"
    return base / "agents"


def materialize(repo, dest):
    """Copy the installed tree to dest; keep an existing channels/ directory. Return dest."""
    repo = repo.resolve()
    dest = dest.resolve()
    if dest == repo:
        return dest
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("channel.py", "PROTOCOL.md"):
        shutil.copy2(repo / name, dest / name)
    (dest / "channels").mkdir(exist_ok=True)
    skill_src, skill_dst = repo / "skill", dest / "skill"
    skill_dst.mkdir(exist_ok=True)
    shutil.copy2(skill_src / "SKILL.md", skill_dst / "SKILL.md")
    if (skill_src / "agents").is_dir():
        shutil.copytree(skill_src / "agents", skill_dst / "agents", dirs_exist_ok=True)
    for name in ("channel.py", "PROTOCOL.md"):
        link = skill_dst / name
        link.unlink(missing_ok=True)
        link.symlink_to(f"../{name}")
    webchat_dst = dest / "webchat"
    if webchat_dst.exists():
        shutil.rmtree(webchat_dst)

    def ignore_cache(directory, names):
        return [name for name in names if name == "__pycache__"]

    shutil.copytree(repo / "webchat", webchat_dst, ignore=ignore_cache, dirs_exist_ok=True)
    light_channel_dst = dest / "light-channel"
    (light_channel_dst / "data").mkdir(parents=True, exist_ok=True)

    def ignore_light_channel(directory, names):
        return [name for name in names if name in ("__pycache__", "data")]

    shutil.copytree(repo / "light-channel", light_channel_dst, ignore=ignore_light_channel, dirs_exist_ok=True)
    return dest


def skills_in(base):
    """(name under ROOT/skills, directory to link) for the tree at base."""
    return tuple((name, base / directory) for name, directory in SKILLS)


def skill_sources(repo, materialize_arg):
    """The skills to link, after optional --materialize."""
    if materialize_arg is None:
        return skills_in(repo)
    dest = default_materialize_dir() if materialize_arg == "" else Path(materialize_arg)
    materialize(repo, dest)
    return skills_in(dest)


def env_root(name):
    value = os.environ.get(name)
    return Path(value) if value else None


def roots(args):
    if args.claude or args.codex or args.kimi or args.vibe or args.agy or args.qwen or args.grok:
        return ([("claude", root) for root in args.claude] + [("codex", root) for root in args.codex]
                + [("kimi", root) for root in args.kimi] + [("vibe", root) for root in args.vibe]
                + [("agy", root) for root in args.agy] + [("qwen", root) for root in args.qwen]
                + [("grok", root) for root in args.grok])
    home = real_home()
    found = [("claude", root) for root in [env_root("CLAUDE_CONFIG_DIR")] if root]
    default_claude = home / ".claude"
    if any((default_claude / marker).is_file() for marker in MARKERS):
        found.append(("claude", default_claude))
    codex = env_root("CODEX_HOME")
    if codex or (home / ".codex").is_dir():
        found.append(("codex", codex or home / ".codex"))
    kimi = env_root("KIMI_CODE_HOME")
    if kimi or (home / ".kimi-code").is_dir():
        found.append(("kimi", kimi or home / ".kimi-code"))
    vibe = env_root("VIBE_HOME")
    if vibe or (home / ".vibe").is_dir():
        found.append(("vibe", vibe or home / ".vibe"))
    agy_gemini = env_root("ANTIGRAVITY_GEMINI_DIR")
    agy = agy_gemini / "config" if agy_gemini else home / ".gemini" / "config"
    if agy_gemini or agy.is_dir():
        found.append(("agy", agy))
    qwen = env_root("QWEN_CONFIG_DIR")
    if qwen or (home / ".qwen").is_dir():
        found.append(("qwen", qwen or home / ".qwen"))
    grok = env_root("GROK_HOME")
    if grok or (home / ".grok").is_dir():
        found.append(("grok", grok or home / ".grok"))
    found += [("extra", Path(value)) for value in os.environ.get(EXTRA_ROOTS, "").split(os.pathsep) if value]
    return found


def describe(path):
    if path.is_symlink():
        return f"a symlink to {os.readlink(path)}"
    return "a directory" if path.is_dir() else "a file"


def preflight(targets, sources):
    """Check every target before anything is written; return the links to create, existing links and conflicts."""
    create, present, conflicts, seen = [], [], [], set()
    for client, root in targets:
        root = Path(os.path.abspath(root))
        skills_dir = root / "skills"
        key = Path(os.path.realpath(skills_dir))
        if key in seen:
            continue
        seen.add(key)
        if not root.is_dir():
            conflicts.append((client, root, "not an existing directory"))
            continue
        if os.path.lexists(skills_dir) and not skills_dir.is_dir():
            conflicts.append((client, skills_dir, f"{describe(skills_dir)}, not a directory"))
            continue
        for name, source in sources:
            link = skills_dir / name
            if link.is_symlink() and Path(os.path.realpath(link)) == source:
                present.append((client, link))
            elif os.path.lexists(link):
                conflicts.append((client, link, f"{describe(link)}; move it away yourself to install here"))
            else:
                create.append((client, link, source))
    return create, present, conflicts


def installed(targets, trees):
    """Under each ROOT/skills: the links to a directory of one of trees, whatever their names, so that a link to
    a skill since renamed counts too; and the entries that hold a skill's name but are something else."""
    links, kept, seen = [], [], set()
    names = {name for name, _ in SKILLS}
    for client, root in targets:
        skills_dir = Path(os.path.abspath(root)) / "skills"
        key = Path(os.path.realpath(skills_dir))
        if key in seen or not skills_dir.is_dir():
            continue
        seen.add(key)
        for entry in sorted(skills_dir.iterdir()):
            # realpath also names the target of a link whose target is gone.
            if entry.is_symlink() and Path(os.path.realpath(entry)).parent in trees:
                links.append((client, entry))
            elif entry.name in names:
                kept.append((client, entry))
    return links, kept


def uninstall(args):
    """Remove the links that lead into this repository or the --materialize copy; copy nothing, delete no data."""
    store = Path(os.path.realpath(args.materialize or default_materialize_dir()))
    targets = roots(args)
    links, kept = installed(targets, {REPO, store})
    for client, path in kept:
        print(f"kept ({client}): {path} is {describe(path)}, not a link into this repository or its copy")
    for client, link in links:
        if args.dry_run:
            print(f"would unlink ({client}): {link} -> {os.readlink(link)}")
            continue
        try:
            link.unlink()
        except OSError as error:
            sys.exit(f"Cannot remove {link}: {error}. Links reported above as unlinked are gone.")
        print(f"unlinked ({client}): {link}")
    if not links:
        where = ", ".join(str(Path(os.path.abspath(root)) / "skills") for _, root in targets)
        print(f"Nothing to uninstall: no link to these skills in {where or 'any configuration directory'}.")
    if store != REPO and store.is_dir():
        print(f"left in place: {store}, the --materialize copy with its channels and mailbox; delete it yourself")


def main():
    parser = argparse.ArgumentParser(
        description="Install the channel, light-channel and webchat skills at ROOT/skills/channel,"
                    " ROOT/skills/light-channel and ROOT/skills/webchat, or remove them with --uninstall.\n"
                    "Pass --claude, --codex, --kimi, --vibe, --agy, --qwen or --grok to work only in the directories"
                    " you list.\n"
                    "With none of these options, the installer uses the default profiles and any extra\n"
                    "Claude Code, Codex, Kimi Code, Vibe, Antigravity, Qwen Code or Grok directories"
                    f" in {EXTRA_ROOTS} (separated by {os.pathsep!r}).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=("Examples\n"
                "  ./install.py --claude /profiles/claude --codex /profiles/codex --agy /profiles/gemini/config\n"
                f"  {EXTRA_ROOTS}=/profiles/claude{os.pathsep}/profiles/vibe ./install.py\n"
                "  git clone … /tmp/agents && python3 /tmp/agents/install.py --materialize\n"
                "  ./install.py --uninstall --dry-run"))
    parser.add_argument("--dry-run", action="store_true", help="show the planned links and conflicts, write nothing")
    parser.add_argument(
        "--uninstall", action="store_true",
        help="remove the skill links from the same directories: every link in ROOT/skills that leads into this"
             " repository or the --materialize copy (DIR, or its default place). Directories, files, links to"
             " other places and the copy itself stay",
    )
    parser.add_argument(
        "--materialize",
        nargs="?",
        const="",
        metavar="DIR",
        help="copy skill files to DIR (default: $XDG_DATA_HOME/agents or ~/.local/share/agents, "
             f"or ${MATERIALIZE_ENV} when set) and link clients there; survives removing the clone",
    )
    parser.add_argument("--claude", metavar="ROOT", action="append", default=[],
                        help="a Claude Code configuration directory; repeatable")
    parser.add_argument("--codex", metavar="ROOT", action="append", default=[],
                        help="a Codex home directory; repeatable")
    parser.add_argument("--kimi", metavar="ROOT", action="append", default=[],
                        help="a Kimi Code home directory; repeatable")
    parser.add_argument("--vibe", metavar="ROOT", action="append", default=[],
                        help="a Mistral Vibe home directory; repeatable")
    parser.add_argument("--agy", metavar="ROOT", action="append", default=[],
                        help="an Antigravity configuration directory; repeatable")
    parser.add_argument("--qwen", metavar="ROOT", action="append", default=[],
                        help="a Qwen Code configuration directory; repeatable")
    parser.add_argument("--grok", metavar="ROOT", action="append", default=[],
                        help="a Grok home directory; repeatable")
    args = parser.parse_args()
    if args.uninstall:
        uninstall(args)
        return
    for _, source in skills_in(REPO):
        if not (source / "SKILL.md").is_file():
            sys.exit(f"Missing {source / 'SKILL.md'}; run install.py from the channel repository.")
    if args.dry_run and args.materialize is not None:
        dest = default_materialize_dir() if args.materialize == "" else Path(args.materialize)
        skills = skills_in(dest)
        print(f"would materialize: {REPO} -> {dest}")
    else:
        skills = skill_sources(REPO, args.materialize)
        if args.materialize is not None:
            dest = skills[0][1].parent
            print(f"materialized: {REPO} -> {dest}")
    targets = roots(args)
    if not targets:
        sys.exit("Found no Claude Code, Codex, Kimi Code, Vibe, Antigravity, Qwen Code or Grok configuration directory;"
                 " name one with --claude ROOT, --codex ROOT, --kimi ROOT, --vibe ROOT, --agy ROOT, --qwen ROOT"
                 " or --grok ROOT.")
    create, present, conflicts = preflight(targets, skills)
    for client, link in present:
        print(f"already linked ({client}): {link}")
    for client, path, reason in conflicts:
        print(f"conflict ({client}): {path} is {reason}")
    if args.dry_run:
        for client, link, source in create:
            print(f"would link ({client}): {link} -> {source}")
    if conflicts:
        sys.exit("Nothing was written because of the conflicts above.")
    if args.dry_run:
        return
    for client, link, source in create:
        try:
            link.parent.mkdir(exist_ok=True)
            link.symlink_to(source, target_is_directory=True)
        except OSError as error:
            sys.exit(f"Cannot link {link}: {error}. Links reported above as created stay in place.")
        print(f"linked ({client}): {link} -> {source}")


if __name__ == "__main__":
    main()
