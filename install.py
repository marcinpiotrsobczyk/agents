#!/usr/bin/env python3
"""Link this repository's skills into the configuration directories of the clients in clients.py, or remove those
links with --uninstall."""
import argparse
import importlib.util
import os
from pathlib import Path
import pwd
import shutil
import sys

REPO = Path(__file__).resolve().parent
# (name under ROOT/skills, directory in this repository)
SKILLS = (("channel", "skill"), ("light-channel", "light-channel"), ("file-channel", "file-channel"),
          ("webchat", "webchat"))
# A skill's own data directory: --materialize creates it and never copies or replaces it.
DATA = {"light-channel": "data", "file-channel": "data"}
EXTRA_ROOTS = "CHANNEL_INSTALL_EXTRA_ROOTS"
MATERIALIZE_ENV = "CHANNEL_INSTALL_MATERIALIZE"
# Tests only: a stand-in for the home directory from the password database.
TEST_HOME = "CHANNEL_INSTALL_TEST_HOME"


def load_clients():
    path = REPO / "clients.py"
    spec = importlib.util.spec_from_file_location("clients", path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except FileNotFoundError:
        sys.exit(f"Missing {path}; run install.py from the channel repository.")
    return module


CLIENTS = load_clients().CLIENTS


def listed(words, last):
    """`a, b or c`."""
    words = list(words)
    return f"{', '.join(words[:-1])} {last} {words[-1]}" if len(words) > 1 else words[0]


def real_home():
    return Path(os.environ.get(TEST_HOME) or pwd.getpwuid(os.getuid()).pw_dir)


def default_materialize_dir():
    override = os.environ.get(MATERIALIZE_ENV)
    if override:
        return Path(override)
    data = os.environ.get("XDG_DATA_HOME")
    base = Path(data) if data else real_home() / ".local" / "share"
    return base / "agents"


def copy_skill(source, target, data=None):
    """Replace target with a copy of the skill at source. `data` names the skill's data directory, which is
    created when missing and otherwise left as it is."""
    if target.is_dir():
        for entry in target.iterdir():
            if entry.name == data:
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()

    def ignore(directory, names):
        top = Path(directory) == source
        return [name for name in names if name == "__pycache__" or (top and name == data)]

    shutil.copytree(source, target, ignore=ignore, dirs_exist_ok=True)
    if data:
        (target / data).mkdir(exist_ok=True)


def materialize(repo, dest):
    """Copy the installed tree to dest; keep an existing channels/ directory and each skill's data. Return dest."""
    repo = repo.resolve()
    dest = dest.resolve()
    if dest == repo:
        return dest
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("channel.py", "PROTOCOL.md", "clients.py"):
        shutil.copy2(repo / name, dest / name)
    (dest / "channels").mkdir(exist_ok=True)
    for name, directory in SKILLS:
        if directory != "skill":
            copy_skill(repo / directory, dest / directory, DATA.get(name))
    # skill/ holds links to the two files above, not copies.
    skill_src, skill_dst = repo / "skill", dest / "skill"
    skill_dst.mkdir(exist_ok=True)
    shutil.copy2(skill_src / "SKILL.md", skill_dst / "SKILL.md")
    if (skill_src / "agents").is_dir():
        shutil.copytree(skill_src / "agents", skill_dst / "agents", dirs_exist_ok=True)
    for name in ("channel.py", "PROTOCOL.md"):
        link = skill_dst / name
        link.unlink(missing_ok=True)
        link.symlink_to(f"../{name}")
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
    named = [(key, root) for key in CLIENTS for root in getattr(args, key)]
    if named:
        return named
    home = real_home()
    found = []
    for key, row in CLIENTS.items():
        given = env_root(row.home_env)
        default = home / row.home_dir / row.home_sub
        if given:
            found.append((key, given / row.home_sub))
        if row.markers:
            if any((default / marker).is_file() for marker in row.markers):
                found.append((key, default))
        elif not given and default.is_dir():
            found.append((key, default))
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
        print(f"left in place: {store}, the --materialize copy with its channels, mailbox and tasks; delete it yourself")


def main():
    skills = [name for name, _ in SKILLS]
    options = listed((f"--{key}" for key in CLIENTS), "or")
    names = listed((row.name for row in CLIENTS.values()), "or")
    parser = argparse.ArgumentParser(
        description=f"Install the {listed(skills, 'and')} skills at"
                    f" {listed((f'ROOT/skills/{name}' for name in skills), 'and')}, or remove them with --uninstall.\n"
                    f"Pass {options} to work only in the directories you list.\n"
                    "With none of these options, the installer uses the default profiles and any extra\n"
                    f"{names} directories in {EXTRA_ROOTS} (separated by {os.pathsep!r}).",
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
    for key, row in CLIENTS.items():
        parser.add_argument(f"--{key}", metavar="ROOT", action="append", default=[],
                            help=f"{row.root_help}; repeatable")
    args = parser.parse_args()
    if args.uninstall:
        uninstall(args)
        return
    for _, source in skills_in(REPO):
        if not (source / "SKILL.md").is_file():
            sys.exit(f"Missing {source / 'SKILL.md'}; run install.py from the channel repository.")
    if args.dry_run and args.materialize is not None:
        dest = default_materialize_dir() if args.materialize == "" else Path(args.materialize)
        sources = skills_in(dest)
        print(f"would materialize: {REPO} -> {dest}")
    else:
        sources = skill_sources(REPO, args.materialize)
        if args.materialize is not None:
            dest = sources[0][1].parent
            print(f"materialized: {REPO} -> {dest}")
    targets = roots(args)
    if not targets:
        sys.exit(f"Found no {names} configuration directory;"
                 f" name one with {listed((f'--{key} ROOT' for key in CLIENTS), 'or')}.")
    create, present, conflicts = preflight(targets, sources)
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
