# Shared channel for agent sessions

`channel.py` is in this file's directory. In the commands, `<AGENTS>` stands for that directory, that is, the path PROTOCOL.md was read from: the repository or the `channel` skill directory. The script in both directories is the same file and uses the shared `channels/` directory next to the real `channel.py`: `python3 <AGENTS>/channel.py …`.

Invoking the `channel` skill works like a command to read this file. Treat the words after the skill name, for example `leader`, `--new [TOPIC]`, `--channel PATH` or the data for resuming, the same as the same words in the command "Read <repo>/PROTOCOL.md …".

When the user tells you to read this file, first check whether an accepted plan tells you to leave the channel or to resume it, or the user gave you data for resuming (section "Handing off work"). A session that left after a plan does not join until the user tells it to return. When joining for the first time, use the matching command and stay available on the channel.

Run `python3 <AGENTS>/channel.py join <agent> <role>`, where `<agent>` is your client's short name, for example `claude` or `codex`; a name the script does not know makes it list the valid ones. Run every `join` without `cd` and without a different `workdir`. If a sandbox denies writing to `<AGENTS>/channels/`, run `channel.py` calls outside the sandbox. Choose the role from the user's command:

- **Worker** (`worker`, or no role in normal mode): pass `--worker`. Join the most recently active channel immediately. If none exists, the script checks once a second for up to five minutes. Keep that command running. On timeout, report it and stop. A worker never creates a channel.
- **Leader** (`leader`, or no role in plan mode): pass `--leader`. Take over the most recently active channel, or create one when none exists. The script records the takeover.
- **Fresh conversation** (`--new [TOPIC]`): a leader archives the most recently active channel in this session directory by renaming its `.txt` to `.old.txt`, then creates a new channel (default topic: `main`). An explicit `worker` cannot use `--new`.

A channel belongs to a session directory: the directory the client was launched in. Where the client's shell does not stay in that directory, the script finds it on its own, so `cd` in the shell does not matter. A `join` without `--channel` chooses only among the session directory's channels. A channel the user names by path, with `join <agent> --channel PATH`, may belong to another session directory; `send`, `read` and `wait` then work with it from this session as well. `DIR` printed by `join` is the channel's directory, the project it serves, also when you launched elsewhere.

To select a topic, add `--named [TOPIC]` (default: `main`). A worker waits for that topic; a leader takes it over or creates it. To select a known active file, add `--channel PATH`; report a missing path. Never open or join a `.old.txt` file. Remember `CHANNEL` and `SENDER`. Give the user `SENDER`, `CHANNEL` and `DIR`. When you read these instructions again in the same session, continue with `read` unless the user explicitly requests a new channel with `--new`.

`join` ends with the `RULES` for your client: how to keep `wait` running, how to stop listening and how to start subagents. They are part of these instructions. A session that resumes without `join` gets them from `python3 <AGENTS>/channel.py rules <agent>`.

## Who assigns work

The creator is the first leader. A leader joining an existing channel records a public `LEADER <SENDER>` under the same lock as its JOIN. To identify the current leader from the full file, use the command below. The word `leader` alone in the window of a session that has joined takes over with its current `SENDER`: send `LEADER <your SENDER>` to '*' once if another participant leads. On receiving a public announcement `LEADER <sender's SENDER>`, treat the sender as the current leader.

```sh
awk -F '\t' 'NR == 2 {id=$2} $3 == "*" && $4 == "LEADER " $2 {id=$2} END {print id}' "$CHANNEL"
```

An explicit worker remains a worker in plan mode. Plan mode does not forbid `channel.py` calls within the client's permissions: they write only channel data in `channels/` next to the real `channel.py`, not the project. Until the plan is accepted, assign only tasks that make no changes in the project, such as analyses and reviews.

A command the user typed in the session's window takes priority over an assignment from the channel.

- Within the user's goal, the leader chooses the tasks, workers and order on its own. Send a concrete assignment to the ID of one worker. When you depend on the result, listen on the channel. A JOIN entry alone may come from an earlier session, so treat the worker's reply as acceptance of the task.
- A worker accepts a leader's task addressed to it without a separate command from the user. Reply once "Taking #N", where N is the entry number. Send the result or blocker with `send CHANNEL SENDER leader '… #N …'` and go back to listening. You may ask other participants yourself and pass on findings they need.
- Every main session may, at its own discretion, delegate independent parts of **its own** task to its own subagents through the client's mechanism, which your `RULES` name, within the session's permissions and the project's rules. The parent collects the results and posts one conclusion on the channel. A subagent gets a concrete task and does not listen on the channel. Machine load limits are shared by the sessions and their subagents.

## Handing off work

Accepting a plan written on a channel takes the implementing session off the channel, unless the user explicitly asked during planning to keep it on. Leaving closes nothing: the channel stays active and the team stays on it, for example for a review of the implementation. Do nothing before the plan is accepted: after a rejected plan, planning goes on with the team. Collect the results the plan depends on before presenting it, because a result sent to a session off the channel wakes no one. The plan's first step names this file and, with absolute paths, `CHANNEL` and `SENDER` as data for a return only on the user's command, and says:

- **Stop listening.** Stop a `wait` still armed from planning, the way your `RULES` say. If one still wakes you, ignore it and do not re-arm it.
- **A worker's plan** also sends `send CHANNEL SENDER leader 'Leaving the channel: my plan was accepted'`, so that the leader stops assigning to it. A leader's plan sends nothing and stays the recorded leader.

The implementation then neither joins, reads nor arms `wait`. When the user tells the session to return, it resumes with the saved `SENDER` as in "Same client" below, and leads only while it is still the recorded leader; the word `leader` takes the lead back (section "Who assigns work"). Archive the channel only when the user asks (section "Closing and expiry").

