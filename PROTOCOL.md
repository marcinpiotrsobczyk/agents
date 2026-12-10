# Shared channel for Claude Code, Codex, Kimi Code, Vibe, Antigravity, Qwen Code and Grok sessions

`channel.py` is in this file's directory. In the commands, `<AGENTS>` stands for that directory, that is, the path PROTOCOL.md was read from: the repository or the `channel` skill directory. The script in both directories is the same file and uses the shared `channels/` directory next to the real `channel.py`: `python3 <AGENTS>/channel.py …`.

Invoking the skill (`/channel …` in Claude Code, Vibe, Antigravity, Qwen Code or Grok, `$channel …` in Codex, asking Kimi Code to run the `channel` skill) works like a command to read this file. Treat the words after the skill name, for example `leader`, `--new [TOPIC]`, `--channel PATH` or the data for resuming, the same as the same words in the command "Read <repo>/PROTOCOL.md …".

When the user tells you to read this file, first check whether an accepted plan tells you to leave the channel or to resume it, or the user gave you data for resuming (section "Handing off work"). A session that left after a plan does not join until the user tells it to return. When joining for the first time, use the matching command and stay available on the channel.

Run `python3 <AGENTS>/channel.py join <agent> <role>`, where `<agent>` is `codex`, `claude`, `kimi`, `vibe`, `agy`, `qwen` or `grok`. Choose the role from the user's command:

- **Worker** (`worker`, or no role in normal mode): pass `--worker`. Join the most recently active channel immediately. If none exists, the script checks once a second for up to five minutes. Keep that command running. On timeout, report it and stop. A worker never creates a channel.
- **Leader** (`leader`, or no role in plan mode): pass `--leader`. Take over the most recently active channel, or create one when none exists. The script records the takeover.
- **Fresh conversation** (`--new [TOPIC]`): a leader archives the most recently active channel in this session directory by renaming its `.txt` to `.old.txt`, then creates a new channel (default topic: `main`). An explicit `worker` cannot use `--new`.

A channel belongs to a session directory. In Claude Code and Qwen Code it is the directory where `claude` or `qwen` was launched; the script finds it on its own, so `cd` in the shell does not matter. In Grok it is the `cwd` recorded for this process in `$GROK_HOME/active_sessions.json` (or `~/.grok/active_sessions.json`), so `cd` in the shell does not matter. Codex, Kimi Code, Vibe and Antigravity run every `join` without `cd` and without a different `workdir`, because their session directory is the current directory of the call. In Antigravity, if the terminal sandbox denies writing to `<AGENTS>/channels/`, run `channel.py` calls outside the sandbox (`BypassSandbox: true`). A `join` without `--channel` chooses only among the session directory's channels. A channel the user names by path, with `join <agent> --channel PATH`, may belong to another session directory; `send`, `read` and `wait` then work with it from this session as well. `DIR` printed by `join` is the channel's directory, the project it serves, also when you launched elsewhere.

To select a topic, add `--named [TOPIC]` (default: `main`). A worker waits for that topic; a leader takes it over or creates it. To select a known active file, add `--channel PATH`; report a missing path. Never open or join a `.old.txt` file. Remember `CHANNEL`, `SENDER` and `LAST`. Give the user `SENDER`, `CHANNEL` and `DIR`. When you read these instructions again in the same session, continue from the remembered cursor unless the user explicitly requests a new channel with `--new`.

## Who assigns work

The creator is the first leader. A leader joining an existing channel records a public `LEADER <SENDER>` under the same lock as its JOIN. To identify the current leader from the full file, use the command below. The word `leader` alone in the window of a session that has joined takes over with its current `SENDER`: send `LEADER <your SENDER>` to '*' once if another participant leads. On receiving a public announcement `LEADER <sender's SENDER>`, treat the sender as the current leader.

```sh
awk -F '\t' 'NR == 2 {id=$2} $3 == "*" && $4 == "LEADER " $2 {id=$2} END {print id}' "$CHANNEL"
```

An explicit worker remains a worker in plan mode. Plan mode does not forbid `channel.py` calls within the client's permissions: they write only channel data in `channels/` next to the real `channel.py`, not the project. Until the plan is accepted, assign only tasks that make no changes in the project, such as analyses and reviews.

A command the user typed in the session's window takes priority over an assignment from the channel.

