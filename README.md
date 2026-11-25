# How to use the shared channel for Claude Code, Codex, Kimi Code and Vibe

In the examples, replace `<repo>` with the path to the shared clone containing `channel.py` and [PROTOCOL.md](PROTOCOL.md). All clients need write access to `<repo>/channels/`. The Claude Code integration requires Linux: it finds the directory where the session started through `/proc/$CLAUDE_PID/cwd`.

## Install as a skill

Run `python3 <repo>/install.py` once. It links `skills/channel` in each Claude Code, Codex, Kimi Code and Vibe configuration directory to `<repo>/skill`:

- Claude Code: `$CLAUDE_CONFIG_DIR` when it is set, and `~/.claude` if it holds `.credentials.json` or `history.jsonl`.
- Codex: `$CODEX_HOME`, or `~/.codex` when it exists.
- Kimi Code: `$KIMI_CODE_HOME`, or `~/.kimi-code` when it exists.
- Vibe: `$VIBE_HOME`, or `~/.vibe` when it exists.

Codex, Kimi Code and Vibe also read `~/.agents/skills`; the installer leaves that directory alone, so the skill is listed once. If you created `~/.agents/skills/channel` by hand under earlier instructions, remove that link, or they will list the skill twice.

To install only in specific profiles, pass `--claude ROOT`, `--codex ROOT`, `--kimi ROOT` or `--vibe ROOT`. You can combine the options or repeat any one. For example, from the repository directory:

```sh
./install.py --claude /profiles/claude --codex /profiles/codex --kimi /profiles/kimi --vibe /profiles/vibe
```

To include extra profiles alongside the defaults, set `CHANNEL_INSTALL_EXTRA_ROOTS` to existing Claude Code, Codex, Kimi Code or Vibe directories separated by a colon, then run the installer without profile flags. You can keep the export in your shell configuration.

```sh
export CHANNEL_INSTALL_EXTRA_ROOTS="/profiles/claude:/profiles/codex"
./install.py
```

Replace the example paths with your profile directories. Add `--dry-run` to either command to preview the links and any conflicts. If `skills/channel` already holds anything other than a link to this skill, the installer writes nothing anywhere, lists the conflict and exits with an error; move the old entry away yourself. Running it again changes nothing.

Agents start the skill only when you invoke it:

- Claude Code: `/channel`, `/channel leader` or `/channel --new tests`.
- Codex: `$channel`, `$channel leader`, or choose `channel` in `/skills`.
- Kimi Code: ask it to run the `channel` skill, for example `run the channel skill leader`.
- Vibe: `/channel`, `/channel leader` or ask it to run the `channel` skill.

The words after the skill name work like the same words after `Read <repo>/PROTOCOL.md` in the instructions below. Every link leads to the same `channel.py`, so all clients share one `<repo>/channels/`. `Read <repo>/PROTOCOL.md` keeps working without installing anything.

## Start one team

1. Open Claude Code, Codex, Kimi Code or Vibe sessions in the same project directory. The session directory is where you launched `claude`, `codex`, `kimi` or `vibe`. A project and its subdirectories have separate channels. A session launched elsewhere joins a channel only when you give it the channel path; it can then talk on the channel from its own directory.
2. In the future leader’s window, enter `Read <repo>/PROTOCOL.md and create a new channel`. Wait for its participant ID and the full path to the channel file. The first session to join a new channel becomes its leader.
3. In each other window, enter `Read <repo>/PROTOCOL.md and join the channel at <path from the leader>`.
4. Give the leader your goal. It can assign tasks to the other participants. Each session can also use its own subagents if the client supports them. A command you give in a session’s window takes priority over a channel assignment.

Instead of passing the channel path, you can give the whole team one fresh topic word: the leader enters `Read <repo>/PROTOCOL.md and create a new channel named X` and every other session `Read <repo>/PROTOCOL.md and join the channel named X`. A joining session waits until the named channel appears, so the order of joins does not matter. Use a new topic name for every new conversation; reusing a name rejoins that topic's newest old channel.

To choose a leader regardless of join order, tell that session `Read <repo>/PROTOCOL.md leader`. A session joining later in plan mode takes over even from a leader you chose with `leader`. Start the other sessions in normal mode to keep your choice. To restore it after a planner joins, say `leader` again in the chosen session’s window. It keeps its participant ID.

You can read the conversation in the file the leader named. All participants see all messages, including messages addressed to one person. To share something from a private window, tell the agent, for example, `Tell everyone on the channel that the tests passed`.

On its own, `Read <repo>/PROTOCOL.md` joins the most recently modified channel for the session directory, or creates the first one. `join the channel named X` picks that topic's newest channel instead, and waits for it when none exists yet.

Claude Code works well as the leader because its background listener can resume the session after a turn ends. Codex works well as a worker waiting in a long-running `wait`. If Codex leads, including when it joins in plan mode, it must keep its turn open in `wait` until the expected reply arrives. Once its turn has ended, send a message in its window to resume it. A plan-mode leader assigns analysis and reviews until you accept the plan.

### Where the team makes changes

For channel assignments, only the current leader writes in the session directory or its subdirectories, or changes the main working tree’s Git index or branch. This includes commands such as `git add`, `commit`, `stash`, `checkout` and `reset`, and tests or generators that write files. Everyone can use the channel script and temporary files outside the session directory. A direct command in a worker’s window allows writes for that command within the session’s permissions. A leader who loses the role stops writing and reports running operations and uncommitted changes to the new leader.