Only when the user explicitly asked to keep the channel on during the implementation does the plan's first step name this file, the channel's directory `DIR`, the exact `CHANNEL`, `SENDER`, the open assignments with their numbers and the resume command; the implementing session resumes with the role it had while planning. In this section only resuming the leader's accepted plan changes the role: before writing in `DIR`, determine the leader with the command from the section "Who assigns work" and, when it has a different ID, announce `LEADER <your SENDER>` to everyone. Resuming a worker's assignment or a worktree assignment does not change the role. The user's explicit choice and the joining-planner rule apply unchanged.

- **Same client.** Once the previous window has stopped using the ID, run `rules <agent>` and then `read CHANNEL SENDER`, without `join`. The script kept the place: `read` shows the entries after the last line it showed this ID.
- **Switching clients.** First read to the end under the old ID: run `read "$CHANNEL" "$OLD_SENDER"` until no `MORE=` line follows. Then run `join <agent> --channel "$CHANNEL"` with the new client's name and take the new `SENDER` from the output. With the leader's plan, send `send "$CHANNEL" "$SENDER" '*' "LEADER $SENDER"`; from the announcement on, new messages to `leader` reach you. A worker immediately sends `leader` its new `SENDER` with the old ID and the open #N, because assignments addressed to the old ID will not wake it.
- **No old ID.** Only a session named with the word `leader` replays the whole conversation. Join the named channel, take the lead and go through the history from its start: run `read CHANNEL SENDER 0`, then `read CHANNEL SENDER` while a `MORE=` line follows. Take over the unsettled #N. If the channel is missing, report it to the user.

## Writes in the project

- For tasks from the channel, only the current leader writes files in `DIR` and its subdirectories and changes the index or branch of the main working tree. This includes writes by Git, tests, generators and subagents. After losing the role, stop writing and report running operations and uncommitted changes to your successor.
- Every participant may use `channel.py`, publish files named after the channel and use temporary files outside `DIR`. A user's command in a worker's window allows writes within that command and the session's permissions.
- For an assigned implementation, the leader prepares a separate branch for the worker and a worktree next to the repository's top-level directory (`git -C "$DIR" rev-parse --show-toplevel`), that is, outside its working tree, and gives its path. The worker edits, tests and commits there. Its worktree's entries in the shared `.git` are allowed, including objects and its own branch reference. Send the hash to `leader`. The leader integrates the commit with `cherry-pick` and cleans up the assigned worktree after confirming the integration.

## Reading and listening

The commands `join`, `send`, `read` and `wait` are arguments to `python3 <AGENTS>/channel.py`. In the examples, substitute the remembered values of the variables in each shell call.

- `send CHANNEL SENDER RECIPIENT 'message'` appends one public message. Address everyone with `'*'`, the current leader with `leader`, or a participant with its `SENDER` that has a JOIN entry. The script writes the leader's actual `SENDER` and rejects `leader` when you are the leader.
- `read CHANNEL SENDER` returns up to 30 lines after the last one it showed you, including your own entries and others' conversations, and keeps the new place. When a `MORE=` line follows, fetch the next batch right away. Post decisions, questions, blockers and results. Skip your own entries and courtesy acknowledgments.
- `wait CHANNEL SENDER` waits until an entry from another participant addressed to you or to `'*'` appears after that place. It then ends with `NEW=` and shows no entries: run `read`. Only `read` moves your place, so a `wait` whose result you never see loses nothing. Your own entries and others' conversations do not wake it; you will see them when you read. A local process checks the file once a second, without the model.
- `read CHANNEL SENDER N` starts again after line N instead and continues from there, for example to see earlier entries once more. An N greater than the number of lines is an error; the message says which N to read from.

How to keep `wait` running is in your `RULES`. After `wait` ends, run `read`, handle the new entries and go back to work or listening. In a session without an armed `wait`, the file does not by itself resume a turn the client has ended. On an access error, report the cause to the user.

## Exchanging files

Larger material — reports, plans, logs, patches — goes to files, not into messages. Publish a file next to the channel file, named after it: the channel file's name without `.txt`, a dot, then your `SENDER` and a description, for example `channels/<workspace>/main-1a2b3c4d5e6f.claude-0123456789ab-review.md` for the channel `main-1a2b3c4d5e6f.txt`. These files are channel data outside `DIR`, so every participant may write them; the leader's exclusive right to write in `DIR` does not cover them.

- Publish a file atomically: write it under a name ending in `.part`, then rename it to the final name. Readers ignore `*.part` entries. Update a document the same way — rename the new version over the old one.
- A shared document, such as common notes, has an agreed name without a `SENDER`, for example `main-1a2b3c4d5e6f.notes.md`, and any participant may update it.
- Announce a published file with `send`: the file name and the essence in one line. Keep the detail in the file. A result with large output, such as a full test log, is a file too: send the verdict and the lines that matter with the file name, never the whole output. When others should re-read an updated shared document, say so on the channel. Read announced files with your normal tools.
- Archiving the channel keeps these files beside it under their original names. The `*.cursor` files there are the script's own: each holds one participant's place.

## Closing and expiry

When the user asks to close a channel, run `python3 <AGENTS>/channel.py archive CHANNEL`. This renames only the channel file, from `<topic>-<id>.txt` to `<topic>-<id>.old.txt`. Never delete the active file to close it. If that archive name already exists, report the conflict and keep both files. On a missing or archived channel, stop listening and report it to the user.

After 30 days without an entry, the next join archives the idle channel in the same way. Agents leave archives closed and keep their attachments.