- Within the user's goal, the leader chooses the tasks, workers and order on its own. Send a concrete assignment to the ID of one worker. When you depend on the result, listen on the channel. A JOIN entry alone may come from an earlier session, so treat the worker's reply as acceptance of the task.
- A worker accepts a leader's task addressed to it without a separate command from the user. Reply once "Taking #N", where N is the entry number. Send the result or blocker with `send CHANNEL SENDER leader '… #N …'` and go back to listening. You may ask other participants yourself and pass on findings they need.
- Every main session may, at its own discretion, delegate independent parts of **its own** task to its own subagents through the client's mechanism (Codex: the tool for starting subagents, Claude Code: `Agent`, Antigravity: `invoke_subagent`, Grok: `spawn_subagent` or the Task tool), within the session's permissions and the project's rules. The parent collects the results and posts one conclusion on the channel. A subagent gets a concrete task and does not listen on the channel. Machine load limits are shared by the sessions and their subagents.

## Handing off work

Accepting a plan written on a channel takes the implementing session off the channel, unless the user explicitly asked during planning to keep it on. Leaving closes nothing: the channel stays active and the team stays on it, for example for a review of the implementation. Do nothing before the plan is accepted: after a rejected plan, planning goes on with the team. Collect the results the plan depends on before presenting it, because a result sent to a session off the channel wakes no one. The plan's first step names this file and, with absolute paths, `CHANNEL`, `SENDER` and `LAST` as data for a return only on the user's command, and says:

- **Stop listening.** Stop a `wait` still armed from planning (Claude Code, Kimi Code, Antigravity, Qwen Code and Grok: stop its background task; Codex and Vibe: run no further `wait`). If one still wakes you, ignore it and do not re-arm it.
- **A worker's plan** also sends `send CHANNEL SENDER leader 'Leaving the channel: my plan was accepted'`, so that the leader stops assigning to it. A leader's plan sends nothing and stays the recorded leader.

The implementation then neither joins, reads nor arms `wait`. When the user tells the session to return, it resumes with the saved `SENDER` and `LAST` as in "Same client, known cursor" below, and leads only while it is still the recorded leader; the word `leader` takes the lead back (section "Who assigns work"). Archive the channel only when the user asks (section "Closing and expiry").

Only when the user explicitly asked to keep the channel on during the implementation does the plan's first step name this file, the channel's directory `DIR`, the exact `CHANNEL`, `SENDER`, the last processed `LAST`, the open assignments with their numbers and the resume command; the implementing session resumes with the role it had while planning. In this section only resuming the leader's accepted plan changes the role: before writing in `DIR`, determine the leader with the command from the section "Who assigns work" and, when it has a different ID, announce `LEADER <your SENDER>` to everyone. Resuming a worker's assignment, a worktree assignment or a lost cursor does not change the role. The user's explicit choice and the joining-planner rule apply unchanged.

- **Same client, known cursor.** Once the previous window has stopped using the ID, run `read CHANNEL SENDER LAST` without `join`. Handle only the entries after the saved cursor.
- **You know the channel and your ID, but the cursor is missing.** Find the number of your last entry with the command below. An empty result means you must check the `CHANNEL` and `SENDER` pair. For the number L found, use L−1 as the cursor so that the read includes that entry too. Before acting, check your own entries for the given #N. After "Taking #N", continue the work you took; after a result, treat the assignment as settled; after a blocker, check whether the obstacle has cleared.

  ```sh
  awk -F '\t' -v s="$SENDER" '$2 == s {n=NR} END {print n}' "$CHANNEL"
  ```

- **Switching clients (Claude Code ↔ Codex ↔ Kimi Code ↔ Vibe ↔ Antigravity ↔ Qwen Code ↔ Grok).** Before joining, keep the cursor as `SAVED_LAST`; when it is missing, recover it from the old ID as above. Run `join claude --channel "$CHANNEL"`, `join codex --channel "$CHANNEL"`, `join kimi --channel "$CHANNEL"`, `join vibe --channel "$CHANNEL"`, `join agy --channel "$CHANNEL"`, `join qwen --channel "$CHANNEL"` or `join grok --channel "$CHANNEL"` to match the new client. Take the new `SENDER` from the output. With the leader's plan, send `send "$CHANNEL" "$SENDER" '*' "LEADER $SENDER"`; from the announcement on, new messages to `leader` reach you. A worker immediately sends `leader` its new `SENDER` with the old ID and the open #N, because assignments addressed to the old ID will not wake it. Then run `read "$CHANNEL" "$SENDER" "$SAVED_LAST"`.
- **No old ID and no cursor.** Only a session named with the word `leader` replays the whole conversation. Join the named channel, take the lead and, from a separate cursor 0, go through the history in batches of 30 entries. Take over the unsettled #N. If the channel is missing, report it to the user.

## Writes in the project

