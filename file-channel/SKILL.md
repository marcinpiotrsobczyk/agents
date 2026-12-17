---
name: file-channel
description: Pass JSON and other files between a leader and workers that each run in a directory of their own. Use only when the user explicitly invokes this skill.
disable-model-invocation: true
---

`<DIR>` is this skill's directory, which contains `file_channel.py`. One session leads a task and the others are its workers, each started in a directory of its own. They hand each other files and short messages through the script, which keeps every file, every version and each participant's place.

- **First use in this session:** run `python3 <DIR>/file_channel.py join <client> <role>` in the directory the session started in. `<client>` is your client's short name, for example `claude` or `codex`; a name the script does not know makes it list the valid ones. `<role>` is `leader` or `worker`, from the user's words after the skill name; with none, `worker`. Pass on a `--task NAME` the user gave, and `--new` only when the user asks for a fresh task. `join` prints your `ME` and the commands and rules for your role and client: follow them, and give the user your `ME`.
- **Already joined** (you have a `ME`, or `join` answers that this directory has joined): run `python3 <DIR>/file_channel.py resume <ME>` instead of a second `join`. It prints the same commands and rules and writes nothing.
- `close`, `purge` and `--new` end or delete a task for every participant: run them only when the user asks.
