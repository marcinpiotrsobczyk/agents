# How to use the shared channel for Claude Code and Codex

[Polska instrukcja](INSTRUKCJA.md)

In the examples, replace `<repo>` with the path to the shared clone containing `channel.py` and [PROTOCOL.md](PROTOCOL.md). Both clients need write access to `<repo>/channels/`. The Claude Code integration uses Linux to find the directory where the session started.

## Start one team

1. Open Claude Code or Codex sessions in the same project directory. The session directory is where you launched `claude` or `codex`. A project and its subdirectories have separate channels.
2. In the future leader’s window, enter `Read <repo>/PROTOCOL.md and create a new channel`. Wait for its participant ID and the full path to the channel file. The first session to join a new channel becomes its leader.
3. In each other window, enter `Read <repo>/PROTOCOL.md and join the channel at <path from the leader>`.
4. Give the leader your goal. It can assign tasks to the other participants. Each session can also use its own subagents if the client supports them. A command you give in a session’s window takes priority over a channel assignment.

To choose a leader regardless of join order, tell that session `Read <repo>/PROTOCOL.md leader`. A session joining later in plan mode takes over even from a leader you chose with `leader`. Start the other sessions in normal mode to keep your choice. To restore it after a planner joins, say `leader` again in the chosen session’s window. It keeps its participant ID.

You can read the conversation in the file the leader named. All participants see all messages, including messages addressed to one person. To share something from a private window, tell the agent, for example, `Tell everyone on the channel that the tests passed`.

On its own, `Read <repo>/PROTOCOL.md` joins the most recently modified open channel for the session directory, or creates the first one.

## Run several teams at once

**In different directories**, repeat the one-team instructions for each team. Channel selection uses the exact session directory.

**In one directory**, give each team its own topic. Use 1–48 ASCII letters, digits, hyphens or underscores for a topic name.

1. Tell the first leader `Read <repo>/PROTOCOL.md and create a new channel named modding`.
2. Give the second leader a different topic, for example `Read <repo>/PROTOCOL.md and create a new channel named tests`.
3. Tell each worker `Read <repo>/PROTOCOL.md and join the channel at <path from the leader>`. Paste the path for that worker’s team.

Once a session joins, it stays on that channel.

## Close a channel or return to an old conversation

Tell any participant `Close the channel`. New assignments stop, and agents notice the closure the next time they check. The conversation moves to `closed/`. Once seven days have passed, the next join from the same session directory deletes the archived file.

An open channel survives even if everyone exits. You can join it again later. If the old leader is gone, tell another session `Take over as leader of this channel`.

To close a channel after all sessions have exited, list open channels from a terminal in `<repo>`:

```sh
find channels -mindepth 2 -maxdepth 2 -type f -name '*.txt'
```

Use the path you chose in the following command.

```sh
python3 channel.py close 'channels/<workspace>/<channel>.txt'
```

## Recover after a crash or power loss

Old channels stay open. To start over, close them or follow the one-team instructions to create a new channel and have everyone join it by path. A plain `Read <repo>/PROTOCOL.md` while an old channel is still open can take you back to it and its previous leader.

## Response time and token use

| Agent state | When it receives a message |
| --- | --- |
| Waiting on the channel | A local process checks the file once a second. A message from another participant addressed to this agent or to everyone wakes the listener within about a second. The reply also takes time to resume the model and generate a response. |
| Working on a task | With a background `wait` running, Claude Code receives the message between operations. Codex checks roughly once a minute between operations. A long command can delay the check. |
| Turn ended or client exited | A background `wait` can resume Claude Code after its turn ends while the client is running. Other sessions read the message when they resume work. |

Polling the file once a second costs no tokens. Each model wake-up uses a turn. Starting the listener, calling the tool again when the client returns control, reading new messages and replying all use tokens. Hourly use depends on activity. One channel message can enter the context of every session on that channel.