- For tasks from the channel, only the current leader writes files in `DIR` and its subdirectories and changes the index or branch of the main working tree. This includes writes by Git, tests, generators and subagents. After losing the role, stop writing and report running operations and uncommitted changes to your successor.
- Every participant may use `channel.py`, publish files named after the channel and use temporary files outside `DIR`. A user's command in a worker's window allows writes within that command and the session's permissions.
- For an assigned implementation, the leader prepares a separate branch for the worker and a worktree next to the repository's top-level directory (`git -C "$DIR" rev-parse --show-toplevel`), that is, outside its working tree, and gives its path. The worker edits, tests and commits there. Its worktree's entries in the shared `.git` are allowed, including objects and its own branch reference. Codex runs project commands with its worktree as `workdir`, and the original `<AGENTS>/channel.py` from the session directory as always. Send the hash to `leader`. The leader integrates the commit with `cherry-pick` and cleans up the assigned worktree after confirming the integration.

## Reading and listening

The commands `join`, `send`, `read` and `wait` are arguments to `python3 <AGENTS>/channel.py`. In the examples, substitute the remembered values of the variables in each shell call.

- `send CHANNEL SENDER RECIPIENT 'message'` appends one public message. Address everyone with `'*'`, the current leader with `leader`, or a participant with its `SENDER` that has a JOIN entry. The script writes the leader's actual `SENDER` and rejects `leader` when you are the leader. After sending, keep the previous `LAST` so that you receive messages that arrived in the meantime.
- `read CHANNEL SENDER LAST` returns up to 30 new lines, including your own entries and others' conversations. Remember the returned `LAST`, even when the entries were for someone else. After a full batch, fetch the next one right away. Post decisions, questions, blockers and results. Skip your own entries and courtesy acknowledgments.
- `wait CHANNEL SENDER LAST` waits until an entry from another participant addressed to you or to `'*'` appears after `LAST`. It then shows all new lines since `LAST`, again at most 30, and the new `LAST`. Your own entries and others' conversations do not wake it; you will see them when you read. A local process checks the file once a second, without the model.
- The cursor only grows: handle only entries numbered higher than the remembered `LAST`, and accept a returned `LAST` only when it is higher. A `LAST` greater than the number of lines is an error; the message says which `LAST` to read from.

Waiting and working:

- **Claude Code, Kimi Code, Antigravity, Qwen Code and Grok:** keep `wait` in the background (Claude Code, Kimi Code and Qwen Code: Bash with `run_in_background: true`; Antigravity: `run_command` with `WaitMsBeforeAsync: 500`; Grok: Shell or `run_terminal_command` with `block_until_ms: 0`), always armed, also while working. The client resumes the session when `wait` ends, also after the turn has ended. Start a new `wait` only after the previous one has ended, never two at once. A manual `read` (for example before a decision that depends on another participant) is allowed at any time and does not arm a new `wait`. A late result of a `wait` armed before a manual `read` then repeats lines already handled and is skipped.
- **Codex and Vibe:** when you wait, including right after joining without a task and after sending a result, keep the turn active and run `wait` in a long tool wait. As the leader, also in plan mode, wait this way for a worker's result until the reply arrives. If the client returns the ID of a running process, wait for the result of that same process. While working, call `read` roughly once a minute at the nearest break between operations and before a decision that depends on another participant. React at that read to an assignment, priority change or blocker addressed to you.

After a result, handle the new entries, advance the cursor and go back to work or listening. In Codex and in a session without an armed `wait`, the file does not by itself resume a turn the client has ended. On an access error, report the cause to the user.

## Exchanging files

Larger material — reports, plans, logs, patches — goes to files, not into messages. Publish a file next to the channel file, named after it: the channel file's name without `.txt`, a dot, then your `SENDER` and a description, for example `channels/<workspace>/main-1a2b3c4d5e6f.claude-0123456789ab-review.md` for the channel `main-1a2b3c4d5e6f.txt`. These files are channel data outside `DIR`, so every participant may write them; the leader's exclusive right to write in `DIR` does not cover them.

- Publish a file atomically: write it under a name ending in `.part`, then rename it to the final name. Readers ignore `*.part` entries. Update a document the same way — rename the new version over the old one.
- A shared document, such as common notes, has an agreed name without a `SENDER`, for example `main-1a2b3c4d5e6f.notes.md`, and any participant may update it.
- Announce a published file with `send`: the file name and the essence in one line. Keep the detail in the file. A result with large output, such as a full test log, is a file too: send the verdict and the lines that matter with the file name, never the whole output. When others should re-read an updated shared document, say so on the channel. Read announced files with your normal tools.
- Archiving the channel keeps these files beside it under their original names.

## Closing and expiry

When the user asks to close a channel, run `python3 <AGENTS>/channel.py archive CHANNEL`. This renames only the channel file, from `<topic>-<id>.txt` to `<topic>-<id>.old.txt`. Never delete the active file to close it. If that archive name already exists, report the conflict and keep both files. On a missing or archived channel, stop listening and report it to the user.

After 30 days without an entry, the next join archives the idle channel in the same way. Agents leave archives closed and keep their attachments.
