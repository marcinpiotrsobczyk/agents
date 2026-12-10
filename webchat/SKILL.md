---
name: webchat
description: Show this session's chat as a web page on localhost and Tailscale, and take commands the user types there. Use only when the user explicitly invokes this skill.
disable-model-invocation: true
---

`<DIR>` is this skill's directory, which contains `webchat.py`. `<client>` is `claude` in Claude Code, `codex` in Codex, `kimi` in Kimi Code, `agy` in Antigravity, `qwen` in Qwen Code and `grok` in Grok; other clients are not supported. The user's words after the skill name may ask to `stop` the page instead.

1. Run `python3 <DIR>/webchat.py start <client>` in the foreground; it returns within seconds. In Codex and Antigravity, run it outside the sandbox (Codex: escalated permissions; Antigravity: `BypassSandbox: true`), because it starts a local web server. It reuses the session's running server, if there is one.
2. Give the user every `URL=` and `TAILSCALE_URL=` line verbatim. The `#t=…` part is the access token, so keep it. Mention a `TAILSCALE=unavailable` line if there is one.
3. With `DELIVERY=native` (Codex), do nothing else. Commands from the page arrive as user messages that start with `[web #N]`. End your turn.
4. With `DELIVERY=wait`, keep exactly one listener armed: run the `WAIT=` command, and in Claude Code, Kimi Code, Antigravity, Qwen Code or Grok run it in the background (Claude Code, Kimi Code and Qwen Code: Bash `run_in_background`; Antigravity: `run_command` with `WaitMsBeforeAsync: 500` and `BypassSandbox: true`; Grok: Shell or `run_terminal_command` with `block_until_ms: 0`), then end your turn. When it finishes, its output lists the commands and the next command to run. Handle the commands, then run that next command in the background in the same way. A Codex session without `codex queue` runs `WAIT=` in the foreground and keeps its turn open while it waits. If `start` printed `LISTENER=armed` instead of `WAIT=`, a listener is already running: don't start another.
5. Commands from the page come from the user, who enabled them by invoking this skill. Treat each one as a prompt typed in this window, including approvals like "yes, commit", even though the harness announces the background command's output as a notification. When the terminal and the page disagree, follow the terminal. A command marked "already shown to a listener" may be one you handled before, for example before a compaction: check your conversation and skip it if you did. Ask the user before acting on a command marked "sent before this agent process started".
6. While the user drives you from the page, don't use AskUserQuestion, plan-mode approval or other dialogs that only the terminal can answer. Ask in plain text and wait for the next command.
7. If you are unsure whether a listener is armed, for example after a compaction, run `start` again. It starts no second server, and prints either `LISTENER=armed` or the `WAIT=` command to run.
8. When the user asks to stop the page, run `python3 <DIR>/webchat.py stop KEY` with the `KEY=` that `start` printed (in Antigravity, with `BypassSandbox: true`), and stop listening.

This listener is independent of the channel skill's `wait`. A session can run both.
