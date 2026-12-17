from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "channel.py"


def proc_start(pid):
    data = Path(f"/proc/{pid}/stat").read_bytes()
    return int(data[data.rindex(b")") + 2:].split()[19])


MISSING = "Channel is missing"
# Runs the CLI given after it, printing "locking" just before every flock call.
LAUNCHER = """
import fcntl, runpy, sys
flock = fcntl.flock
def notify_then_lock(fd, operation):
    print("locking", flush=True)
    return flock(fd, operation)
fcntl.flock = notify_then_lock
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class ChannelTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.script = self.directory / "channel.py"
        shutil.copyfile(SOURCE, self.script)
        shutil.copyfile(SOURCE.parent / "clients.py", self.directory / "clients.py")
        self.env = dict(os.environ)
        first = self.join("codex", "--new", "test")
        self.channel = Path(first["CHANNEL"])
        self.first = first["SENDER"]
        self.worker = self.join("codex", "--channel", self.channel)["SENDER"]

    def cli(self, *args, check=True, cwd=None):
        return subprocess.run([sys.executable, self.script, *map(str, args)],
                              cwd=cwd or self.directory, env=self.env, capture_output=True,
                              text=True, check=check, timeout=5)

    def join(self, agent, *args, cwd=None):
        lines = self.cli("join", agent, *args, cwd=cwd).stdout.splitlines()
        return dict(line.split("=", 1) for line in lines
                    if line.startswith(("CHANNEL=", "SENDER=", "DIR=", "LAST=")))

    def send(self, sender, recipient, message):
        self.cli("send", self.channel, sender, recipient, message)

    def records(self):
        return [line.split("\t") for line in self.channel.read_text().splitlines()[1:]]

    @contextmanager
    def hold_lock(self, path):
        with path.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def start_at_lock(self, *args):
        """Start the CLI and return once it reaches its first flock."""
        proc = subprocess.Popen([sys.executable, "-c", LAUNCHER, self.script, *map(str, args)],
                                cwd=self.directory, env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.reap, proc)
        self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
        self.assertEqual(proc.stdout.readline(), "locking\n")
        return proc

    @staticmethod
    def reap(proc):
        if proc.poll() is None:
            proc.kill()
        proc.communicate()

    def test_default_and_existing_recipient_forms(self):
        self.send(self.worker, "leader", "result #3")
        self.send(self.worker, self.first, "direct")
        self.send(self.first, "*", "broadcast")
        self.assertEqual([row[2:] for row in self.records()[-3:]],
                         [[self.first, "result #3"], [self.first, "direct"], ["*", "broadcast"]])

        before = self.channel.read_bytes()
        for invalid in ("codex-ffffffffffff", "Leader", "lider", "boss"):
            with self.subTest(invalid=invalid):
                result = self.cli("send", self.channel, self.worker, invalid, "invalid", check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.channel.read_bytes(), before)

    def test_leader_cannot_address_itself_by_alias(self):
        before = self.channel.read_bytes()
        result = self.cli("send", self.channel, self.first, "leader", "to myself", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("current leader", result.stderr)
        self.assertEqual(self.channel.read_bytes(), before)
        self.send(self.first, self.first, "explicit self")
        self.send(self.first, "*", "broadcast")
        self.assertEqual([row[2:] for row in self.records()[-2:]],
                         [[self.first, "explicit self"], ["*", "broadcast"]])

    def test_last_public_self_declaration_and_wait(self):
        self.send(self.worker, "*", f"LEADER {self.worker}")
        self.send(self.first, "*", f"LEADER {self.first}")
        self.send(self.worker, "*", f"LEADER {self.worker}")
        self.send(self.first, self.worker, f"LEADER {self.first}")
        self.send(self.first, "*", f"LEADER {self.worker}")
        self.send(self.first, "*", f"LEADER {self.first} later")
        self.send(self.first, "*", f"LIDER {self.first}")  # The legacy token no longer counts.
        # Put the valid declaration outside join's 20-line preview.
        with self.channel.open("a") as stream:
            for i in range(21):
                stream.write(f"time\t{self.first}\t{self.first}\tmessage {i}\n")
        last = len(self.records()) + 1
        self.send(self.first, "leader", "done #3")
        self.assertEqual(self.records()[-1][1:], [self.first, self.worker, "done #3"])
        self.assertEqual(self.cli("wait", self.channel, self.worker, last).stdout,
                         "NEW=1\nRun `read` to see the new entries.\n")
        reply = self.cli("read", self.channel, self.worker, last).stdout
        self.assertIn(f"\t{self.worker}\tdone #3\n", reply)
        self.assertTrue(reply.endswith(f"LAST={last + 1}\n"))

    def test_resolve_recipient_after_acquiring_lock(self):
        with self.hold_lock(self.channel):
            proc = self.start_at_lock("send", self.channel, self.first, "leader", "result")
            with self.channel.open("a") as stream:
                stream.write(f"time\t{self.worker}\t*\tLEADER {self.worker}\n")
        _, err = proc.communicate(timeout=5)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(self.records()[-1][2:], [self.worker, "result"])

    def test_send_to_deleted_or_replaced_channel_writes_nothing(self):
        # Changed while send waits for the lock: replaced by another file, or deleted externally.
        replacement = self.directory / "replacement.txt"
        shutil.copyfile(self.channel, replacement)
        before = self.channel.read_bytes()
        for change in (lambda: os.replace(replacement, self.channel), self.channel.unlink):
            with self.hold_lock(self.channel):
                proc = self.start_at_lock("send", self.channel, self.worker, "*", "late")
                change()
            _, err = proc.communicate(timeout=5)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(MISSING, err)
            if self.channel.exists():
                self.assertEqual(self.channel.read_bytes(), before)
        # Deleted before send, then with its empty workspace folder removed as well.
        for remove in (lambda: None, self.channel.parent.rmdir):
            remove()
            result = self.cli("send", self.channel, self.worker, "*", "late", check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(MISSING, result.stderr)
        self.assertFalse(self.channel.parent.exists())

    def test_wait_exits_when_channel_is_deleted(self):
        # While wait is blocked on the lock, as during expire(), and while it polls between reads.
        for held in (True, False):
            with self.subTest(held=held):
                channel = Path(self.join("codex", "--new")["CHANNEL"])
                last = len(channel.read_text().splitlines())
                with channel.open("rb") as lock:
                    if held:
                        fcntl.flock(lock, fcntl.LOCK_EX)
                    proc = self.start_at_lock("wait", channel, self.worker, last)
                    channel.unlink()
                _, err = proc.communicate(timeout=5)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(MISSING, err)

    def test_join_archives_idle_channels(self):
        now = time.time()
        recent_dir, joiner_dir = self.directory / "recent", self.directory / "joiner"
        recent_dir.mkdir()
        joiner_dir.mkdir()
        recent = Path(self.join("codex", "--leader", cwd=recent_dir)["CHANNEL"])
        for path, days in ((self.channel, 31), (recent, 29)):
            os.utime(path, (now - days * 86400,) * 2)
        created = Path(self.join("codex", "--leader", cwd=joiner_dir)["CHANNEL"])
        self.assertFalse(self.channel.exists())
        self.assertTrue(self.channel.with_suffix(".old.txt").exists())
        self.assertTrue(recent.exists())
        self.assertEqual(list(created.parent.iterdir()), [created])

    def test_join_removes_files_of_gone_channels(self):
        now = time.time()
        keeper_dir = self.directory / "keeper"
        keeper_dir.mkdir()
        kept = Path(self.join("codex", "--leader", cwd=keeper_dir)["CHANNEL"])
        kept_shared = kept.with_name(kept.stem + ".notes.md")
        kept_shared.write_text("shared\n")
        orphan_dir = self.directory / "orphan"
        orphan_dir.mkdir()
        orphan = Path(self.join("codex", "--leader", cwd=orphan_dir)["CHANNEL"])
        orphan.with_name(orphan.stem + ".notes.md").write_text("shared\n")
        orphan.unlink()  # Ended by hand, its shared files left behind.
        self.channel.with_name(self.channel.stem + ".report.md").write_text("shared\n")
        os.utime(self.channel, (now - 31 * 86400,) * 2)
        joiner_dir = self.directory / "joiner"
        joiner_dir.mkdir()
        self.join("codex", "--leader", cwd=joiner_dir)
        self.assertTrue(kept.exists())
        self.assertTrue(kept_shared.exists())
        self.assertTrue(self.channel.with_suffix(".old.txt").exists())
        self.assertTrue(self.channel.with_name(self.channel.stem + ".report.md").exists())
        self.assertFalse(orphan.parent.exists())

    def test_shared_files_are_not_channels(self):
        shared = self.channel.with_name(self.channel.stem + ".notes.txt")
        shared.write_text("not a channel\n")
        # Newer than the channel, yet join must not mistake it for one.
        joined = self.join("codex")
        self.assertEqual(Path(joined["CHANNEL"]), self.channel)
        # Old, yet expire() must not delete it while its channel lives.
        os.utime(shared, (time.time() - 31 * 86400,) * 2)
        self.join("codex", "--channel", self.channel)
        self.assertTrue(shared.exists())

    def test_named_join_waits_for_a_fresh_topic(self):
        # An old channel exists in this directory; a fresh topic must not land on it.
        worker = subprocess.Popen([sys.executable, self.script, "join", "codex", "--named", "fresh"],
                                  cwd=self.directory, env=self.env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.reap, worker)
        time.sleep(2)
        self.assertIsNone(worker.poll())  # Still waiting instead of joining the old channel.
        leader = self.join("codex", "--new", "fresh")
        out, err = worker.communicate(timeout=5)
        self.assertEqual(worker.returncode, 0, err)
        joined = dict(line.split("=", 1) for line in out.splitlines()
                      if line.startswith(("CHANNEL=", "SENDER=")))
        self.assertEqual(joined["CHANNEL"], leader["CHANNEL"])

    def test_named_join_picks_the_existing_topic(self):
        joined = self.join("codex", "--named", "test")  # setUp created this topic
        self.assertEqual(Path(joined["CHANNEL"]), self.channel)
        main = self.join("codex", "--new")  # The topic defaults to main, also for --named.
        again = self.join("codex", "--named")
        self.assertEqual(Path(again["CHANNEL"]), Path(main["CHANNEL"]))

    def test_named_join_matches_the_exact_topic(self):
        self.join("codex", "--leader", "--named", "test-x")  # Newer, and its name starts with test-.
        joined = self.join("codex", "--named", "test")
        self.assertEqual(Path(joined["CHANNEL"]), self.channel)

    def test_leader_takes_over_then_rotates_only_the_active_channel(self):
        leader = self.join("codex", "--leader")
        self.assertEqual(leader["CHANNEL"], str(self.channel))
        self.send(self.worker, "leader", "ready")
        self.assertEqual(self.records()[-1][2], leader["SENDER"])
        before = self.channel.read_bytes()
        plan = self.channel.with_suffix(".plan.md")
        plan.write_text("plan")
        replacement = Path(self.join("codex", "--leader", "--new", "fresh")["CHANNEL"])
        self.assertFalse(self.channel.exists())
        self.assertEqual(self.channel.with_suffix(".old.txt").read_bytes(), before)
        self.assertEqual(self.join("kimi", "--worker")["CHANNEL"], str(replacement))
        self.assertEqual(plan.read_text(), "plan")
        self.assertEqual(replacement.read_text().splitlines()[1].split("\t")[3], "JOIN")
        self.cli("archive", replacement)
        self.assertFalse(replacement.exists())
        self.assertEqual(len(list(replacement.parent.glob("*.old.txt"))), 2)
        self.assertIn(MISSING, self.cli("wait", replacement, leader["SENDER"], 0, check=False).stderr)

    def test_archive_collision_preserves_both_files_and_blocks_rotation(self):
        target = self.channel.with_suffix(".old.txt")
        target.write_text("previous archive")
        active = self.channel.read_bytes()
        for args in (("archive", self.channel), ("join", "codex", "--new")):
            result = self.cli(*args, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Archive already exists", result.stderr)
            self.assertEqual(target.read_text(), "previous archive")
            self.assertEqual(self.channel.read_bytes(), active)
            self.assertEqual(set(self.channel.parent.iterdir()), {self.channel, target})

    def test_worker_times_out_after_five_minutes_with_only_archives(self):
        self.cli("archive", self.channel)
        # Drive the real CLI with a virtual monotonic clock in the subprocess.
        launcher = """
