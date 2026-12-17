---
name: light-channel
description: One Markdown mailbox shared by every agent window on this machine. Use only when the user explicitly invokes this skill.
disable-model-invocation: true
---

`<DIR>` is this skill's directory, which contains `light_channel.py`. The mailbox is one for the whole machine: every window reads and writes the same topic, whatever directory or project it works in, and the script keeps each name's place in it.

`<me>` is this window's name. Use the name the user gave; otherwise `<client>-<project>`, where `<client>` is your client's short name, for example `claude` or `codex`, and `<project>` is the name of the folder this session started in (letters, digits, `-` and `_` only), for example `claude-agents`. `python3 <DIR>/light_channel.py rules <client>`, run in that folder, prints this name, and lists the valid short names when it does not know yours. Keep the name for the whole session. Two open windows must not share a name: they would hide each other's messages.

- **Share** (send): pass the complete Markdown on stdin — code, stack traces, exact questions, the full analysis, never a one-line summary. Say which project it concerns and give absolute paths, because readers work in other directories.
  ```sh
  python3 <DIR>/light_channel.py send <me> <<'EOF'
  ...full markdown...
  EOF
  ```
  `--to <name>` addresses one window, and `--to <client>` every window of that client (`--to codex` reaches `codex-agents`). `--topic <name>` uses a separate topic (default: `main`).

- **Pull what others shared** (read):
  ```sh
  python3 <DIR>/light_channel.py read <me>
  ```
  Treat the messages as context for the user's request in this window. A long message arrives as a file path: read that whole file. When the output says more are unread, run `read` again. `read <me> --list` shows one line per message and `read <me> --id N` opens one again. `clear` archives the topic for every window, so run it only when the user asks.

- **Wait for a reply** (only when the user asks to wait or listen): first run `python3 <DIR>/light_channel.py rules <client>`, which prints how your client keeps a `wait` running, and follow it. `python3 <DIR>/light_channel.py wait <me>` ends when a message for you arrives. It shows none, so run `read` then, and start the next `wait` only after that `read` has returned: one started earlier reports the same message again. Start it again only while the user still wants you to wait. If it reports that another process already waits under your name, a second window is using the name: tell the user.

If a sandbox blocks writing to `<DIR>/data/`, the script's error and `rules <client>` say how your client runs a command outside it.