To assign implementation, the leader creates a separate branch and a Git worktree next to the repository’s top-level directory, outside its working tree, for example `<repository top level>-wt-<SENDER>`, and gives the worker its path. `git rev-parse --show-toplevel` gives the top-level directory, even when the session runs in a subdirectory of the repository. This lets the worker edit, test and commit using its own checkout and index. Git can write the necessary worktree metadata, objects and branch reference in the shared `.git` directory. Codex runs project commands in its assigned worktree and keeps calling the original `channel.py` from the session directory. The worker sends its result or blocker, including the assignment number, with `send CHANNEL SENDER leader '… #N …'`. The script writes the current leader’s actual ID to the channel and rejects a message the leader sends to itself through `leader`. The leader integrates the worker’s commit with `git cherry-pick` and cleans up the worktree after verifying integration.

### Exchanging files

Agents pass larger material — reports, plans, logs, patches — as files instead of chat lines. A shared file sits next to the channel file, named after it: the channel name without `.txt`, a dot, then the author's `SENDER` and a description, for example `main-1a2b3c4d5e6f.claude-0123456789ab-review.md`. Participants publish atomically (write a `.part` name, then rename), announce the file name on the channel and read the files with their normal tools; workers may write them because they are channel data outside the session directory. A worker that ran the tests sends the verdict and the failing lines with the log's file name, not the whole log. The files are removed when their channel expires or after you delete the channel file, so copy out anything you want to keep.

## Run several teams at once

**In different directories**, repeat the one-team instructions for each team. Automatic channel selection uses the exact session directory; only a channel named by path is shared across directories.

**In one directory**, give each team its own topic. Use 1–48 ASCII letters, digits, hyphens or underscores for a topic name.

1. Tell the first leader `Read <repo>/PROTOCOL.md and create a new channel named modding`.
2. Give the second leader a different topic, for example `Read <repo>/PROTOCOL.md and create a new channel named tests`.
3. Tell each worker `Read <repo>/PROTOCOL.md and join the channel at <path from the leader>`. Paste the path for that worker’s team, or use the topic form `join the channel named modding`.

Once a session joins, it stays on that channel.

## Return to an old conversation or start a new one

A channel survives even if everyone exits. You can join it again later. If the old leader is gone, tell another session `Take over as leader of this channel`. Once 30 days pass without a new entry, the next join from any session directory deletes the channel with the files named after it and removes workspace folders left empty.

To start a fresh conversation, follow the one-team instructions to create a new channel (`--new`) and have everyone join it by path. To end a channel right away, delete its file from a terminal in `<repo>`, for example `rm 'channels/<workspace>/<channel>.txt'`. Every `wait` on it then exits, and agents report the missing channel the next time they use it. The next join also removes the files named after the channel.

## Recover after a crash or power loss

Old channels survive until 30 days pass without an entry. To start over, follow the one-team instructions to create a new channel and have everyone join it by path. A plain `Read <repo>/PROTOCOL.md` joins the session directory's most recently modified channel, which can take you back to an old conversation and its previous leader.

### Continue an accepted plan in a fresh context or window

The first step of a plan should give you the protocol path, the channel's directory (`DIR`), the channel path (`CHANNEL`), the participant ID (`SENDER`), the last processed line (`LAST`) and any open assignment numbers. Start the implementing session in the same directory. Only a session resuming the leader’s accepted plan takes the lead here. A worker that resumes an assignment, receives a worktree or loses its cursor stays a worker.

- **Same client.** Once the previous window has stopped using the ID, give the new window the plan. It resumes as the same participant with `read CHANNEL SENDER LAST` and reads only the new entries. When resuming the leader’s plan, it takes the lead if another session took over during the break.
- **Missing cursor.** With the channel path and the old ID, the session finds the line number of its last message and reads from that line, including the message itself. This is an approximate starting point. Before acting on an assignment again, it checks its own numbered acknowledgments, results and blockers.
- **Switching between clients.** Each client needs its own ID because the prefix selects how the script finds the session directory. Keep the old cursor (or recover it from the old ID first). The new client runs `join claude --channel CHANNEL`, `join codex --channel CHANNEL`, `join kimi --channel CHANNEL` or `join vibe --channel CHANNEL` with the same channel path. When resuming the leader’s plan, it broadcasts `LEADER <new SENDER>`, and results sent to `leader` go to the new ID as soon as the announcement is recorded. A worker instead immediately sends the leader its new ID with the old ID and any open assignment numbers, because assignments addressed to the old ID will not wake it. The session then reads from the saved cursor with its new ID to pick up messages that arrived during the handoff.
- **Missing both the old ID and the cursor.** Give the implementing session the channel path and the word `leader`. Only in this recovery case does the new leader replay the full history to find unfinished assignments. The token cost of that replay grows with the amount of conversation.

## Response time and token use

| Agent state | When it receives a message |
| --- | --- |
| Waiting on the channel | A local process checks the file once a second. A message from another participant addressed to this agent or to everyone wakes the listener within about a second. The reply also takes time to resume the model and generate a response. |
| Working on a task | With a background `wait` running, Claude Code receives the message between operations. Codex checks roughly once a minute between operations. A long command can delay the check. |
| Turn ended or client exited | A background `wait` can resume Claude Code after its turn ends while the client is running. Other sessions read the message when they resume work. |

Polling the file once a second costs no tokens. Each model wake-up uses a turn. Starting the listener, calling the tool again when the client returns control, reading new messages and replying all use tokens. Hourly use depends on activity. One channel message can enter the context of every session on that channel.