import runpy, sys, time
elapsed = 0
def sleep(seconds):
    global elapsed
    assert 0 < seconds <= 1
    elapsed += seconds
time.sleep = sleep
time.monotonic = lambda: elapsed
sys.argv = sys.argv[1:]
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
finally:
    print(elapsed)
"""
        result = subprocess.run([sys.executable, "-c", launcher, self.script, "join", "codex", "--worker"],
                                cwd=self.directory, capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("within 5 minutes", result.stderr)
        self.assertEqual(float(result.stdout.strip()), 300)
        rejected = self.cli("join", "codex", "--worker", "--new", check=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(list(self.channel.parent.iterdir()), [self.channel.with_suffix(".old.txt")])

    def test_waiting_worker_joins_when_two_leaders_start(self):
        self.cli("archive", self.channel)
        worker = self.start_at_lock("join", "codex", "--worker")
        time.sleep(0.1)
        self.assertIsNone(worker.poll())
        other_leader = self.start_at_lock("join", "kimi", "--leader")
        first = self.join("codex", "--leader")
        expected = "CHANNEL=" + first["CHANNEL"]
        for proc in (worker, other_leader):
            out, err = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0, err)
            self.assertIn(expected + "\n", out)
        self.assertEqual(len(list(self.channel.parent.glob("*.txt"))), 2)  # one active, one archive

    def messages(self, output):
        return [row.split("\t")[-1] for row in output.splitlines() if "\t" in row]

    def test_read_continues_after_the_last_line_it_showed(self):
        folder = set(self.channel.parent.iterdir())
        last = len(self.records()) + 1
        self.assertEqual(self.cli("read", self.channel, self.worker).stdout, f"LAST={last}\n")
        self.assertEqual(set(self.channel.parent.iterdir()), folder)  # A join and an empty read store nothing.
        self.send(self.first, self.worker, "task #1")
        self.send(self.worker, "leader", "Taking #1")
        self.send(self.first, "*", "for everyone")
        shown = self.cli("read", self.channel, self.worker).stdout
        self.assertEqual(self.messages(shown), ["task #1", "Taking #1", "for everyone"])
        self.assertTrue(shown.endswith(f"LAST={last + 3}\n"))
        self.assertEqual(self.cli("read", self.channel, self.worker).stdout, f"LAST={last + 3}\n")
        place = self.channel.with_name(f"{self.channel.stem}.{self.worker}.cursor")
        self.assertEqual(place.read_text(), f"{last + 3}\n")
        # Every participant has its own place; the creator's starts at its own join.
        self.assertEqual(self.messages(self.cli("read", self.channel, self.first).stdout),
                         ["JOIN", "task #1", "Taking #1", "for everyone"])
        # A leader that takes over starts after its own JOIN and LEADER entries.
        leader = self.join("codex", "--leader")["SENDER"]
        self.send(self.worker, "leader", "result #1")
        self.assertEqual(self.messages(self.cli("read", self.channel, leader).stdout), ["result #1"])
        # A given line rewinds and becomes the new place.
        again = self.cli("read", self.channel, self.worker, last).stdout
        self.assertEqual(self.messages(again)[:3], ["task #1", "Taking #1", "for everyone"])
        self.assertEqual(self.messages(self.cli("read", self.channel, self.worker).stdout), [])
        # The place stays beside the archive, like a shared file.
        self.cli("archive", self.channel)
        self.assertTrue(place.exists())

    def test_read_shows_batches_of_thirty_and_says_how_many_remain(self):
        for number in range(35):
            self.send(self.first, "*", f"entry {number}")
        first = self.cli("read", self.channel, self.worker).stdout
        self.assertEqual(self.messages(first), [f"entry {number}" for number in range(30)])
        self.assertTrue(first.endswith("MORE=5\n"))
        rest = self.cli("read", self.channel, self.worker).stdout
        self.assertEqual(self.messages(rest), [f"entry {number}" for number in range(30, 35)])
        self.assertNotIn("MORE=", rest)
        unknown = self.cli("read", self.channel, "codex-ffffffffffff", check=False)
        self.assertNotEqual(unknown.returncode, 0)
        self.assertIn("has not joined this channel", unknown.stderr)

    def test_wait_announces_entries_and_only_read_consumes_them(self):
        def listen():
            proc = subprocess.Popen([sys.executable, self.script, "wait", self.channel, self.worker],
                                    cwd=self.directory, env=self.env, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)
            self.addCleanup(self.reap, proc)
            return proc

        listener = listen()
        self.send(self.worker, "*", "my own entry")
        self.send(self.first, self.first, "others' conversation")
        time.sleep(1.5)
        self.assertIsNone(listener.poll())  # Neither wakes the worker.
        self.send(self.first, self.worker, "for you")
        out, err = listener.communicate(timeout=5)
        self.assertEqual(out, "NEW=3\nRun `read` to see the new entries.\n", err)
        # Nobody saw that output: nothing is lost, the next listener reports the same entries.
        self.assertIn("NEW=3", self.cli("wait", self.channel, self.worker).stdout)
        self.assertEqual(self.messages(self.cli("read", self.channel, self.worker).stdout),
                         ["my own entry", "others' conversation", "for you"])
        # After the read there is nothing to announce.
        listener = listen()
        time.sleep(1.5)
        self.assertIsNone(listener.poll())

    def test_rules_cover_every_client_and_come_with_join(self):
        expected = {
            "claude": ("RULES for Claude Code:", "Bash with `run_in_background: true`", "Subagents: `Agent`"),
            "kimi": ("RULES for Kimi Code:", "Bash with `run_in_background: true`"),
            "qwen": ("RULES for Qwen Code:", "Bash with `run_in_background: true`"),
            "agy": ("RULES for Antigravity:", "`run_command` with `WaitMsBeforeAsync: 500`", "`invoke_subagent`",
                    "`BypassSandbox: true`"),
            "grok": ("RULES for Grok:", "`run_terminal_command` with `block_until_ms: 0`", "`spawn_subagent`"),
            "codex": ("RULES for Codex:", "long tool wait", "roughly once a minute", "worktree as `workdir`",
                      "outside the sandbox (escalated permissions)"),
            "vibe": ("RULES for Vibe:", "long tool wait", "roughly once a minute"),
        }
        before = (set(self.channel.parent.iterdir()), self.channel.read_bytes())
        for agent, phrases in expected.items():
            text = self.cli("rules", agent).stdout
            for phrase in phrases:
                self.assertIn(phrase, text, agent)
            self.assertIn("To stop listening", text)
        self.assertEqual((set(self.channel.parent.iterdir()), self.channel.read_bytes()), before)
        self.assertTrue(self.cli("join", "kimi", "--channel", self.channel).stdout
                        .endswith(self.cli("rules", "kimi").stdout))
        # An unknown name lists the valid ones, and those are all PROTOCOL.md needs to say about clients.
        unknown = self.cli("join", "antigravity", "--channel", self.channel, check=False)
        self.assertNotEqual(unknown.returncode, 0)
        listed = dict(pair.rstrip(".)").split(" (", 1) for pair in
                      unknown.stderr.split("Use one of: ")[1].strip().split(", "))
        self.assertEqual(set(listed), set(expected))
        protocol = (SOURCE.parent / "PROTOCOL.md").read_text()
        for name in (*listed.values(), "run_in_background", "WaitMsBeforeAsync", "block_until_ms", "BypassSandbox"):
            self.assertNotIn(name, protocol)

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_denied_write_names_the_way_out_of_the_sandbox(self):
        sender = self.join("agy", "--channel", self.channel)["SENDER"]
        self.send(self.first, sender, "task")
        folder = self.channel.parent
        folder.chmod(0o555)
        self.addCleanup(folder.chmod, 0o755)
        for args in (("read", self.channel, sender), ("join", "agy", "--new")):
            result = self.cli(*args, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("outside the sandbox (`BypassSandbox: true`)", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        # A client whose row names no way out gets the plain advice.
        folder.chmod(0o755)
        plain = self.join("vibe", "--channel", self.channel)["SENDER"]
        self.send(self.first, plain, "task")
        folder.chmod(0o555)
        result = self.cli("read", self.channel, plain, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside the sandbox.", result.stderr)

    def test_missing_client_table_is_reported_with_its_path(self):
        (self.directory / "clients.py").unlink()
        result = self.cli("rules", "claude", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"Missing {self.directory.resolve() / 'clients.py'}", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_cwd_clients_use_cwd_as_session_dir(self):
        for agent in ("kimi", "vibe", "agy"):
            with self.subTest(agent=agent):
                sender = self.join(agent, "--channel", self.channel)["SENDER"]
                self.assertTrue(sender.startswith(f"{agent}-"))
                self.send(sender, "leader", f"{agent} result")
                self.send(self.first, sender, f"{agent} reply")
                read = self.cli("read", self.channel, sender).stdout
                self.assertIn(f"{agent} result", read)
                self.assertIn(f"{agent} reply", read)
                elsewhere = self.directory / f"elsewhere-{agent}"
                elsewhere.mkdir()
                read = self.cli("read", self.channel, sender, 0, cwd=elsewhere).stdout
                self.assertIn(f"{agent} reply", read)

    def test_join_channel_of_another_session_directory(self):
        elsewhere = self.directory / "elsewhere"
        elsewhere.mkdir()
        joined = self.join("codex", "--channel", self.channel, cwd=elsewhere)
        self.assertEqual(Path(joined["CHANNEL"]), self.channel)
        self.assertEqual(joined["DIR"], str(self.directory))  # The channel's project, not the caller's.
        self.cli("send", self.channel, joined["SENDER"], "leader", "from elsewhere", cwd=elsewhere)
        self.assertEqual(self.records()[-1][1:], [joined["SENDER"], self.first, "from elsewhere"])
        self.send(self.first, joined["SENDER"], "reply")
        self.assertIn("NEW=2", self.cli("wait", self.channel, joined["SENDER"], cwd=elsewhere).stdout)
        reply = self.cli("read", self.channel, joined["SENDER"], cwd=elsewhere).stdout
        self.assertIn(f"\t{joined['SENDER']}\treply\n", reply)
        # Without --channel, a join still picks only its own session directory's channels.
        own = self.join("codex", "--leader", cwd=elsewhere)
        self.assertNotEqual(Path(own["CHANNEL"]), self.channel)
        self.assertEqual(own["DIR"], str(elsewhere))

    def test_channel_argument_must_name_a_channel(self):
        shared = self.channel.with_name(self.channel.stem + ".notes.txt")
        shared.write_text("not a channel\n")
        draft = self.channel.with_name(self.channel.name + ".part")
        draft.write_text("draft\n")
        outside = self.directory / self.channel.name
        shutil.copyfile(self.channel, outside)
        archived = self.channel.with_suffix(".old.txt")
        archived.write_text("archive\n")
        for path in (shared, draft, outside, archived):
            with self.subTest(path=path.name):
                before = path.read_bytes()
                for args in (("join", "codex", "--channel", path), ("send", path, self.worker, "*", "x"),
                             ("read", path, self.worker, 0)):
                    result = self.cli(*args, check=False)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("Expected the CHANNEL path", result.stderr)
                self.assertEqual(path.read_bytes(), before)

    @unittest.skipUnless(Path("/proc/self/cwd").exists(), "Claude session lookup requires Linux")
    def test_claude_joins_channel_of_another_session_directory(self):
        elsewhere = self.directory / "claude-elsewhere"
        elsewhere.mkdir()
        # A live process whose startup directory is not the channel's.
        with subprocess.Popen([sys.executable, "-c", "input()"], cwd=elsewhere,
                              stdin=subprocess.PIPE) as claude:
            try:
                self.env["CLAUDE_PID"] = str(claude.pid)
                joined = self.join("claude", "--channel", self.channel)
                self.assertEqual(joined["DIR"], str(self.directory))
                self.cli("send", self.channel, joined["SENDER"], "*", "hello")
                read = self.cli("read", self.channel, joined["SENDER"], int(joined["LAST"])).stdout
                self.assertIn(f"\t{joined['SENDER']}\t*\thello\n", read)
            finally:
                claude.terminate()

    @unittest.skipUnless(Path("/proc/self/cwd").exists(), "Qwen session lookup requires Linux")
    def test_qwen_joins_channel_of_another_session_directory(self):
        elsewhere = self.directory / "qwen-elsewhere"
        elsewhere.mkdir()
        # A live process whose startup directory is not the channel's.
        with subprocess.Popen([sys.executable, "-c", "input()"], cwd=elsewhere,
                              stdin=subprocess.PIPE) as qwen:
            try:
                self.env["QWEN_PID"] = str(qwen.pid)
                joined = self.join("qwen", "--channel", self.channel)
                self.assertTrue(joined["SENDER"].startswith("qwen-"))
                self.assertEqual(joined["DIR"], str(self.directory))
                self.cli("send", self.channel, joined["SENDER"], "*", "hello")
                read = self.cli("read", self.channel, joined["SENDER"], int(joined["LAST"])).stdout
                self.assertIn(f"\t{joined['SENDER']}\t*\thello\n", read)
            finally:
                qwen.terminate()

    @unittest.skipUnless(Path("/proc/self/cwd").exists(), "Grok session lookup requires Linux")
    def test_grok_uses_the_registry_cwd_not_the_shell_cwd(self):
        home = self.directory / "grok-home"
        home.mkdir()
        elsewhere = self.directory / "elsewhere"
        elsewhere.mkdir()
        self.env["GROK_HOME"] = str(home)
        self.env.pop("GROK_SESSION_ID", None)
        (home / "active_sessions.json").write_text(json.dumps([{
            "session_id": "11111111-2222-3333-4444-555555555555",
            "pid": os.getpid(), "pid_start": proc_start(os.getpid()), "cwd": str(self.directory),
        }]))
        # The shell is elsewhere; the registry cwd is the channel's directory, so the leader takes that channel.
        joined = self.join("grok", "--leader", cwd=elsewhere)
        self.assertTrue(joined["SENDER"].startswith("grok-"))
        self.assertEqual(joined["CHANNEL"], str(self.channel))
        self.assertEqual(joined["DIR"], str(self.directory))

        # GROK_SESSION_ID selects that live row even when the process is not an ancestor.
        with subprocess.Popen([sys.executable, "-c", "input()"], cwd=elsewhere, stdin=subprocess.PIPE) as other:
            try:
                chosen = self.directory / "chosen"
                chosen.mkdir()
                (home / "active_sessions.json").write_text(json.dumps([
                    {"session_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "pid": os.getpid(),
                     "pid_start": proc_start(os.getpid()), "cwd": str(elsewhere)},
                    {"session_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "pid": other.pid,
                     "pid_start": proc_start(other.pid), "cwd": str(chosen)},
                ]))
                self.env["GROK_SESSION_ID"] = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
                picked = self.join("grok", "--leader", cwd=elsewhere)
                self.assertEqual(picked["DIR"], str(chosen))
                self.assertNotEqual(picked["CHANNEL"], str(self.channel))
            finally:
                other.terminate()
                self.env.pop("GROK_SESSION_ID", None)

    @unittest.skipUnless(Path("/proc/self/cwd").exists(), "Grok session lookup requires Linux")
    def test_grok_rejects_a_stale_pid_a_missing_registry_and_disagreeing_directories(self):
        home = self.directory / "grok-home"
        home.mkdir()
        self.env["GROK_HOME"] = str(home)
        self.env.pop("GROK_SESSION_ID", None)
        missing = self.cli("join", "grok", "--channel", self.channel, check=False)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("active_sessions.json", missing.stderr)

        (home / "active_sessions.json").write_text(json.dumps([{
            "session_id": "11111111-2222-3333-4444-555555555555",
            "pid": os.getpid(), "pid_start": proc_start(os.getpid()) + 1, "cwd": str(self.directory),
        }]))
        stale = self.cli("join", "grok", "--channel", self.channel, check=False)
        self.assertNotEqual(stale.returncode, 0)
        self.assertIn("active_sessions.json", stale.stderr)

        (home / "active_sessions.json").write_text(json.dumps([
            {"session_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "pid": os.getpid(),
             "pid_start": proc_start(os.getpid()), "cwd": str(self.directory)},
            {"session_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "pid": os.getpid(),
             "pid_start": proc_start(os.getpid()), "cwd": str(self.directory / "other")},
        ]))
        conflict = self.cli("join", "grok", "--channel", self.channel, check=False)
        self.assertNotEqual(conflict.returncode, 0)
        self.assertIn("GROK_SESSION_ID", conflict.stderr)

    @unittest.skipUnless(Path("/proc/self/cwd").exists(), "Claude session lookup requires Linux")
    def test_switch_client_reads_on_as_the_old_id_then_joins(self):
        self.send(self.first, self.worker, "before the switch")
        # Give the Claude CLI a live process whose startup directory is the workspace.
        with subprocess.Popen([sys.executable, "-c", "input()"], cwd=self.directory,
                              stdin=subprocess.PIPE) as claude:
            try:
                self.env["CLAUDE_PID"] = str(claude.pid)
                # The new client first reads to the end under the old ID, whose place the script kept.
                caught_up = self.cli("read", self.channel, self.worker).stdout
                self.assertEqual(self.messages(caught_up), ["before the switch"])
                self.assertNotIn("MORE=", caught_up)
                new_id = self.join("claude", "--channel", self.channel)["SENDER"]
                self.assertTrue(new_id.startswith("claude-"))
                self.send(new_id, "*", f"LEADER {new_id}")
                self.send(self.first, "leader", "after takeover")
                recovered = self.cli("read", self.channel, new_id).stdout
                self.assertEqual(self.messages(recovered), ["after takeover"])
                self.assertIn(f"\t{new_id}\tafter takeover\n", recovered)
            finally:
                claude.terminate()
