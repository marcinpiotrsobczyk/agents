"""What every skill in this repository knows about a client (an agent harness): one row per client, facts only.

The skills load this file by path, relative to their own script, so it has to stay in the repository's top directory
and `install.py --materialize` copies it. It holds no wording of any protocol: each script builds its own sentences
from the fields.

To add a client:
 1. Add its row to CLIENTS. That is all `channel`, `light-channel`, `file-channel` and `install.py` need: the
    client can join, gets its rules printed, and the installer finds its configuration directory and gains a
    `--<key>` option.
 2. Add its row to the "Supported clients" table in README.md; tests/test_clients.py compares the two.
 3. Only for `webchat`: write a session resolver and a transcript normalizer in webchat/webchat.py and add them to
    RESOLVERS and NORMALIZERS there. That part is code, not a row; without it `webchat` refuses the client by name.
 4. Run `python3 -m pytest -q`.
"""
import argparse
from collections import namedtuple

# name        what the client is called in text
# background  how it runs a command in the background and is resumed when the command ends;
#             None when it can only wait in the foreground, with its turn open
# sandbox     how it runs a command outside its sandbox; None when there is nothing to say
# subagents   what its mechanism for starting subagents is called
# pid_var     the variable holding the client's process ID, when its shell does not stay in the session directory
# invoke      how the user starts a skill in it; {skill} is the skill's name
# home_env    the variable naming its configuration directory
# home_dir    that directory's default name under the user's home
# home_sub    the part of it that holds `skills/`, under both the variable's and the default directory
# markers     files of which the default directory must hold one to count as a profile; with markers the
#             default directory is used in addition to the variable's, without them only when the variable is unset
# root_help   what `install.py --<key> ROOT` asks for
Client = namedtuple("Client", "name background sandbox subagents pid_var invoke home_env home_dir home_sub markers"
                              " root_help")
BASH = "Bash with `run_in_background: true`"


def row(name, background, home_env, home_dir, root_help, *, sandbox=None, subagents=None, pid_var=None,
        invoke="/{skill}", home_sub="", markers=()):
    return Client(name, background, sandbox, subagents, pid_var, invoke, home_env, home_dir, home_sub, markers,
                  root_help)


CLIENTS = {
    "claude": row("Claude Code", BASH, "CLAUDE_CONFIG_DIR", ".claude", "a Claude Code configuration directory",
                  subagents="`Agent`", pid_var="CLAUDE_PID", markers=(".credentials.json", "history.jsonl")),
    "codex": row("Codex", None, "CODEX_HOME", ".codex", "a Codex home directory",
                 sandbox="escalated permissions", subagents="the tool for starting subagents", invoke="${skill}"),
    "kimi": row("Kimi Code", BASH, "KIMI_CODE_HOME", ".kimi-code", "a Kimi Code home directory",
                invoke="/skill:{skill}"),
    "vibe": row("Vibe", None, "VIBE_HOME", ".vibe", "a Mistral Vibe home directory"),
    "agy": row("Antigravity", "`run_command` with `WaitMsBeforeAsync: 500`", "ANTIGRAVITY_GEMINI_DIR", ".gemini",
               "an Antigravity configuration directory", sandbox="`BypassSandbox: true`",
               subagents="`invoke_subagent`", home_sub="config"),
    "qwen": row("Qwen Code", BASH, "QWEN_CONFIG_DIR", ".qwen", "a Qwen Code configuration directory",
                pid_var="QWEN_PID"),
    "grok": row("Grok", "Shell or `run_terminal_command` with `block_until_ms: 0`", "GROK_HOME", ".grok",
                "a Grok home directory", subagents="`spawn_subagent` or the Task tool"),
}


def parse(value):
    """An argparse type: the key of a client, or an error that lists the valid ones."""
    if value not in CLIENTS:
        raise argparse.ArgumentTypeError(
            "Unknown client. Use one of: " + ", ".join(f"{key} ({client.name})" for key, client in CLIENTS.items()) + ".")
    return value


def outside_sandbox(key=None):
    """`outside the sandbox`, with the client's way of doing that when it has one; key may name no client."""
    how = CLIENTS[key].sandbox if key in CLIENTS else None
    return f"outside the sandbox ({how})" if how else "outside the sandbox"
