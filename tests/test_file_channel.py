import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile


REPO = Path(__file__).resolve().parents[1]
SKILL = REPO / "file-channel"
SCRIPT = SKILL / "file_channel.py"


class FileChannelTests(unittest.TestCase):
    """The real script with its store in a temporary directory; every participant has a directory of its own."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "store"
        self.env = {**os.environ, "FILE_CHANNEL_ROOT": str(self.root)}
        self.addCleanup(self.stop_waits)
        self.waits = []

    def stop_waits(self):
        for process in self.waits:
            if process.poll() is None:
                process.kill()
            process.communicate()

    def place(self, name):
        path = self.base / name
        path.mkdir(exist_ok=True)
        return path

    def run_cli(self, *args, cwd=None, stdin=None, check=True, script=SCRIPT, env=None):
        result = subprocess.run([sys.executable, str(script), *map(str, args)], cwd=cwd or self.base,
                                env=env or self.env, input=stdin, capture_output=True, text=True, timeout=20)
        if check:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def out(self, *args, **kwargs):
        return self.run_cli(*args, **kwargs).stdout

    def refused(self, *args, **kwargs):
        result = self.run_cli(*args, check=False, **kwargs)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result.stderr

    def join(self, client, role, where, *args):
        return self.out("join", client, role, *args, cwd=self.place(where)).splitlines()[0].split("=", 1)[1]

    def team(self):
        self.lead = self.join("claude", "leader", "lead")
        self.kimi = self.join("kimi", "worker", "w1")
        self.codex = self.join("codex", "worker", "w2")

    def start_wait(self, me, *args):
        process = subprocess.Popen([sys.executable, str(SCRIPT), "wait", me, *args], cwd=self.base, env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.waits.append(process)
        deadline = time.time() + 5
        while f"{me.split('@')[0]}  " not in self.listening() and time.time() < deadline:
            self.assertIsNone(process.poll(), "wait ended early")
            time.sleep(0.05)
        return process

    def listening(self):
        return "\n".join(row for row in self.out("status", "main").splitlines() if "  listening  " in row)

    def read_all(self, me):
        """Everything unread for me, and how many reads it took."""
        text, rounds = "", 0
        while True:
            part = self.out("read", me)
            text, rounds = text + part, rounds + 1
            if "more unread" not in part:
                return text, rounds

    def entries(self, task="main"):
        return [json.loads(row) for row in (self.root / task / "log.jsonl").read_text().splitlines()]

    def tree(self):
        return sorted((str(path), path.read_bytes() if path.is_file() else None, path.lstat().st_mtime_ns)
                      for path in self.root.rglob("*"))

    def write_json(self, where, name, value):
        path = self.place(where) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))
        return path

    # ------------------------------------------------------------ joining

    def test_ids_are_numbered_per_client_within_the_task(self):
        self.assertEqual(self.join("claude", "leader", "lead"), "claude-1@main")
        self.assertEqual(self.join("claude", "worker", "w1"), "claude-2@main")
        self.assertEqual(self.join("kimi", "worker", "w2"), "kimi-1@main")
        self.assertEqual(self.join("kimi", "worker", "w3", "--task", "main"), "kimi-2@main")
        self.assertEqual(self.join("claude", "leader", "other", "--task", "side"), "claude-1@side")
        # No task name can run into a file of the store's own.
        self.assertEqual(self.join("claude", "leader", "third", "--task", "lock"), "claude-1@lock")
        self.assertEqual(self.join("claude", "leader", "fourth", "--task", "numbers"), "claude-1@numbers")

    def test_worker_without_a_task_fails_at_once_and_names_the_active_ones(self):
        started = time.time()
        self.assertIn("the leader joins first", self.refused("join", "kimi", "worker", cwd=self.place("w1")))
        self.assertLess(time.time() - started, 3)
        self.assertFalse((self.root / "main").exists())
        self.join("claude", "leader", "a", "--task", "alpha")
        self.join("claude", "leader", "b", "--task", "beta")
        self.assertIn("Active: alpha, beta", self.refused("join", "kimi", "worker", "--task", "gamma",
                                                          cwd=self.place("w1")))
        self.assertIn("Several tasks are active: alpha, beta", self.refused("join", "kimi", "worker",
                                                                             cwd=self.place("w1")))
        self.assertIn("only a leader", self.refused("join", "kimi", "worker", "--new", cwd=self.place("w1")))
        self.assertIn("Use one of: claude (Claude Code)", self.refused("join", "gemini", "worker"))
        self.assertEqual(self.join("kimi", "worker", "w1", "--task", "beta"), "kimi-1@beta")

    def test_worker_join_wakes_the_waiting_leader(self):
        lead = self.join("claude", "leader", "lead")
        self.assertIn("Nothing unread", self.out("read", lead))
        waiting = self.start_wait(lead)
        time.sleep(0.7)
        self.assertIsNone(waiting.poll())
        self.join("kimi", "worker", "w1")
        printed, _ = waiting.communicate(timeout=5)
        self.assertIn("1 unread for claude-1@main", printed)
        read = self.out("read", lead)
        self.assertIn("kimi-1 -> leader", read)
        self.assertIn(f"Joined as worker (Kimi Code, working in {self.base / 'w1'})", read)

    def test_second_join_from_one_directory_points_to_resume(self):
        self.team()
        before = self.tree()
        for client, role, where, known in (("kimi", "worker", "w1", "kimi-1"), ("claude", "leader", "lead", "claude-1")):
            error = self.refused("join", client, role, cwd=self.place(where))
            self.assertIn(f"`resume {known}@main`", error)
        self.assertEqual([entry["from"] for entry in self.entries()], ["claude-1", "kimi-1", "codex-1"])
        self.assertEqual([row[:2] for row in self.tree()], [row[:2] for row in before])
        self.assertEqual(self.join("kimi", "worker", "w1", "--again"), "kimi-2@main")
        # Another client in the same directory is another participant, not a lost ME.
        self.assertEqual(self.join("qwen", "worker", "w1"), "qwen-1@main")

    def test_rules_depend_on_role_and_client(self):
        lead = self.out("join", "claude", "leader", cwd=self.place("lead"))
        self.assertIn("ROLE=leader", lead)
        self.assertIn("RULES for Claude Code as leader:", lead)
        self.assertIn("Workers cannot see your project", lead)
        self.assertIn("in the background (Bash with `run_in_background: true`)", lead)
        self.assertNotIn("Do what is addressed to you", lead)
        self.assertIn(f"RUN=python3 {SCRIPT}", lead)
        codex = self.out("join", "codex", "worker", cwd=self.place("w1"))
        self.assertIn("ROLE=worker\nLEADER=claude-1\n", codex)
        self.assertIn("RULES for Codex as worker:", codex)
        self.assertIn("Do what is addressed to you", codex)
        self.assertIn("in the foreground in a long tool wait", codex)
        self.assertIn("outside the sandbox (escalated permissions)", codex)
        self.assertNotIn("Workers cannot see your project", codex)
        self.assertNotIn("in the background", codex)
        agy = self.out("join", "agy", "worker", cwd=self.place("w2"))
        self.assertIn("`run_command` with `WaitMsBeforeAsync: 500`", agy)
        self.assertIn("outside the sandbox (`BypassSandbox: true`)", agy)
        vibe = self.out("join", "vibe", "worker", cwd=self.place("w3"))
        self.assertIn("in the foreground", vibe)
        self.assertNotIn("sandbox", vibe)
        for text in (lead, codex, agy, vibe):
            self.assertLess(len(text), 3500)

    # ------------------------------------------------------------ messages

    def test_read_shows_only_what_is_addressed_and_others_are_not_woken(self):
        self.team()
        for me in (self.lead, self.kimi, self.codex):
            self.out("read", me)
        self.assertIn("Sent #4 from claude-1 to kimi-1", self.out("send", self.lead, "kimi-1", "parse vendors"))
        self.assertIn("Nothing for codex-1@main in 1 s", self.out("wait", self.codex, "--timeout", "1"))
        self.assertIn("1 unread for kimi-1@main", self.out("wait", self.kimi, "--timeout", "5"))
        self.assertIn("Nothing unread", self.out("read", self.codex))
        self.assertIn("parse vendors", self.out("read", self.kimi))
        self.assertIn("Nothing unread", self.out("read", self.kimi))
        self.out("send", self.kimi, "all", "schema v2 is final")
        self.out("send", self.kimi, "leader", "blocked on prices")
        self.assertIn("Nothing unread", self.out("read", self.kimi))
        codex = self.out("read", self.codex)
        self.assertIn("schema v2 is final", codex)
        self.assertNotIn("blocked on prices", codex)
        lead = self.out("read", self.lead)
        self.assertIn("schema v2 is final", lead)
        self.assertIn("kimi-1 -> leader", lead)
        self.assertIn("blocked on prices", lead)
        self.assertIn("reach no one", self.refused("send", self.lead, "leader", "to myself"))
        self.assertIn("reach no one", self.refused("send", self.kimi, "kimi-1", "to myself"))
        self.assertIn("grok-7 has not joined this task", self.refused("send", self.kimi, "grok-7", "hello"))
        self.assertIn("Use `leader`, `all`", self.refused("send", self.kimi, "*", "hello"))

    def test_send_takes_stdin_and_sends_long_text_to_a_file(self):
        self.team()
        self.out("send", self.kimi, "leader", stdin="line one\nline two\n")
        self.assertIn("line one\nline two", self.out("read", self.lead))
        error = self.refused("send", self.kimi, "leader", "x" * 4001)
        self.assertIn("4001 characters is over the limit of 4000", error)
        self.assertIn("`put`", error)
        self.assertIn("Empty message", self.refused("send", self.kimi, "leader", stdin="  \n"))
        self.assertEqual(len(self.entries()), 4)

    def test_read_is_capped_and_marks_only_what_it_printed(self):
        self.team()
        self.out("read", self.kimi)
        for number in range(1, 4):
            self.out("send", self.lead, "kimi-1", f"part {number} " + "y" * 3900)
        first = self.out("read", self.kimi)
        self.assertIn("part 1 ", first)
        self.assertIn("part 2 ", first)
        self.assertNotIn("part 3 ", first)
        self.assertIn("1 more unread: run `read` again", first)
        self.assertIn("1 unread", self.out("wait", self.kimi, "--timeout", "5"))
        self.assertIn("part 3 ", self.out("read", self.kimi))
        self.assertIn("Nothing unread", self.out("read", self.kimi))

    def test_wait_guard_and_end_on_close(self):
        self.team()
        self.out("read", self.kimi)
        waiting = self.start_wait(self.kimi)
        # The status probe that start_wait ran must not pass for a second listener, nor hide the first.
        self.assertIn("kimi-1  worker  listening", self.out("status"))
        self.assertIn("codex-1  worker  not listening", self.out("status"))
        self.assertIsNone(waiting.poll())
        error = self.refused("wait", self.kimi)
        self.assertIn(f"Process {waiting.pid} already waits as kimi-1@main", error)
        self.assertIn("Closed. Archived as main.closed-", self.out("close"))
        _, error = waiting.communicate(timeout=5)
        self.assertNotEqual(waiting.returncode, 0)
        self.assertIn("Task main was closed. Stop listening", error)
        self.assertIn("closed or was never opened", self.refused("read", self.kimi))

    # ------------------------------------------------------------ files

    def test_put_and_get_a_file_a_directory_and_a_zip(self):
        self.team()
        report = self.place("w1") / "notes.md"
        report.write_text("# findings\n")
        self.assertIn("Published #4 notes.md (11 B) from kimi-1 to leader",
                      self.out("put", self.kimi, "leader", report, "What I found"))
        vendors = self.write_json("w1", "vendors.json", {"a": 1, "b": 2, "c": [1, 2]})
        published = self.out("put", self.kimi, "codex-1", vendors, "  Normalized\nvendor list ", cwd=self.place("w1"))
        self.assertIn("#5 vendors.json (", published)
        self.assertIn("object, 3 keys", published)
        announced = self.out("read", self.codex)
        self.assertIn("FILE vendors.json (", announced)
        self.assertIn("object, 3 keys): Normalized vendor list", announced)
        self.assertIn(f"Fetch it: get {self.codex} 5", announced)
        self.assertNotIn("notes.md", announced)
        stored = self.root / "main" / "files" / "5-vendors.json"
        self.assertEqual(json.loads(stored.read_text()), {"a": 1, "b": 2, "c": [1, 2]})
        self.assertEqual(stored.stat().st_mode & 0o222, 0)
        self.assertEqual(self.entries()[-1]["size"], stored.stat().st_size)
        self.assertEqual(len(self.entries()[-1]["sha256"]), 64)
        # A directory travels as one zip and comes back as a directory.
        self.write_json("lead", "inputs/a.json", [1, 2, 3])
        self.write_json("lead", "inputs/deep/b.json", {"k": "v"})
        (self.place("lead") / "inputs" / "readme.txt").write_text("plain\n")
        (self.place("lead") / "inputs" / "link").symlink_to(self.base)
        packed = self.out("put", self.lead, "kimi-1", "inputs", "Raw exports", cwd=self.place("lead"))
        self.assertIn("#6 inputs.zip (bundle of 3 files", packed)
        self.assertIn("1 links or special files", packed)
        unpacked = self.out("get", self.kimi, "inputs.zip", cwd=self.place("w1"))
        self.assertIn(f"into {self.base / 'w1' / 'inputs'}: 3 files", unpacked)
        self.assertEqual(json.loads((self.base / "w1" / "inputs" / "deep" / "b.json").read_text()), {"k": "v"})
        self.assertEqual((self.base / "w1" / "inputs" / "readme.txt").read_text(), "plain\n")
        self.assertFalse((self.base / "w1" / "inputs" / "link").exists())
        # A ready zip is checked the same way and published as it is.
        ready = self.place("w2") / "batch.zip"
        with zipfile.ZipFile(ready, "w") as bundle:
            bundle.writestr("x/one.json", "[1]")
            bundle.writestr("two.txt", "two")
        self.assertIn("#7 batch.zip (bundle of 2 files", self.out("put", self.codex, "leader", ready, "Batch"))
        self.out("get", self.lead, 7, self.base / "lead" / "in")
        self.assertEqual((self.base / "lead" / "in" / "x" / "one.json").read_text(), "[1]")
        self.assertIn("neither a file nor a directory", self.refused("put", self.kimi, "leader", "nope.json", "x"))
        self.assertIn("one sentence", self.refused("put", self.kimi, "leader", report, " "))
        self.assertIn("must end in .zip", self.refused("put", self.lead, "kimi-1", self.base / "lead" / "inputs",
                                                       "x", "--name", "inputs.json"))

    def test_broken_json_is_refused_and_leaves_no_trace(self):
        self.team()
        before = self.tree()
        broken = self.place("w1") / "result.json"
        broken.write_text('{"a": 1,')
        error = self.refused("put", self.kimi, "leader", broken, "Result")
        self.assertIn("result.json is not valid JSON", error)
        self.assertIn("Nothing was published", error)
        broken.write_text('{"a": NaN}')
        self.assertIn("NaN is not JSON", self.refused("put", self.kimi, "leader", broken, "Result"))
        self.write_json("w1", "set/good.json", {})
        (self.place("w1") / "set" / "bad.json").write_text("[1,")
        self.assertIn("bad.json is not valid JSON", self.refused("put", self.kimi, "leader",
                                                                 self.base / "w1" / "set", "Set"))
        (self.place("w1") / "empty").mkdir()
        self.assertIn("no file to publish", self.refused("put", self.kimi, "leader", self.base / "w1" / "empty", "E"))
        self.assertIn("has not joined", self.refused("put", self.kimi, "grok-3", broken, "Result"))
        self.assertEqual([row[:2] for row in self.tree()], [row[:2] for row in before])
        self.assertEqual(list((self.root / "main" / "files").iterdir()), [])
        # The same name with other content than JSON is not checked.
        loose = self.place("w1") / "result.txt"
        loose.write_text('{"a": 1,')
        self.out("put", self.kimi, "leader", loose, "Raw output")

    def test_zip_that_would_leave_its_target_is_refused(self):
        self.team()
        for member in ("../evil.json", "/abs/evil.json", "a/../../evil.json", "c:\\evil.json"):
            with self.subTest(member=member):
                hostile = self.place("w1") / "hostile.zip"
                with zipfile.ZipFile(hostile, "w") as bundle:
                    bundle.writestr("fine.json", "{}")
                    bundle.writestr(member, "{}")
                error = self.refused("put", self.kimi, "leader", hostile, "Batch")
                self.assertIn("absolute paths, `..` and links are not accepted", error)
        fake = self.place("w1") / "fake.zip"
        fake.write_text("not a zip")
        self.assertIn("Not a readable zip", self.refused("put", self.kimi, "leader", fake, "Batch"))
        self.assertEqual(list((self.root / "main" / "files").iterdir()), [])
        self.assertEqual(len(self.entries()), 3)

    def test_unpacking_stays_inside_the_target(self):
        self.team()
        self.write_json("lead", "inputs/sub/a.json", [1])
        self.out("put", self.lead, "kimi-1", self.base / "lead" / "inputs", "Inputs")
        outside = self.place("outside")
        target = self.place("w1") / "inputs"
        target.mkdir()
        (target / "sub").symlink_to(outside)
        error = self.refused("get", self.kimi, 4, cwd=self.place("w1"))
        self.assertIn("would land outside", error)
        self.assertEqual(list(outside.iterdir()), [])

    def test_replacing_a_name_needs_the_newest_version_as_base(self):
        self.team()
        path = self.write_json("w1", "plan.json", {"v": 1})
        self.out("put", self.kimi, "leader", path, "Plan")
        error = self.refused("put", self.codex, "leader", self.write_json("w2", "plan.json", {"v": "codex"}), "Plan")
        self.assertIn("plan.json exists: kimi-1 published #4 at ", error)
        self.assertIn("--base 4", error)
        self.assertIn("names nothing", self.refused("put", self.codex, "leader", path, "x", "--name", "new.json",
                                                    "--base", "4"))
        self.write_json("w1", "plan.json", {"v": 2})
        self.assertIn("#5 plan.json (", self.out("put", self.kimi, "leader", path, "Plan, prices added", "--base", 4))
        self.assertIn("replaces #4", self.out("read", self.lead))
        # codex still holds version 4: its update must not silently replace version 5.
        error = self.refused("put", self.codex, "leader", self.base / "w2" / "plan.json", "Plan", "--base", "4")
        self.assertIn("--base 4 is not the newest plan.json: kimi-1 published #5 at ", error)
        self.assertEqual([entry["id"] for entry in self.entries() if entry["kind"] == "file"], [4, 5])
        self.out("get", self.codex, "plan.json", cwd=self.place("w2"), check=False)
        self.out("get", self.codex, "plan.json", "--force", cwd=self.place("w2"))
        self.assertEqual(json.loads((self.base / "w2" / "plan.json").read_text()), {"v": 2})
        self.out("put", self.codex, "leader", self.write_json("w2", "plan.json", {"v": 3}), "Plan, merged",
                 "--base", "5")
        self.assertEqual(sorted(path.name for path in (self.root / "main" / "files").iterdir()),
                         ["4-plan.json", "5-plan.json", "6-plan.json"])
        # Another name is another file and needs no base.
        self.out("put", self.codex, "leader", self.base / "w2" / "plan.json", "Copy", "--name", "plan-codex.json")

    def test_get_by_number_and_name_and_no_silent_overwrite(self):
        self.team()
        path = self.write_json("w1", "data.json", {"v": 1})
        self.out("put", self.kimi, "leader", path, "Data")
        self.write_json("w1", "data.json", {"v": 2})
        self.out("put", self.kimi, "leader", path, "Data again", "--base", "4")
        home = self.place("lead")
        self.assertIn(f"Copied #5 data.json (", self.out("get", self.lead, "data.json", cwd=home))
        self.assertEqual(json.loads((home / "data.json").read_text()), {"v": 2})
        self.assertTrue((home / "data.json").stat().st_mode & 0o200, "the copy must stay writable")
        self.out("get", self.lead, "data.json", cwd=home)      # identical: nothing to refuse
        error = self.refused("get", self.lead, 4, cwd=home)
        self.assertIn("exists and differs from #4 data.json", error)
        self.assertEqual(json.loads((home / "data.json").read_text()), {"v": 2})
        self.out("get", self.lead, 4, "--force", cwd=home)
        self.assertEqual(json.loads((home / "data.json").read_text()), {"v": 1})
        self.out("get", self.lead, 5, "old/v2.json", cwd=home)
        self.assertEqual(json.loads((home / "old" / "v2.json").read_text()), {"v": 2})
        self.out("get", self.lead, 4, "old", cwd=home)
        self.assertEqual(json.loads((home / "old" / "data.json").read_text()), {"v": 1})
        self.assertIn("#2 is not a file", self.refused("get", self.lead, 2, cwd=home))
        self.assertIn("No file named none.json in main. Files: data.json",
                      self.refused("get", self.lead, "none.json", cwd=home))
        # A bundle refuses the same way, before it writes anything.
        self.write_json("w1", "set/a.json", [1])
        self.write_json("w1", "set/b.json", [2])
        self.out("put", self.kimi, "leader", self.base / "w1" / "set", "Set")
        self.write_json("lead", "set/b.json", ["mine"])
        error = self.refused("get", self.lead, "set.zip", cwd=home)
        self.assertIn("1 files exist and differ", error)
        self.assertFalse((home / "set" / "a.json").exists())
        self.out("get", self.lead, "set.zip", "--force", cwd=home)
        self.assertEqual(json.loads((home / "set" / "b.json").read_text()), [2])

    def test_large_json_comes_with_the_advice_to_query_it(self):
        self.team()
        path = self.write_json("w1", "big.json", [{"n": number, "pad": "x" * 40} for number in range(1200)])
        self.out("put", self.kimi, "leader", path, "Big")
        read = self.out("read", self.lead)
        self.assertIn("array, 1200 items", read)
        self.assertIn("query it with `jq`", read)
        self.assertIn("query it with `jq`", self.out("get", self.lead, "big.json", cwd=self.place("lead")))
        small = self.write_json("w1", "small.json", [1])
        self.out("put", self.kimi, "leader", small, "Small")
        self.assertNotIn("jq", self.out("read", self.lead))

    def test_parallel_puts_get_distinct_numbers(self):
        self.team()
        paths = [self.write_json("w1", f"part{number}.json", {"n": number}) for number in range(8)]
        running = [subprocess.Popen([sys.executable, str(SCRIPT), "put", self.kimi, "leader", str(path), "Part"],
                                    env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                   for path in paths]
        for process in running:
            out, error = process.communicate(timeout=20)
            self.assertEqual(process.returncode, 0, out + error)
        files = [entry for entry in self.entries() if entry["kind"] == "file"]
        self.assertEqual(sorted(entry["id"] for entry in files), list(range(4, 12)))
        self.assertEqual(sorted(path.name for path in (self.root / "main" / "files").iterdir()),
                         sorted(f"{entry['id']}-{entry['name']}" for entry in files))
        for entry in files:
            stored = self.root / "main" / "files" / f"{entry['id']}-{entry['name']}"
            self.assertEqual(json.loads(stored.read_text()), {"n": int(entry["name"][4:-5])})

    # ------------------------------------------------------------ leading, resuming, closing

    def test_new_leader_inherits_the_place_of_the_previous_one(self):
        self.team()
        # A backlog for everyone, longer than one read prints: the new leader starts behind the inherited place.
        for number in range(1, 4):
            self.out("send", self.codex, "all", f"note {number} " + "z" * 3900)
        self.out("send", self.kimi, "leader", "first result")
        self.assertIn("first result", self.read_all(self.lead)[0])
        self.out("send", self.kimi, "leader", "second result, sent while nobody led")
        taken = self.out("join", "codex", "leader", cwd=self.place("lead2"))
        self.assertIn("ME=codex-2@main\nROLE=leader\nLEADER=codex-2\n", taken)
        self.assertIn("You took over from claude-1", taken)
        read, rounds = self.read_all("codex-2@main")
        self.assertGreater(rounds, 1)
        self.assertEqual(read.count("second result"), 1)
        self.assertNotIn("first result", read)
        self.assertEqual(read.count("note 3 "), 1)
        self.assertIn("Nothing unread", self.out("read", "codex-2@main"))
        # The one who led is a worker now: what goes to `leader` no longer reaches it.
        self.out("send", self.kimi, "leader", "third result")
        old = self.out("read", self.lead)
        self.assertIn("Joined as leader, taking over from claude-1", old)
        self.assertNotIn("third result", old)
        self.assertIn("ROLE=worker", self.out("resume", self.lead))
        self.assertIn("third result", self.out("read", "codex-2@main"))
        self.out("send", self.lead, "leader", "handing over my notes")
        self.assertIn("handing over my notes", self.out("read", "codex-2@main"))
        self.assertIn("codex-2  leader", self.out("status"))
        self.assertIn("claude-1  worker", self.out("status"))

    def test_new_opens_a_fresh_task_and_old_ids_do_not_fit_it(self):
        self.team()
        self.out("read", self.kimi)
        waiting = self.start_wait(self.kimi)
        opened = self.out("join", "claude", "leader", "--new", cwd=self.place("lead"))
        self.assertIn("Archived the previous main as main.closed-", opened)
        self.assertTrue(opened.startswith("ME=claude-2@main\n"), opened)
        _, error = waiting.communicate(timeout=5)
        self.assertIn("Task main was closed", error)
        self.assertEqual(len(self.entries()), 1)
        # The session left over from the earlier task must not pass for a participant of this one.
        self.assertEqual(self.join("kimi", "worker", "w9"), "kimi-2@main")
        self.assertIn("kimi-1 is not in the current task main", self.refused("read", self.kimi))
        self.assertIn("kimi-1 is not in the current task main", self.refused("wait", self.kimi))
        archived = [path.name for path in self.root.iterdir() if path.name.startswith("main.closed-")]
        self.assertEqual(len(archived), 1)
        self.assertIn("kimi-1 -> leader", self.out("log", archived[0]))

    def test_resume_prints_the_rules_and_writes_nothing(self):
        self.team()
        self.out("send", self.lead, "kimi-1", "task")
        before = self.tree()
        resumed = self.out("resume", self.kimi)
        self.assertIn("ME=kimi-1@main\nROLE=worker\nLEADER=claude-1\n", resumed)
        self.assertIn("RULES for Kimi Code as worker:", resumed)
        self.assertIn("2 unread. Run `read` now.", resumed)
        self.assertEqual(self.tree(), before)
        self.assertIn("task", self.out("read", self.kimi))
        self.assertIn("0 unread.", self.out("resume", self.kimi))
        self.assertIn("grok-1 is not in the current task", self.refused("resume", "grok-1@main"))
        self.assertIn("Expected the ME printed by join", self.refused("resume", "kimi-1"))

    def test_status_shows_participants_and_files(self):
        self.team()
        self.out("read", self.lead)
        self.out("put", self.kimi, "codex-1", self.write_json("w1", "a.json", [1]), "A")
        self.out("put", self.kimi, "leader", self.write_json("w1", "b.json", [2]), "B")
        self.out("put", self.lead, "all", self.write_json("lead", "brief.json", {"goal": 1}), "Brief")
        self.out("read", self.codex)
        board = self.out("status")
        self.assertIn("TASK main: leader claude-1, 6 entries", board)
        self.assertIn(f"claude-1  leader  not listening  1 unread  {self.base / 'lead'}", board)
        self.assertIn(f"kimi-1  worker  not listening  2 unread  {self.base / 'w1'}", board)
        self.assertIn("codex-1  worker  not listening  0 unread", board)
        self.assertIn("#4 a.json  kimi-1 -> codex-1  ", board)
        self.assertRegex(board, r"#4 a\.json .*  read\n")
        self.assertRegex(board, r"#5 b\.json  kimi-1 -> leader .*  unread\n")
        self.assertRegex(board, r"#6 brief\.json  claude-1 -> all .*  read by 1/2\n")
        self.assertEqual(self.out("status", "main"), board)
        self.assertEqual(self.out("status", self.kimi), board)
        history = self.out("log")
        self.assertIn("kimi-1 -> codex-1  FILE a.json", history)
        self.assertEqual(len(history.splitlines()), 6)
        self.assertIn("4 earlier entries are not listed", self.out("log", "--last", "2"))
        self.assertEqual(self.out("status"), board)        # log marks nothing read

    def test_close_tasks_and_purge(self):
        self.team()
        self.out("put", self.kimi, "leader", self.write_json("w1", "a.json", [1]), "A")
        self.join("claude", "leader", "side", "--task", "side")
        listed = self.out("tasks")
        self.assertRegex(listed, r"main  active  3 participants  4 entries  1 files  \S+ \S+  last 2")
        self.assertIn("side  active  1 participants", listed)
        self.assertIn("Name the task: main, side are active", self.refused("close"))
        self.assertIn("is not an archived task", self.refused("purge", "main"))
        closed = self.out("close", "main").split("Archived as ")[1].split(" ")[0]
        self.assertTrue((self.root / closed / "files" / "4-a.json").is_file())
        self.assertFalse((self.root / "main").exists())
        self.assertIn(f"{closed}  closed  3 participants", self.out("tasks"))
        self.assertIn("No active task named main. Active: side", self.refused("join", "kimi", "worker", "--task",
                                                                             "main", cwd=self.place("w1")))
        self.assertIn(f"Deleted {closed}", self.out("purge", closed))
        self.assertFalse((self.root / closed).exists())
        self.assertNotIn("main", self.out("tasks"))
        self.assertIn("is not an archived task", self.refused("purge", "../side"))
        self.assertTrue((self.root / "side").is_dir())

    def test_line_cut_by_a_crashed_writer_costs_only_itself(self):
        self.team()
        with open(self.root / "main" / "log.jsonl", "ab") as stream:
            stream.write(b'{"id": 4, "ts": "2026-12-17T10:00:00Z", "from": "kimi-1", "to": "lea')
        self.assertIn("Sent #4 from kimi-1 to leader", self.out("send", self.kimi, "leader", "after the crash"))
        self.assertIn("after the crash", self.out("read", self.lead))
        self.assertEqual([entry["id"] for entry in map(json.loads, (self.root / "main" / "log.jsonl").read_text()
                                                      .splitlines()[::2])], [1, 3, 4])
        self.assertEqual(self.join("grok", "worker", "w5"), "grok-1@main")

    # ------------------------------------------------------------ the store

    @unittest.skipIf(os.geteuid() == 0, "root ignores file permissions")
    def test_denied_write_names_the_way_out_of_the_sandbox(self):
        self.lead = self.join("claude", "leader", "lead")
        agy = self.join("agy", "worker", "w1")
        kimi = self.join("kimi", "worker", "w2")
        self.out("send", self.lead, "all", "task")
        folder = self.root / "main"
        for path in (folder / "log.jsonl", folder):
            path.chmod(0o555 if path.is_dir() else 0o444)
            self.addCleanup(path.chmod, 0o755 if path.is_dir() else 0o644)
        for args in (("send", agy, "leader", "result"), ("read", agy), ("wait", agy, "--timeout", "1")):
            error = self.refused(*args)
            self.assertIn(f"Cannot write the store {self.root}", error)
            self.assertIn("run file_channel.py calls outside the sandbox (`BypassSandbox: true`).", error)
        self.assertIn("calls outside the sandbox.", self.refused("read", kimi))
        self.assertIn("calls outside the sandbox (escalated permissions).",
                      self.refused("join", "codex", "worker", cwd=self.place("w3")))
        # What needs no write still works there, so a session can at least find its bearings.
        self.assertIn("ROLE=worker", self.out("resume", agy))
        self.assertIn("agy-1  worker", self.out("status"))

    @unittest.skipIf(os.geteuid() == 0, "root ignores file permissions")
    def test_trouble_with_the_callers_own_files_is_not_blamed_on_the_sandbox(self):
        self.team()
        secret = self.write_json("w1", "secret.json", {})
        secret.chmod(0)
        error = self.refused("put", self.kimi, "leader", secret, "Secret")
        self.assertIn(f"Cannot use {secret}: Permission denied", error)
        self.assertNotIn("sandbox", error)
        self.out("put", self.kimi, "leader", self.write_json("w1", "open.json", {}), "Open")
        locked = self.place("locked")
        locked.chmod(0o555)
        self.addCleanup(locked.chmod, 0o755)
        error = self.refused("get", self.lead, "open.json", cwd=locked)
        self.assertIn("Cannot use ", error)
        self.assertNotIn("sandbox", error)
        self.assertEqual(list((self.root / "main" / "files").iterdir()), [self.root / "main" / "files" / "4-open.json"])

    def test_default_store_sits_next_to_the_real_script(self):
        # As installed: every client reaches the same script through its own link, and clients.py one level up.
        real = self.base / "install" / "file-channel"
        real.mkdir(parents=True)
        shutil.copyfile(SCRIPT, real / "file_channel.py")
        shutil.copyfile(REPO / "clients.py", self.base / "install" / "clients.py")
        links = []
        for client in ("claude", "codex"):
            skills = self.base / client / "skills"
            skills.mkdir(parents=True)
            (skills / "file-channel").symlink_to(real, target_is_directory=True)
            links.append(skills / "file-channel" / "file_channel.py")
        env = {key: value for key, value in os.environ.items() if key != "FILE_CHANNEL_ROOT"}
        lead = self.out("join", "claude", "leader", script=links[0], env=env, cwd=self.place("lead"))
        self.assertIn(f"RUN=python3 {links[0]}", lead)
        self.assertIn("ME=codex-1@main", self.out("join", "codex", "worker", script=links[1], env=env,
                                                  cwd=self.place("w1")))
        self.assertTrue((real / "data" / "main" / "log.jsonl").is_file())
        self.assertFalse((self.base / "lead" / "data").exists())
        (self.base / "install" / "clients.py").unlink()
        error = self.refused("status", script=links[0], env=env)
        self.assertIn(f"Missing {self.base / 'install' / 'clients.py'}", error)

    def test_skill_files_have_no_user_paths_and_valid_front_matter(self):
        for path in SKILL.rglob("*"):
            if path.is_file() and path.suffix in (".py", ".md", ".yaml") and "data" not in path.parts[len(SKILL.parts):]:
                text = path.read_text()
                self.assertNotIn("/home/", text, path)
        skill = (SKILL / "SKILL.md").read_text()
        front = skill.split("---\n")[1]
        self.assertIn("name: file-channel\n", front)
        self.assertIn("disable-model-invocation: true\n", front)
        self.assertIn("allow_implicit_invocation: false", (SKILL / "agents" / "openai.yaml").read_text())
        self.assertLess(len(skill), 2000)
        for command in ("join <client> <role>", "resume <ME>"):
            self.assertIn(command, skill)


if __name__ == "__main__":
    unittest.main()
