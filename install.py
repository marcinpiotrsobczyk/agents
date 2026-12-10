#!/usr/bin/env python3
"""Link the channel and webchat skills into Claude Code, Codex, Kimi Code, Vibe, Antigravity, Qwen Code and Grok configuration directories."""
import argparse
import os
from pathlib import Path
import pwd
import sys

REPO = Path(__file__).resolve().parent
# (name under ROOT/skills, directory it links to); webchat itself refuses clients it cannot serve.
SKILLS = (("channel", REPO / "skill"), ("webchat", REPO / "webchat"))
MARKERS = (".credentials.json", "history.jsonl")
EXTRA_ROOTS = "CHANNEL_INSTALL_EXTRA_ROOTS"
# Tests only: a stand-in for the home directory from the password database.
TEST_HOME = "CHANNEL_INSTALL_TEST_HOME"


def real_home():
    return Path(os.environ.get(TEST_HOME) or pwd.getpwuid(os.getuid()).pw_dir)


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


def preflight(targets):
    """Check every target before anything is written; return the links to create, existing links and conflicts."""
    create, present, conflicts, seen = [], [], [], set()
    for client, root in targets:
        root = Path(os.path.abspath(root))
        skills = root / "skills"
        key = Path(os.path.realpath(skills))
        if key in seen:
            continue
        seen.add(key)
        if not root.is_dir():
            conflicts.append((client, root, "not an existing directory"))
            continue
        if os.path.lexists(skills) and not skills.is_dir():
            conflicts.append((client, skills, f"{describe(skills)}, not a directory"))
            continue
        for name, source in SKILLS:
            link = skills / name
            if link.is_symlink() and Path(os.path.realpath(link)) == source:
                present.append((client, link))
            elif os.path.lexists(link):
                conflicts.append((client, link, f"{describe(link)}; move it away yourself to install here"))
            else:
                create.append((client, link, source))
    return create, present, conflicts


def main():
    parser = argparse.ArgumentParser(
        description="Install the channel and webchat skills at ROOT/skills/channel and ROOT/skills/webchat.\n"
                    "Pass --claude, --codex, --kimi, --vibe, --agy, --qwen or --grok to install only in the directories you list.\n"
                    "With none of these options, the installer uses the default profiles and any extra\n"
                    "Claude Code, Codex, Kimi Code, Vibe, Antigravity, Qwen Code or Grok directories"
                    f" in {EXTRA_ROOTS} (separated by {os.pathsep!r}).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=("Examples\n"
                "  ./install.py --claude /profiles/claude --codex /profiles/codex --agy /profiles/gemini/config\n"
                f"  {EXTRA_ROOTS}=/profiles/claude{os.pathsep}/profiles/vibe ./install.py"))
    parser.add_argument("--dry-run", action="store_true", help="show the planned links and conflicts, write nothing")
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
    for _, source in SKILLS:
        if not (source / "SKILL.md").is_file():
            sys.exit(f"Missing {source / 'SKILL.md'}; run install.py from the channel repository.")
    targets = roots(args)
    if not targets:
        sys.exit("Found no Claude Code, Codex, Kimi Code, Vibe, Antigravity, Qwen Code or Grok configuration directory;"
                 " name one with --claude ROOT, --codex ROOT, --kimi ROOT, --vibe ROOT, --agy ROOT, --qwen ROOT"
                 " or --grok ROOT.")
    create, present, conflicts = preflight(targets)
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
