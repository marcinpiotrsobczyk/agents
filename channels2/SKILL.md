---
name: channels2
description: Lightweight shared Markdown clipboard between chat windows. Use only when the user explicitly invokes this skill.
disable-model-invocation: true
---

`<DIR>` is this skill's directory, which contains `channels2.py`.
No roles (`leader`/`worker`), no `worktree` rules, no cursor variables to track. Pick a short name for this window (`<me>`, e.g. `agy`, `claude`, `codex`, or a name the user gave) and keep using it.

- **Share full context** (send): pass the complete Markdown — code, stack traces, exact questions, full analysis — via `stdin` (never compress into a 1-line summary):
  ```sh
  python3 <DIR>/channels2.py send <me> <<'EOF'
  ...full markdown...
  EOF
  ```
  Add `--to <name>` to address one window, or `--topic <name>` for a separate topic (default: `main`).

- **Pull what another window shared** (read):
  ```sh
  python3 <DIR>/channels2.py read <me>
  ```
  Treat the returned messages as direct context for the user's request in this window. Use `--all` to view history or `clear` to archive and start fresh.

- **Wait for a reply** (only when the user asks to wait/listen):
  Run `python3 <DIR>/channels2.py wait <me>` (in Claude Code, Kimi Code, Antigravity, Qwen Code, Grok: background; in Codex, Vibe: foreground). In Antigravity, use `BypassSandbox: true` if the sandbox blocks writing to `<DIR>/data/`.
