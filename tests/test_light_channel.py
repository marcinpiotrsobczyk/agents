from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "light-channel" / "light_channel.py"
INLINE_LIMIT = 8000


class LightChannelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "data"
        self.ws = self.base / "project"
        self.ws.mkdir()
        self.env = {**os.environ, "LIGHT_CHANNEL_ROOT": str(self.root)}

    def run_cli(self, *args, stdin=None, check=True, cwd=None, script=SCRIPT, env=None):
        res = subprocess.run(
            [sys.executable, str(script), *args],
            cwd=cwd or self.ws,
            env=env or self.env,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if check:
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return res

    def out(self, *args, **kwargs):
        return self.run_cli(*args, **kwargs).stdout

    def stored(self, topic="main"):
        return [json.loads(line) for line in (self.root / f"{topic}.jsonl").read_text().splitlines()]

    def test_multiline_markdown_preserved_and_only_read_marks_it_read(self):
        payload = "Here is the traceback:\n\n```python\ndef foo():\n\treturn 1 / 0\n```\n\nWhy does it fail?"
        self.assertIn("Sent #1 to main", self.out("send", "claude-a", stdin=payload))

        # Sender does not see their own message on read.
        self.assertIn("No unread messages", self.out("read", "claude-a"))

        # Peek does not advance cursor.
        peek = self.out("read", "agy-a", "--peek")
        self.assertIn("def foo():\n\treturn 1 / 0", peek)
        self.assertIn("from `claude-a` -> `*`", peek)

        # Real read returns full markdown and advances cursor.
        self.assertIn(payload, self.out("read", "agy-a"))
        self.assertIn("No unread messages", self.out("read", "agy-a"))

        # The message stays reachable: one line in the list, in full by number.
        listed = self.out("read", "agy-a", "--list")
        self.assertIn("#1 ", listed)
        self.assertIn("claude-a -> *", listed)
        self.assertNotIn("def foo", listed)
        self.assertIn(payload, self.out("read", "agy-a", "--id", "1"))
        self.assertIn("No unread messages", self.out("read", "agy-a"))
        missing = self.run_cli("read", "agy-a", "--id", "7", check=False)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("no message #7", missing.stderr)

    def test_one_mailbox_whatever_the_directory(self):
        sub, other = self.ws / "sub", self.base / "other-project"
        sub.mkdir()
        other.mkdir()
        self.run_cli("send", "claude-a", "from the project root")
        self.assertIn("from the project root", self.out("read", "codex-a", cwd=sub))
        self.assertIn("from the project root", self.out("read", "grok-b", cwd=other))
        self.assertEqual({path.name for path in self.root.iterdir()},
                         {"main.jsonl", "main.cursors.json", "main.lock"})

    def test_default_mailbox_sits_next_to_the_real_script(self):
        # As installed: every client reaches the same script through its own symlink.
        real = self.base / "install" / "light-channel"
        real.mkdir(parents=True)
        shutil.copyfile(SCRIPT, real / "light_channel.py")
        shutil.copyfile(SCRIPT.parents[1] / "clients.py", self.base / "install" / "clients.py")
        links = []
        for client in ("claude", "codex"):
            skills = self.base / client / "skills"
            skills.mkdir(parents=True)
            (skills / "light-channel").symlink_to(real, target_is_directory=True)
            links.append(skills / "light-channel" / "light_channel.py")
        env = {key: value for key, value in os.environ.items() if key != "LIGHT_CHANNEL_ROOT"}
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        self.run_cli("send", "claude-a", "through the claude link", script=links[0], env=env)
        read = self.out("read", "codex-b", script=links[1], env=env, cwd=elsewhere)
        self.assertIn("through the claude link", read)
        self.assertTrue((real / "data" / "main.jsonl").is_file())
        self.assertFalse((self.ws / "data").exists())
        self.assertFalse((elsewhere / "data").exists())
        # The client table is found the same way, and only `rules` needs it.
        self.assertIn("RULES for Codex:", self.out("rules", "codex", script=links[1], env=env))
        (self.base / "install" / "clients.py").unlink()
        missing = self.run_cli("rules", "codex", script=links[1], env=env, check=False)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn(f"Missing {self.base / 'install' / 'clients.py'}", missing.stderr)
        self.assertNotIn("Traceback", missing.stderr)
        self.run_cli("send", "claude-a", "no table needed", script=links[0], env=env)
        self.assertIn("no table needed", self.out("read", "codex-b", script=links[1], env=env))

    def test_rules_name_the_window_and_say_how_this_client_waits(self):
        expected = {
            "claude": ("RULES for Claude Code:", "in the background (Bash with `run_in_background: true`)"),
            "kimi": ("RULES for Kimi Code:", "in the background (Bash with `run_in_background: true`)"),
            "qwen": ("RULES for Qwen Code:", "in the background (Bash with `run_in_background: true`)"),
            "grok": ("RULES for Grok:", "`run_terminal_command` with `block_until_ms: 0`"),
            "agy": ("RULES for Antigravity:", "`run_command` with `WaitMsBeforeAsync: 500`",
                    "outside the sandbox (`BypassSandbox: true`)"),
            "codex": ("RULES for Codex:", "in the foreground", "outside the sandbox (escalated permissions)"),
            "vibe": ("RULES for Vibe:", "in the foreground"),
        }
        for client, phrases in expected.items():
            text = self.out("rules", client)
            self.assertEqual(text.splitlines()[0], f"NAME={client}-project")
            for phrase in phrases:
                self.assertIn(phrase, text, client)
            self.assertEqual("sandbox" in text, client in ("agy", "codex"), client)
            self.assertEqual("in the background" in text, client not in ("codex", "vibe"), client)
        self.assertFalse(self.root.exists())
        odd = self.base / "my project (v2)"
        odd.mkdir()
        self.assertEqual(self.out("rules", "claude", cwd=odd).splitlines()[0], "NAME=claude-my-project--v2-")
        unknown = self.run_cli("rules", "gemini", check=False)
        self.assertNotEqual(unknown.returncode, 0)
        self.assertIn("Use one of: claude (Claude Code), codex (Codex)", unknown.stderr)
        skill = (SCRIPT.parent / "SKILL.md").read_text()
        self.assertIn("light_channel.py rules <client>", skill)

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_denied_write_names_the_way_out_of_the_sandbox(self):
        self.run_cli("send", "claude-a", "hello")
        self.root.chmod(0o555)
        self.addCleanup(self.root.chmod, 0o755)
        for name, advice in (("agy-b", "outside the sandbox (`BypassSandbox: true`)."),
                             ("codex-b", "outside the sandbox (escalated permissions)."),
                             ("kimi-b", "outside the sandbox."), ("reviewer", "outside the sandbox.")):
            denied = self.run_cli("read", name, check=False)
            self.assertNotEqual(denied.returncode, 0)
            self.assertIn(f"cannot write the mailbox in {self.root}", denied.stderr)
            self.assertIn(f"run light_channel.py calls {advice}", denied.stderr)
            self.assertNotIn("Traceback", denied.stderr)

    def test_recipients_topics_and_unknown_names(self):
        self.run_cli("send", "agy-a", "--to", "codex-a", "Only for codex-a")
        self.run_cli("send", "agy-a", "--to", "claude", "For every claude window")
        self.run_cli("send", "agy-a", "--topic", "review", "In review topic")

        self.assertIn("No unread messages", self.out("read", "codex-b"))
        self.assertIn("Only for codex-a", self.out("read", "codex-a"))
        for name in ("claude", "claude-a", "claude-b"):
            self.assertIn("For every claude window", self.out("read", name))
        self.assertIn("No unread messages", self.out("read", "claudette"))
        # A name with a dash is one window, not a prefix: a worktree's window must not get its neighbour's mail.
        self.assertIn("No unread messages", self.out("read", "codex-a-wt-roles"))
        self.assertIn("In review topic", self.out("read", "claude-a", "--topic", "review"))

        # A name nobody used is most likely a typo: the message is kept, and the sender is told.
        typo = self.out("send", "agy-a", "--to", "codx-a", "lost?")
        self.assertIn("no window named `codx-a`", typo)
        self.assertIn("claude-a, claude-b, claudette, codex-a, codex-a-wt-roles, codex-b", typo)
        self.assertNotIn("Note:", self.out("send", "agy-a", "--to", "codex", "known client"))
        self.assertNotIn("Note:", self.out("send", "agy-a", "--to", "codex-b", "known window"))

        before = self.stored()
        for args in (("send", "agy-a", "--to", "agy-a", "to myself"), ("send", "agy-a", "   "),
                     ("send", "bad name", "x"), ("send", "agy-a", "--to", "a.b", "x")):
            result = self.run_cli(*args, check=False)
            self.assertNotEqual(result.returncode, 0, args)
        self.assertEqual(self.stored(), before)

    def test_new_name_gets_what_was_just_shared_but_not_the_old_history(self):
        self.root.mkdir()
        old = (datetime.now(timezone.utc) - timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with (self.root / "main.jsonl").open("w") as stream:
            for number in (1, 2, 3):
                stream.write(json.dumps({"id": number, "ts": old, "sender": "claude-a", "to": "*",
                                         "body": f"ancient {number}"}) + "\n")
        (self.root / "main.cursors.json").write_text(json.dumps({"kimi-a": 2}))
        self.run_cli("send", "claude-a", "just shared")

        first = self.out("read", "codex-new")
        self.assertIn("just shared", first)
        self.assertNotIn("ancient", first)
        self.assertIn("3 older messages are not shown", first)
        self.assertIn("No unread messages", self.out("read", "codex-new"))
        self.assertIn("ancient 2", self.out("read", "codex-new", "--list"))
        self.assertIn("ancient 2", self.out("read", "codex-new", "--id", "2"))

        # A name that read here before continues from its own place, however old.
        resumed = self.out("read", "kimi-a")
        self.assertNotIn("ancient 2", resumed)
        self.assertIn("ancient 3", resumed)
        self.assertIn("just shared", resumed)
        self.assertNotIn("older messages", resumed)

    def test_read_is_capped_and_marks_only_what_it_printed(self):
        bodies = [f"message {number}\n" + "x" * 3000 for number in range(1, 6)]
        for body in bodies:
            self.run_cli("send", "claude-a", stdin=body)

        seen, rounds = "", 0
        while True:
            output = self.out("read", "codex-a")
            if "No unread messages" in output:
                break
            self.assertLess(len(output), INLINE_LIMIT + 1000)
            seen += output
            rounds += 1
            more = "more unread: run `read` again." in output
            self.assertEqual(more, rounds < 3, output[-80:])
        self.assertEqual(rounds, 3)
        for body in bodies:
            self.assertEqual(seen.count(body), 1)
        self.assertIn("3 more unread", seen)
        self.assertIn("1 more unread", seen)
        self.assertEqual(json.loads((self.root / "main.cursors.json").read_text())["codex-a"], 5)

    def test_long_message_arrives_as_a_file(self):
        body = "# Report\n\n" + "\n".join(f"line {number} " + "y" * 60 for number in range(400))
        self.assertGreater(len(body), INLINE_LIMIT)
        self.run_cli("send", "claude-a", stdin=body)
        self.run_cli("send", "claude-a", "short one after it")

        output = self.out("read", "codex-a")
        self.assertLess(len(output), 1000)
        self.assertIn(f"This message has {len(body)} characters", output)
        self.assertIn("short one after it", output)
        path = self.root / "main.1.md"
        self.assertIn(str(path), output)
        self.assertEqual(path.read_text(), body + "\n")
        self.assertIn("No unread messages", self.out("read", "codex-a"))

        path.unlink()
        self.assertIn(str(path), self.out("read", "codex-a", "--id", "1"))
        self.assertEqual(path.read_text(), body + "\n")
        self.run_cli("clear")
        self.assertFalse(path.exists())
        self.assertIn(body, next(self.root.glob("main.jsonl.old.*")).read_text().replace("\\n", "\n"))

    def test_wait_announces_a_message_without_consuming_it(self):
        waiting = subprocess.Popen([sys.executable, str(SCRIPT), "wait", "agy-a"], cwd=self.ws, env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(waiting.kill)
        guard = self.root / "main.agy-a.wait"
        deadline = time.monotonic() + 5
        while not (guard.exists() and guard.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.05)

        # Two windows must not share a name: the second listener is refused.
        second = self.run_cli("wait", "agy-a", "--timeout", "1", check=False)
        self.assertNotEqual(second.returncode, 0)
        self.assertIn(f"process {waiting.pid} already waits as `agy-a`", second.stderr)

        self.run_cli("send", "claude-a", "--to", "codex-a", "not for agy")
        time.sleep(0.7)
        self.assertIsNone(waiting.poll())
        self.run_cli("send", "claude-a", "Wake up agy!")
        stdout, stderr = waiting.communicate(timeout=5)
        self.assertEqual(waiting.returncode, 0, stderr)
        self.assertIn("1 unread in main for agy-a: run `read agy-a` now.", stdout)
        self.assertNotIn("Wake up agy!", stdout)

        # Nobody saw that output? Nothing is lost: a later wait rings again and read still delivers.
        self.assertIn("1 unread", self.out("wait", "agy-a", "--timeout", "5"))
        self.assertIn("Wake up agy!", self.out("read", "agy-a"))
        self.assertIn("No unread messages", self.out("read", "agy-a"))

        idle = self.run_cli("wait", "agy-a", "--timeout", "1", check=False)
        self.assertEqual(idle.returncode, 1)
        self.assertIn("No message for agy-a in main within 1 s.", idle.stderr)

    def test_clear_archives_topic_and_never_overwrites_an_archive(self):
        # Four rounds within one second: at least two of them share a timestamp.
        for number in range(4):
            self.run_cli("send", "claude-a", f"generation {number}")
            self.assertIn("Archived main", self.out("clear"))
        self.assertIn("Nothing to archive", self.out("clear"))
        archives = sorted(self.root.glob("main.jsonl.old.*"))
        self.assertEqual(len(archives), 4)
        self.assertEqual(sorted(json.loads(path.read_text())["body"] for path in archives),
                         [f"generation {number}" for number in range(4)])
        self.assertIn("No unread messages", self.out("read", "agy-a"))

    def test_line_cut_by_a_crashed_writer_costs_only_itself(self):
        self.run_cli("send", "claude-a", "before the crash")
        with (self.root / "main.jsonl").open("a") as stream:
            stream.write('{"id": 2, "ts": "2026-01-01T00:00:00Z", "sen')
        self.assertIn("Sent #2", self.out("send", "claude-a", "after the crash"))
        output = self.out("read", "agy-a")
        self.assertIn("before the crash", output)
        self.assertIn("after the crash", output)
        self.assertEqual([entry["id"] for entry in map(json.loads, (self.root / "main.jsonl").read_text()
                                                       .splitlines()[::2])], [1, 2])


if __name__ == "__main__":
    unittest.main()
