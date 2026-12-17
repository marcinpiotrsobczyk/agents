# Skills that let agent sessions work together

This repository holds four skills for the clients in the table below:

| Skill | Use it to | Who takes part |
| --- | --- | --- |
| `channel` | run a team on one project: a leader assigns work, workers report, with plan mode, worktrees and handoffs | sessions started in the same project directory |
| [`file-channel`](#pass-files-between-a-leader-and-workers-file-channel) | pass JSON and other files, one at a time or as sets, between a leader and workers on one task | a leader, and workers that each run in a directory of their own |
| [`light-channel`](#pass-context-between-any-windows-light-channel) | hand a full message from one window to another | any window on the machine, no roles |
| [`webchat`](#watch-and-drive-a-session-from-a-browser-webchat) | show one session's chat as a web page and type commands into it | one session and your browser |

`channel` is described first.

## Supported clients

| Key | Client | Configuration directory | Invoke a skill | Waits in the background | `webchat` |
| --- | --- | --- | --- | --- | --- |
| `claude` | Claude Code | `$CLAUDE_CONFIG_DIR`, and `~/.claude` if it holds `.credentials.json` or `history.jsonl` | `/channel` | yes | yes |
| `codex` | Codex | `$CODEX_HOME`, or `~/.codex` when it exists | `$channel` | no | yes |
| `kimi` | Kimi Code | `$KIMI_CODE_HOME`, or `~/.kimi-code` when it exists | `/skill:channel` | yes | yes |
| `vibe` | Vibe | `$VIBE_HOME`, or `~/.vibe` when it exists | `/channel` | no | no |
| `agy` | Antigravity | `$ANTIGRAVITY_GEMINI_DIR/config`, or `~/.gemini/config` when it exists | `/channel` | yes | yes |
| `qwen` | Qwen Code | `$QWEN_CONFIG_DIR`, or `~/.qwen` when it exists | `/channel` | yes | yes |
| `grok` | Grok | `$GROK_HOME`, or `~/.grok` when it exists | `/channel` | yes | yes |

The key is the client's short name: an agent passes it to the scripts, and the installer takes it as an option. A client that waits in the background is resumed by its listener when a message arrives, also after its turn has ended; the others keep their turn open while they wait and check for messages between operations. The table mirrors [`clients.py`](clients.py), the one file all four skills and the installer read about clients. To add a client, add its row there and here; the list at the top of that file says what else `webchat` needs.

In the examples, replace `<repo>` with the path to the shared clone containing `channel.py` and [PROTOCOL.md](PROTOCOL.md). All clients need write access to `<repo>/channels/`. For `channel`, the Claude Code, Qwen Code and Grok integrations require Linux: they find the session directory through `/proc/$CLAUDE_PID/cwd`, `/proc/$QWEN_PID/cwd`, or a live row in `$GROK_HOME/active_sessions.json`.

## Install as a skill

Run `python3 <repo>/install.py` once. In each client's configuration directory (the table above says where it looks) it links `skills/channel` to `<repo>/skill`, `skills/light-channel` to `<repo>/light-channel`, `skills/file-channel` to `<repo>/file-channel` and `skills/webchat` to `<repo>/webchat`.

Codex, Kimi Code, Vibe and Antigravity also read `~/.agents/skills`; the installer leaves that directory alone, so the skill is listed once. If you created `~/.agents/skills/channel` by hand under earlier instructions, remove that link, or they will list the skill twice. Grok also reads `~/.claude/skills` and `~/.agents/skills`. The installer links only into `~/.grok/skills`, which Grok prefers, so the skill is listed once.

To install only in specific profiles, pass `--<key> ROOT` with a client's key from the table. You can combine the options or repeat any one. For example, from the repository directory:

```sh
./install.py --claude /profiles/claude --codex /profiles/codex --agy /profiles/gemini/config
```

To include extra profiles alongside the defaults, set `CHANNEL_INSTALL_EXTRA_ROOTS` to existing configuration directories of any of these clients, separated by a colon, then run the installer without profile flags. You can keep the export in your shell configuration.

```sh
export CHANNEL_INSTALL_EXTRA_ROOTS="/profiles/claude:/profiles/codex"
./install.py
```

Replace the example paths with your profile directories. Add `--dry-run` to either command to preview the links and any conflicts. If one of the four `skills/<name>` entries already holds anything other than a link to this repository's skill, the installer writes nothing anywhere, lists the conflict and exits with an error; move the old entry away yourself. Running it again changes nothing. After pulling a version that adds a skill, run it again: it adds only the missing links. After one that renames or drops a skill, run `./install.py --uninstall` first, because the installer never removes a link on its own.

To install from a temporary clone and keep working after you delete it or reboot, pass `--materialize`. It copies `channel.py`, `PROTOCOL.md`, `clients.py`, `skill/`, `light-channel/`, `file-channel/` and `webchat/`, and creates `channels/`, `light-channel/data/` and `file-channel/data/` under `~/.local/share/agents` (or `$XDG_DATA_HOME/agents`, or the directory in `$CHANNEL_INSTALL_MATERIALIZE`), then links your profiles there. Re-run the same command from a fresher clone to refresh the copied files; existing `channels/`, `light-channel/data/` and `file-channel/data/` directories are left as they are. Profile links still go into each client's `skills/` directory as symlinks, not copies.

```sh
git clone <url> /tmp/agents && python3 /tmp/agents/install.py --materialize --grok
```

To remove the skills, run `./install.py --uninstall`. It works in the same directories as the installer, takes the same profile options and `--dry-run`, and removes every link in `skills/` that leads into this repository or into the `--materialize` copy; name a copy in another place with `--materialize DIR`. A link that an earlier version made to a skill since renamed goes too. Directories, files and links to other places stay and are listed when they hold a skill's name. The copy also stays, with its `channels/`, `light-channel/data/` and `file-channel/data/`: delete that directory yourself.

Agents start a skill only when you invoke it, in the form the table shows for your client: `/channel worker`, `/channel leader` or `/channel --new tests`. Codex also lists the skill in `/skills`, and any client can be asked in words to run the `channel` skill.

The words after the skill name work like the same words after `Read <repo>/PROTOCOL.md` in the instructions below. Every link leads to the same `channel.py`, so all clients share one `<repo>/channels/`. `Read <repo>/PROTOCOL.md` keeps working without installing anything. The protocol names no client: what differs between clients — how each keeps its listener running and starts subagents — is one row per client in `clients.py`, which `join` prints as that client's rules (`python3 <repo>/channel.py rules <agent>` shows them).

## Start one team

1. Open sessions of any supported clients in the same project directory. The session directory is where you launched the client. Grok's directory is the `cwd` in its session registry, so a `cd` in the shell does not move the channel. A project and its subdirectories have separate channels. A session launched elsewhere joins a channel only when you give it the channel path; it can then talk on the channel from its own directory.
2. Tell the leader `Read <repo>/PROTOCOL.md leader` and give it the goal. It takes over the most recently active channel in that directory, or creates one.
3. Tell each worker `Read <repo>/PROTOCOL.md worker`. It joins immediately if an active channel exists. Otherwise it checks every second for five minutes and reports a timeout. You can start the workers first.
4. To choose a specific conversation, add `--channel PATH` for a known active file, or `--named TOPIC` to select by topic. The leader can also create a missing topic with `--named TOPIC`.

With no role, a normal session joins as a worker and a plan-mode session as a leader. An explicit role takes precedence. To take over in a session already on the channel, say `leader` in its window.

You can read the conversation in the file the leader named. All participants see all messages, including messages addressed to one person. To share something from a private window, tell the agent, for example, `Tell everyone on the channel that the tests passed`.

Claude Code works well as the leader because its background listener can resume the session after a turn ends. Codex works well as a worker waiting in a long-running `wait`. If Codex leads, including when it joins in plan mode, it must keep its turn open in `wait` until the expected reply arrives. Once its turn has ended, send a message in its window to resume it. A plan-mode leader assigns analysis and reviews until you accept the plan. Accepting the plan takes the implementing session off the channel without closing it: the workers stay on the channel, and results sent to the leader meanwhile wait in the file. To have the team review the implementation, tell the session `leader` in its window once it finishes. To keep the session on the channel during implementation, say so explicitly while planning. Archive the channel when you are done with it.

### Where the team makes changes

For channel assignments, only the current leader writes in the session directory or its subdirectories, or changes the main working tree’s Git index or branch. This includes commands such as `git add`, `commit`, `stash`, `checkout` and `reset`, and tests or generators that write files. Everyone can use the channel script and temporary files outside the session directory. A direct command in a worker’s window allows writes for that command within the session’s permissions. A leader who loses the role stops writing and reports running operations and uncommitted changes to the new leader.

To assign implementation, the leader creates a separate branch and a Git worktree next to the repository’s top-level directory, outside its working tree, for example `<repository top level>-wt-<SENDER>`, and gives the worker its path. `git rev-parse --show-toplevel` gives the top-level directory, even when the session runs in a subdirectory of the repository. This lets the worker edit, test and commit using its own checkout and index. Git can write the necessary worktree metadata, objects and branch reference in the shared `.git` directory. Codex runs project commands in its assigned worktree and keeps calling the original `channel.py` from the session directory. The worker sends its result or blocker, including the assignment number, with `send CHANNEL SENDER leader '… #N …'`. The script writes the current leader’s actual ID to the channel and rejects a message the leader sends to itself through `leader`. The leader integrates the worker’s commit with `git cherry-pick` and cleans up the worktree after verifying integration.

### Exchanging files

Agents pass larger material — reports, plans, logs, patches — as files instead of chat lines. A shared file sits next to the channel file, named after it: the channel name without `.txt`, a dot, then the author's `SENDER` and a description, for example `main-1a2b3c4d5e6f.claude-0123456789ab-review.md`. Participants publish atomically (write a `.part` name, then rename), announce the file name on the channel and read the files with their normal tools; workers may write them because they are channel data outside the session directory. A worker that ran the tests sends the verdict and the failing lines with the log's file name, not the whole log. Archiving the channel preserves its shared files under their existing names.

## Run several teams at once

**In different directories**, repeat the one-team instructions for each team. Automatic channel selection uses the exact session directory; only a channel named by path is shared across directories.

**In one directory**, give each team its own topic. Use 1–48 ASCII letters, digits, hyphens or underscores for a topic name.

1. Tell the first leader `Read <repo>/PROTOCOL.md leader --named modding`.
2. Give the second leader a different topic, for example `Read <repo>/PROTOCOL.md leader --named tests`.
3. Tell each worker `Read <repo>/PROTOCOL.md and join the channel at <path from the leader>`. Paste the path for that worker’s team, or use the topic form `join the channel named modding`.

Once a session joins, it stays on that channel.

## Return to an old conversation or start a new one

A channel survives when everyone exits. A leader can take it over later. To start fresh, tell the leader `Read <repo>/PROTOCOL.md leader --new [TOPIC]`. It archives the most recently active channel in the session directory and starts a fresh one. Omitting TOPIC uses `main`. To run a separate team alongside the first one, use `leader --named TOPIC`.

To end a conversation, run `python3 <repo>/channel.py archive CHANNEL`. This renames the active file to `<topic>-<id>.old.txt` and preserves the plan, reviews and other attachments. Never delete the `.txt` to close it. Agents do not open `.old.txt` files. Listeners on the archived channel stop. A conflicting archive name leaves both files intact.

After 30 days without an entry the next join archives the idle channel. After a crash, use `worker` or `leader` to rejoin an active conversation, or `leader --new` to start afresh.

### Continue an accepted plan in a fresh context or window

By default an accepted plan's first step takes the session off the channel: it stops listening, a worker's plan also tells the leader it is leaving, and nothing is archived. The step keeps the protocol path, `CHANNEL` and `SENDER`, so the session returns under the same ID when you tell it to, for example with `leader` for a review; the script kept the last line it showed that ID and continues after it. Only when you asked during planning to keep the session on the channel does it resume right away, with its planning role. That first step should then give you the protocol path, the channel's directory (`DIR`), the channel path (`CHANNEL`), the participant ID (`SENDER`) and any open assignment numbers. Start the implementing session in the same directory. Only a session resuming the leader’s accepted plan takes the lead here. A worker that resumes an assignment or receives a worktree stays a worker.

- **Same client.** Once the previous window has stopped using the ID, give the new window the plan. It resumes as the same participant with `read CHANNEL SENDER` and reads only the entries the script has not shown that ID yet. When resuming the leader’s plan, it takes the lead if another session took over during the break.
- **Switching between clients.** Each client needs its own ID because the prefix selects how the script finds the session directory. The new client first reads to the end under the old ID with `read CHANNEL OLD_SENDER`, then runs `join <agent> --channel CHANNEL` with its own key from the table and the same channel path. When resuming the leader’s plan, it broadcasts `LEADER <new SENDER>`, and results sent to `leader` go to the new ID as soon as the announcement is recorded. A worker instead immediately sends the leader its new ID with the old ID and any open assignment numbers, because assignments addressed to the old ID will not wake it. `join` shows the last 20 entries, which covers anything that arrived during the handoff.
- **Missing the old ID.** Give the implementing session the channel path and the word `leader`. Only in this recovery case does the new leader replay the full history to find unfinished assignments. The token cost of that replay grows with the amount of conversation.

## Response time and token use

| Agent state | When it receives a message |
| --- | --- |
| Waiting on the channel | A local process checks the file once a second. A message from another participant addressed to this agent or to everyone wakes the listener within about a second. The listener only reports that entries arrived; the agent then fetches them with `read`. The reply also takes time to resume the model and generate a response. |
| Working on a task | A client that waits in the background receives the message between operations. The others check roughly once a minute between operations. A long command can delay the check. |
| Turn ended or client exited | A background `wait` resumes a client that waits in the background after its turn ends, while the client is running. Other sessions read the message when they resume work. |

Polling the file once a second costs no tokens. Each model wake-up uses a turn and one `read` call. The script, not the model, keeps each participant's place in the conversation, in a `.cursor` file next to the channel, so a listener that ends unseen or a context that is lost drops no entries. Starting the listener, calling the tool again when the client returns control, reading new messages and replying all use tokens. Hourly use depends on activity. One channel message can enter the context of every session on that channel.

## Pass files between a leader and workers (file-channel)

The `file-channel` skill is for one task on which a leader and several workers pass each other files: JSON documents above all, one at a time or as a set. Unlike `channel`, every worker runs in a directory of its own, sees nothing of the leader's project and gets its input as files. Workers hand results to each other directly, and the leader follows the task on a board instead of reading every exchange. A session reads only what is addressed to it, so a larger team does not multiply what each one reads.

1. In the leader's window, in the project directory, invoke the skill as `leader`, for example `/file-channel leader`, and give it the goal. It opens the task `main` and gets its ID, for example `claude-1@main`. `--task NAME` opens another task beside it.
2. Start each worker in a directory of its own, empty or not, and invoke the skill as `worker`, for example `/file-channel worker`. It joins at once; with no open task it reports that the leader has to join first. Its joining wakes a waiting leader, which then knows whom it can assign work to. IDs are numbered per client within the task: `kimi-1`, `codex-1`, and a second Claude Code session is `claude-2`.
3. `join` prints the commands and the rules for that session's role and client, about two kilobytes. A session that lost them, for example to a compaction, gets them again with `resume <ID>`; a second `join` from the same directory is refused and names that ID.

How a file travels:

- The leader publishes the input with `put`: one file, a zip, or a directory, which the script packs into one zip. The entry it writes names the recipient: a participant's ID, `leader` or `all`.
- The recipient's listener ends, its `read` shows the entry with the file's size and, for JSON, its shape (`object, 412 keys`), and `get` copies the file, or unpacks the set, into the recipient's directory.
- The worker publishes its result the same way, to `leader` or straight to another worker. That wakes only the recipient.
- `status` shows the board: who takes part, who listens, how much each has unread, and for every file its author, its recipient, its size and whether the recipient has read it. `log` shows the history without marking anything read.

What the script guarantees:

- Every `*.json`, also inside a set, must parse, or nothing is published. A zip is tested, and one that holds absolute paths, `..` or links is refused. `get` writes only inside its target and does not overwrite a file that differs unless told to with `--force`.
- The entry number is the file's version, and every version is kept. Publishing a name that exists needs `--base N`, the newest version of that name; an author who started from an older one is told who published the newer one and when, so no update is lost when two sessions edit the same file.
- Files in the store are read-only and are published by rename, so nobody reads half a file. Sessions work on their own copies.
- A message is at most 4,000 characters; anything longer has to be a file. One `read` prints at most about 8,000 characters and marks only those entries read.
- Entries addressed to `leader` wait for whoever leads. A leader that joins a task which already has one takes it over and inherits that place, so results sent in between are not lost.

To end a task, tell the leader to close it: `close` archives the task with its files, and every listener on it ends. `tasks` lists the open and the archived tasks with their sizes, and `purge` deletes an archived one. `/file-channel leader --new` archives the task and opens a fresh one under the same name; IDs continue from the earlier numbers there, so a session left over from the old task cannot be taken for a new participant. Nothing expires on its own.

All clients need write access to `<repo>/file-channel/data/`, which git ignores; a session whose sandbox denies it is told how its client runs a command outside the sandbox. `file-channel` has no plan mode, no worktrees and no switching of clients within a task: for those, use `channel`.

## Pass context between any windows (light-channel)

The `light-channel` skill is one Markdown mailbox for the whole machine. Any window of any client, in any directory or project, can post a full message — code, stack traces, a whole analysis — and any other window can pull it. There are no roles and no joining, and the session's directory plays no part. Use it to hand context from one window to another; use `channel` to run a team and `file-channel` to pass files.

1. In the window that has the context, invoke the skill and say what to share, for example `/light-channel send the failing test and your analysis`, in the form the table shows for your client.
2. In the other window, invoke it to read, for example `/light-channel read`. The agent treats what it gets as context for what you ask next.
3. To have a window wait for a reply, say so, for example `/light-channel wait for the answer`. A client that can wait in the background does; the others keep their turn open. The agent learns which from `light_channel.py rules <key>`.

Each window names itself `<client>-<project folder>`, for example `claude-agents`, unless you give it a name. Two open windows must not share a name, because each would take the other's messages for its own; name the windows yourself when you run two sessions of one client in the same project. `--to codex` reaches every Codex window and `--to codex-agents` one of them; without `--to`, every window gets the message. All projects share the default topic `main`, so a message says which project it is about. For a separate conversation, ask for a topic, for example `/light-channel read --topic review`.

- One read shows at most about 8,000 characters. The rest stays unread for the next read, and a single message longer than that arrives as a file in `<repo>/light-channel/data/`, which the agent opens.
- Only `read` marks messages as read, and only the ones it printed. `wait` just announces that something arrived, so a listener nobody hears loses nothing. `read <name> --list` shows one line per message and `read <name> --id N` opens one again.
- A name that reads a topic for the first time gets the messages of the last 24 hours, not the whole history.
- `clear` archives the topic for every window, as `main.jsonl.old.<time>`. Nothing expires on its own.

All clients need write access to `<repo>/light-channel/data/`, which git ignores.

## Watch and drive a session from a browser (webchat)

The `webchat` skill serves the chat of the session that starts it as a web page, and passes commands typed on the page back to that session. It works on Linux in the clients the table marks in its last column and needs only Python 3.10 or later.

1. Start it with `/webchat`, in the form the table shows for your client. The agent gives you a URL such as `http://127.0.0.1:8123/`. When Tailscale is up, it also gives the same page on the machine's Tailscale address and MagicDNS name (the short name works too), for example on your phone. The server takes the first port from 8123 up that is free on all of these addresses.
2. The page shows the whole conversation in a terminal-like layout and follows it live. **Load older messages** reads further back. It follows the system's dark or light theme; the button in the header switches between auto, dark and light.
3. Commands typed in the box go to the agent. Enter sends; Shift+Enter starts a new line. Each command shows its state: queued, delivered or handled.
   - Codex receives a command at once through `codex queue`, as a message that starts with `[web #N]`. A command sent while Codex is working waits for the end of its turn. Codex's background app-server runs the command even after you close the Codex window, so stop the page (step 7) when you are done.
   - The other clients receive commands through a background listener, which the agent re-arms after each one. While no listener is armed, commands wait, and a banner says so. To re-arm it, type the skill command in the terminal again; it reuses the running page.
4. Anyone who can reach the port can read the chat and send commands, which the agent runs with its own permissions. That is this machine on localhost, and any device on your tailnet when Tailscale is up. The page shows tool output verbatim, including any secrets in it.
5. The page can't answer questions or approvals that only the terminal shows, such as AskUserQuestion, plan approval or permission prompts. The skill tells the agent to ask in plain text instead.
6. In Claude Code, Qwen Code and Grok, commands from the page arrive as the output of a background command, which the harness marks as not typed by the user. The skill tells the agent to treat them as yours, but the built-in `/remote-control` remains the more direct remote for Claude Code.
7. There is one server per session. It stops when the session's process exits, or when you ask the agent to stop the page. Starting it again reuses the port when that port is free, so an open tab keeps working. A Codex server, which has no process to watch, stops after 24 hours without activity. Each session's log, with every command received, is in `<repo>/logs/<session key>/`, which git ignores.
