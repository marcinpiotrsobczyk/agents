import http.client
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest


REPO = Path(__file__).resolve().parents[1]
WEBCHAT = REPO / "webchat"
SESSION = "11111111-2222-3333-4444-555555555555"
THREAD = "01a257c5-6829-7d00-8485-7b38888a8ed4"


def proc_start(pid):
    data = Path(f"/proc/{pid}/stat").read_bytes()
    return int(data[data.rindex(b")") + 2:].split()[19])


def load(path):
    spec = importlib.util.spec_from_file_location("webchat_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def free_base():
    """A port with a few free ports after it, for WEBCHAT_PORT_BASE."""
    for _ in range(50):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            base = probe.getsockname()[1]
        if base > 60000:
            continue
        try:
            for port in range(base, base + 4):
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", port))
            return base
        except OSError:
            continue
    raise RuntimeError("no free port range")


def until(condition, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.05)
    return condition()


def record(kind, uuid, content, **extra):
    return {"type": kind, "uuid": uuid, "timestamp": "2026-12-08T10:00:00.000Z",
            "message": {"role": kind, "content": content}, **extra}


CLAUDE_TRANSCRIPT = [
    record("user", "u1", "hello"),
    record("assistant", "a1", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]),
    record("user", "u2", [{"type": "tool_result", "tool_use_id": "t1", "content": "file-a"}]),
    record("assistant", "a2", [{"type": "text", "text": "Done."}]),
]


class Sandbox(unittest.TestCase):
    """A copy of webchat/ with stand-in client homes; servers bind 127.0.0.1 on ports from a free range."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.repo = self.base / "repo"
        shutil.copytree(WEBCHAT, self.repo / "webchat", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copyfile(WEBCHAT.parent / "clients.py", self.repo / "clients.py")
        self.script = self.repo / "webchat" / "webchat.py"
        self.logs = self.repo / "logs"
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.port = free_base()
        self.claude_home = self.base / "claude"
        (self.claude_home / "sessions").mkdir(parents=True)
        (self.claude_home / "projects" / "p").mkdir(parents=True)
        self.qwen_home = self.base / "qwen"
        (self.qwen_home / "projects" / "p").mkdir(parents=True)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("CLAUDE", "CODEX", "KIMI", "WEBCHAT", "ANTIGRAVITY", "QWEN", "GROK"))}
        self.env.update(HOME=str(self.base / "home"), CLAUDE_CONFIG_DIR=str(self.claude_home),
                        CODEX_HOME=str(self.base / "codex"), KIMI_CODE_HOME=str(self.base / "kimi"),
                        ANTIGRAVITY_GEMINI_DIR=str(self.base / "gemini"), QWEN_CONFIG_DIR=str(self.qwen_home),
                        WEBCHAT_ADDRS="127.0.0.1", WEBCHAT_PORT_BASE=str(self.port),
                        PATH=os.pathsep.join([str(self.bin), "/usr/bin", "/bin"]))
        self.addCleanup(self.stop_servers)

    def stop_servers(self):
        for path in self.logs.glob("*/state.json"):
            try:
                os.kill(json.loads(path.read_text())["pid"], signal.SIGKILL)
            except (OSError, ValueError, KeyError):
                pass

    def owner(self):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        self.addCleanup(lambda: (process.kill(), process.wait()))
        return process

    def claude_session(self, records=CLAUDE_TRANSCRIPT, session=SESSION):
        owner = self.owner()
        (self.claude_home / "sessions" / f"{owner.pid}.json").write_text(
            json.dumps({"pid": owner.pid, "sessionId": session, "cwd": "/work/project"}))
        self.transcript(session, records)
        self.env["CLAUDE_PID"] = str(owner.pid)
        return owner

    def transcript(self, session, records):
        path = self.claude_home / "projects" / "p" / f"{session}.jsonl"
        path.write_text("".join(json.dumps(item) + "\n" for item in records))
        return path

    def run_script(self, *args, check=True, timeout=15):
        result = subprocess.run([sys.executable, self.script, *map(str, args)], env=self.env,
                                capture_output=True, text=True, timeout=timeout, cwd=self.base)
        if check:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def start(self, client="claude", check=True):
        result = self.run_script("start", client, check=check)
        values = {}
        for line in result.stdout.splitlines():
            if "=" in line and line.split("=", 1)[0].isupper():
                name, value = line.split("=", 1)
                values.setdefault(name, []).append(value)
        values = {name: items[0] if len(items) == 1 else items for name, items in values.items()}
        if "URL" in values:
            values["PORT"] = int(values["URL"].split(":")[2].split("/")[0])
        values["result"] = result
        return values

    def call(self, info, path, method="GET", body=None, host=None):
        connection = http.client.HTTPConnection("127.0.0.1", info["PORT"], timeout=30)
        headers = {"Host": host or f"127.0.0.1:{info['PORT']}"}
        if body is not None:
            body = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        try:
            data = json.loads(data)
        except ValueError:
            pass
        return response.status, data, dict(response.getheaders())

    def events(self, info, init=True, after=0):
        status, data, _ = self.call(info, f"/api/events?init=1&wait=1" if init else f"/api/events?after={after}")
        self.assertEqual(status, 200, data)
        return data

    def web(self, info, number):
        data = self.events(info)
        return next(event for event in data["events"] if event["key"] == f"w:{number}")

    def state(self, key):
        return json.loads((self.logs / key / "state.json").read_text())


class ServerTests(Sandbox):
    def test_page_and_api_need_a_known_host(self):
        self.claude_session()
        info = self.start()
        self.assertEqual(info["DELIVERY"], "wait")
        self.assertEqual(info["PORT"], self.port)
        self.assertNotIn("#", info["URL"])
        status, page, headers = self.call(info, "/")
        self.assertEqual(status, 200)
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertIn(b"page.js", page)
        self.assertEqual(self.call(info, "/api/events?init=1")[0], 200)
        self.assertEqual(self.call(info, "/api/events?init=1", host="evil.example:80")[0], 421)
        self.assertEqual(self.call(info, "/", host="evil.example")[0], 421)
        self.assertEqual(self.call(info, "/api/events?init=1", host=f"localhost:{info['PORT']}")[0], 200)
        data = self.events(info)
        kinds = [(event["kind"], event.get("text") or event.get("input")) for event in data["events"]]
        self.assertEqual(kinds, [("user", "hello"), ("tool", "ls"), ("assistant", "Done.")])
        tool = data["events"][1]
        self.assertEqual((tool["output"], tool["running"]), ("file-a", False))
        self.assertEqual(data["status"]["cwd"], "/work/project")
        self.assertFalse(list(self.logs.glob("*/state.json"))[0].stat().st_mode & 0o077)

    def test_port_in_use_is_skipped(self):
        self.claude_session()
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", self.port))
            busy.listen()
            info = self.start()
        self.assertEqual(info["PORT"], self.port + 1)

    def test_unavailable_address_is_dropped(self):
        self.claude_session()
        self.env["WEBCHAT_ADDRS"] = "127.0.0.1,192.0.2.1"
        info = self.start()
        self.assertIn("TAILSCALE", info)
        self.assertIn("unavailable", info["TAILSCALE"])
        self.assertNotIn("TAILSCALE_URL", info)
        self.assertEqual(self.state(info["KEY"])["addresses"], ["127.0.0.1"])
        self.assertEqual(self.call(info, "/api/events?init=1")[0], 200)

    def test_send_wait_and_acknowledge(self):
        self.claude_session()
        info = self.start()
        key = info["KEY"]
        self.assertEqual(info["LAST"], "0")
        self.assertIn(f"webchat.py wait {key} 0", info["WAIT"])
        status, reply, _ = self.call(info, "/api/send", "POST", {"text": "create file X\nand say done"})
        self.assertEqual((status, reply), (200, {"n": 1}))
        self.assertEqual(self.web(info, 1)["state"], "queued")
        printed = self.run_script("wait", key, 0).stdout
        self.assertIn("#1", printed)
        self.assertIn("create file X\nand say done", printed)
        self.assertIn(f"webchat.py wait {key} 1", printed)
        self.assertTrue(printed.rstrip().endswith("LAST=1"))
        self.assertTrue(until(lambda: self.web(info, 1)["state"] == "delivered"))
        # The next wait acknowledges #1 by its LAST.
        listener = subprocess.Popen([sys.executable, self.script, "wait", key, "1"], env=self.env,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (listener.kill(), listener.communicate()))
        self.assertTrue(until(lambda: self.web(info, 1)["state"] == "handled"))
        self.assertTrue(until(lambda: self.events(info)["status"]["listening"] is True))
        inbox = [json.loads(line) for line in (self.logs / key / "inbox.jsonl").read_text().splitlines()]
        self.assertEqual([(entry["n"], entry["peer"]) for entry in inbox], [(1, "127.0.0.1")])
        self.assertIn("POST /api/send #1 from 127.0.0.1", (self.logs / key / "server.log").read_text())

    def test_concurrent_waits_print_the_same_entry_and_a_lost_print_comes_back(self):
        self.claude_session()
        info = self.start()
        listeners = [subprocess.Popen([sys.executable, self.script, "wait", info["KEY"], "0"], env=self.env,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        for listener in listeners:
            self.addCleanup(lambda listener=listener: (listener.kill(), listener.communicate()))
        self.assertTrue(until(lambda: self.events(info)["status"]["listening"] is True))
        self.call(info, "/api/send", "POST", {"text": "only once"})
        outputs = [listener.communicate(timeout=10)[0] for listener in listeners]
        for output in outputs:
            self.assertEqual(output.count("only once"), 1)
            self.assertIn("LAST=1", output)
        # An agent that never saw the output asks again from its old cursor and gets the entry again.
        self.assertIn("only once", self.run_script("wait", info["KEY"], 0).stdout)

    def test_stop_ends_wait_and_server(self):
        self.claude_session()
        info = self.start()
        listener = subprocess.Popen([sys.executable, self.script, "wait", info["KEY"], "0"], env=self.env,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (listener.kill(), listener.communicate()))
        self.assertTrue(until(lambda: self.events(info)["status"]["listening"] is True))
        pid = self.state(info["KEY"])["pid"]
        self.assertIn("Stopped", self.run_script("stop", info["KEY"]).stdout)
        self.assertIn("WAIT", self.start())     # the stopped server's listener is gone, not "armed"
        self.run_script("stop", info["KEY"])
        _, error = listener.communicate(timeout=10)
        self.assertNotEqual(listener.returncode, 0)
        self.assertIn("stopped", error)
        self.assertFalse(Path(f"/proc/{pid}").exists() and b"serve" in Path(f"/proc/{pid}/cmdline").read_bytes())
        self.assertFalse((self.logs / info["KEY"] / "state.json").exists())
        refused = self.run_script("wait", info["KEY"], 0, check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("No webchat server", refused.stderr)

    def test_reuse_restart_and_stale_state(self):
        self.claude_session()
        first = self.start()
        again = self.start()
        self.assertEqual(again["SERVER"], "reused")
        self.assertEqual(again["PORT"], first["PORT"])
        key = first["KEY"]
        state = self.state(key)
        os.kill(state["pid"], signal.SIGKILL)
        until(lambda: not Path(f"/proc/{state['pid']}").exists() or
              Path(f"/proc/{state['pid']}/stat").read_text().split(") ")[1].startswith("Z"))
        # A state.json naming a live process that is not this server, or with another nonce, is stale.
        (self.logs / key / "state.json").write_text(json.dumps({**state, "pid": os.getpid()}))
        restarted = self.start()
        self.assertEqual(restarted["SERVER"], "started")
        self.assertEqual(restarted["PORT"], first["PORT"])
        self.assertNotEqual(self.state(key)["nonce"], state["nonce"])
        # Stop and start again: an open page keeps the same port.
        self.run_script("stop", key)
        self.assertEqual(self.start()["PORT"], first["PORT"])

    def test_a_page_from_before_a_restart_starts_over(self):
        self.claude_session()
        info = self.start()
        for text in ("one", "two", "three"):
            self.call(info, "/api/send", "POST", {"text": text})
        until(lambda: len([e for e in self.events(info)["events"] if e["kind"] == "web"]) == 3)
        old = self.events(info)
        self.run_script("stop", info["KEY"])
        again = self.start()
        self.assertEqual(again["PORT"], info["PORT"])
        status, data, _ = self.call(again, f"/api/events?after={old['cursor'] + 50}")
        self.assertTrue(data["init"])
        status, data, _ = self.call(again, "/api/events?after=1")
        self.assertNotEqual(data["server"], old["server"])

    def test_start_reports_an_armed_listener_and_marks_repeats(self):
        self.claude_session()
        info = self.start()
        self.call(info, "/api/send", "POST", {"text": "commit and push"})
        first = self.run_script("wait", info["KEY"], 0).stdout
        self.assertNotIn("already shown", first)
        # The agent handled #1 but never re-armed; a later start still says LAST=0, and the repeat is marked.
        self.assertEqual(self.start()["LAST"], "0")
        repeat = self.run_script("wait", info["KEY"], 0).stdout
        self.assertIn("already shown to a listener", repeat)
        listener = subprocess.Popen([sys.executable, self.script, "wait", info["KEY"], "1"], env=self.env,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (listener.kill(), listener.communicate()))
        self.assertTrue(until(lambda: self.events(info)["status"]["listening"] is True))
        armed = self.start()
        self.assertEqual(armed["LISTENER"], "armed")
        self.assertNotIn("WAIT", armed)

    def test_wait_output_is_bounded_and_numbering_survives_a_torn_line(self):
        self.claude_session()
        info = self.start()
        for letter in "abc":
            self.call(info, "/api/send", "POST", {"text": letter * 40_000})
        printed = self.run_script("wait", info["KEY"], 0).stdout
        self.assertIn("a" * 40_000, printed)
        self.assertNotIn("b" * 40_000, printed)
        self.assertTrue(printed.splitlines()[1].startswith("When you have handled them"))
        self.assertTrue(printed.rstrip().endswith("LAST=1"))
        with (self.logs / info["KEY"] / "inbox.jsonl").open("a") as stream:
            stream.write('{"n": 4, "ts": 1, "te')
        self.assertEqual(self.call(info, "/api/send", "POST", {"text": "after the tear"})[1], {"n": 4})
        self.assertIn("after the tear", self.run_script("wait", info["KEY"], 3).stdout)
        self.assertIn("LAST=4", self.run_script("wait", info["KEY"], 3).stdout)

    def test_server_exits_when_the_agent_exits(self):
        owner = self.claude_session()
        info = self.start()
        pid = self.state(info["KEY"])["pid"]
        owner.kill()
        owner.wait()
        self.assertTrue(until(lambda: not (self.logs / info["KEY"] / "state.json").exists(), 10))
        self.assertTrue(until(lambda: not Path(f"/proc/{pid}/cmdline").exists()
                              or b"serve" not in Path(f"/proc/{pid}/cmdline").read_bytes(), 10))
        self.assertIn("the agent process exited", (self.logs / info["KEY"] / "server.log").read_text())

    def test_live_tail_partial_lines_and_clear(self):
        owner = self.claude_session()
        info = self.start()
        path = self.claude_home / "projects" / "p" / f"{SESSION}.jsonl"
        first = self.events(info)
        line = json.dumps(record("assistant", "a3", [{"type": "text", "text": "later"}])) + "\n"
        with path.open("a") as stream:
            stream.write(line[:20])
            stream.flush()
            time.sleep(1.2)
            self.assertNotIn("later", json.dumps(self.events(info)))
            stream.write(line[20:])
        self.assertTrue(until(lambda: "later" in json.dumps(self.events(info))))
        changes = self.events(info, init=False, after=first["cursor"])
        self.assertEqual([event["text"] for event in changes["events"] if event["kind"] == "assistant"], ["later"])
        # /clear: the same process moves to a new session id and transcript.
        other = "99999999-2222-3333-4444-555555555555"
        self.transcript(other, [record("user", "n1", "after clear")])
        (self.claude_home / "sessions" / f"{owner.pid}.json").write_text(
            json.dumps({"pid": owner.pid, "sessionId": other}))
        data = until(lambda: (lambda d: d if "after clear" in json.dumps(d) else None)(self.events(info)))
        self.assertTrue(data)
        self.assertTrue(data["status"]["cleared"])
        self.assertTrue(any("Context cleared" in event.get("text", "") for event in data["events"]))
        self.assertEqual(self.start()["SERVER"], "reused")

    def test_unsupported_and_missing_sessions(self):
        refused = self.run_script("start", "vibe", check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("webchat supports Claude Code, Codex, Kimi Code, Antigravity, Qwen Code and Grok. Vibe is not"
                      " among them", refused.stderr)
        self.assertFalse(self.logs.exists())
        unknown = self.run_script("start", "gemini", check=False)
        self.assertEqual(unknown.returncode, 2)
        self.assertIn("Use one of: claude (Claude Code)", unknown.stderr)
        self.assertEqual(self.run_script("wait", "vibe-1234", 0, check=False).returncode, 2)
        (self.repo / "clients.py").rename(self.repo / "clients.away")
        lost = self.run_script("start", "claude", check=False)
        self.assertIn(f"Missing {self.repo / 'clients.py'}", lost.stderr)
        self.assertNotIn("Traceback", lost.stderr)
        (self.repo / "clients.away").rename(self.repo / "clients.py")
        missing = self.run_script("start", "claude", check=False)
        self.assertIn("CLAUDE_PID", missing.stderr)
        self.assertEqual(self.run_script("wait", "../etc", 0, check=False).returncode, 2)


class CodexTests(Sandbox):
    def codex_session(self, stub=True):
        home = self.base / "codex"
        rollout = home / "sessions" / "2026" / "12" / "08" / f"rollout-2026-12-08T23-28-04-{THREAD}.jsonl"
        rollout.parent.mkdir(parents=True)
        rollout.write_text(json.dumps({"timestamp": "2026-12-08T22:28:05.000Z", "type": "event_msg", "payload": {
            "type": "item_completed", "item": {"type": "AgentMessage", "id": "m1",
                                               "content": [{"type": "Text", "text": "READY"}]}}}) + "\n")
        connection = sqlite3.connect(home / "state_5.sqlite")
        connection.execute("create table threads (id text primary key, rollout_path text)")
        connection.execute("insert into threads values (?, ?)", (THREAD, str(rollout)))
        connection.commit()
        connection.close()
        self.env["CODEX_THREAD_ID"] = THREAD
        self.rollout = rollout
        if stub:
            # A stand-in for `codex queue` that writes what Codex writes when it takes a queued message.
            script = self.bin / "codex"
            script.write_text(f"""#!{sys.executable}
import json, sys
args = sys.argv[1:]
if args[:2] == ["queue", "--help"]:
    print("Usage: codex queue [OPTIONS] --thread <THREAD> --message <TEXT>"); sys.exit(0)
message = next(arg.split("=", 1)[1] for arg in args if arg.startswith("--message="))
if "FAIL" in message and __import__("os").path.exists({str(self.base / "fail")!r}):
    print("no such thread", file=sys.stderr); sys.exit(3)
with open({str(rollout)!r}, "a") as stream:
    for payload in ({{"type": "task_started"}},
                    {{"type": "item_completed", "item": {{"type": "UserMessage", "id": "u9",
                      "content": [{{"type": "text", "text": message}}]}}}},
                    {{"type": "task_complete"}}):
        stream.write(json.dumps({{"timestamp": "2026-12-08T22:30:00.000Z", "type": "event_msg",
                                 "payload": payload}}) + "\\n")
print("Queued message")
""")
            script.chmod(0o755)
        return rollout

    def test_native_delivery_through_codex_queue(self):
        self.codex_session()
        info = self.start("codex")
        self.assertEqual(info["DELIVERY"], "native")
        self.assertNotIn("WAIT", info)
        refused = self.run_script("wait", info["KEY"], 0, check=False)
        self.assertIn("do not run wait", refused.stderr)
        self.call(info, "/api/send", "POST", {"text": "run the tests"})
        self.assertTrue(until(lambda: self.web(info, 1)["state"] == "handled"))
        events = self.events(info)["events"]
        # The echo collapses into the web entry instead of showing as a second prompt.
        self.assertEqual([event["kind"] for event in events], ["assistant", "web"])
        (self.base / "fail").touch()
        self.call(info, "/api/send", "POST", {"text": "FAIL please"})
        failed = until(lambda: (lambda event: event if event["state"] == "failed" else None)(self.web(info, 2)))
        self.assertIn("no such thread", failed["error"])
        self.assertEqual(self.call(info, "/api/send", "POST", {"text": "x" * 100_001})[0], 413)
        # Running start again retries what failed.
        (self.base / "fail").unlink()
        self.assertEqual(self.start("codex")["SERVER"], "reused")
        self.assertTrue(until(lambda: self.web(info, 2)["state"] == "handled"))
        # Commands sent together reach Codex in order.
        for text in ("third", "fourth", "fifth"):
            self.call(info, "/api/send", "POST", {"text": text})
        self.assertTrue(until(lambda: self.web(info, 5)["state"] == "handled", 10))
        echoes = [line for line in self.rollout.read_text().splitlines() if "[web #" in line]
        self.assertEqual([line.split("[web #")[1][0] for line in echoes], ["1", "2", "3", "4", "5"])

    def test_without_codex_queue_falls_back_to_wait(self):
        self.codex_session(stub=False)
        info = self.start("codex")
        self.assertEqual(info["DELIVERY"], "wait")
        self.assertIn("WAIT", info)
        # What the skill file no longer spells out per client comes from the script, for this client.
        printed = self.run_script("start", "codex").stdout
        self.assertIn("then run WAIT in the foreground, keeping your turn open while it waits, outside the sandbox"
                      " (escalated permissions) and keep exactly one listener armed", printed)
        self.assertNotIn("in the background", printed)

    def test_start_says_how_this_client_runs_the_listener(self):
        self.claude_session()
        printed = self.run_script("start", "claude").stdout
        self.assertIn("then run WAIT in the background (Bash with `run_in_background: true`) and keep exactly one"
                      " listener armed", printed)
        self.assertNotIn("sandbox", printed)
        skill = (WEBCHAT / "SKILL.md").read_text()
        self.assertIn("the way the line after it says", skill)


class KimiTests(Sandbox):
    def test_kimi_session_from_environment_without_prefix(self):
        owner = self.owner()
        home = self.base / "kimi"
        wire = home / "sessions" / "wd_proj_1" / "session_abc" / "agents" / "main" / "wire.jsonl"
        wire.parent.mkdir(parents=True)
        wire.write_text(json.dumps({"type": "turn.prompt", "input": [{"type": "text", "text": "hi kimi"}],
                                    "origin": {"kind": "user"}, "promptId": "p1", "time": 1796769091339}) + "\n")
        (home / "locks" / "sessions").mkdir(parents=True)
        (home / "locks" / "sessions" / "session_abc.lock").write_text(json.dumps(
            {"pid": owner.pid, "startedAt": int(time.time() * 1000) + 1000}))
        self.env.update(KIMI_CODE_SESSION_ID="abc", KIMI_CODE_WORKSPACE_ID="wd_proj_1")
        info = self.start("kimi")
        self.assertEqual(info["KEY"], "kimi-session_abc")
        self.assertEqual(info["DELIVERY"], "wait")
        self.assertEqual([event["text"] for event in self.events(info)["events"]], ["hi kimi"])
        owner.kill()
        owner.wait()
        self.assertTrue(until(lambda: not (self.logs / info["KEY"] / "state.json").exists(), 10))

    def test_kimi_lock_of_a_later_process_is_refused(self):
        owner = self.owner()
        home = self.base / "kimi"
        wire = home / "sessions" / "wd" / "session_abc" / "agents" / "main" / "wire.jsonl"
        wire.parent.mkdir(parents=True)
        wire.write_text("")
        (home / "locks" / "sessions").mkdir(parents=True)
        (home / "locks" / "sessions" / "session_abc.lock").write_text(json.dumps(
            {"pid": owner.pid, "startedAt": 1000}))
        self.env.update(KIMI_CODE_SESSION_ID="session_abc", KIMI_CODE_WORKSPACE_ID="wd")
        refused = self.run_script("start", "kimi", check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("Cannot identify the Kimi Code process", refused.stderr)


class AgyTests(Sandbox):
    def test_agy_session_prefers_full_transcript_and_fetches_title(self):
        import http.server
        import threading

        logs = self.base / "gemini" / "antigravity-cli" / "brain" / SESSION / ".system_generated" / "logs"
        logs.mkdir(parents=True)
        (logs / "transcript.jsonl").write_text(json.dumps({
            "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
            "created_at": "2026-12-09T15:00:00Z", "content": "<USER_REQUEST>\ntruncated\n</USER_REQUEST>",
        }) + "\n")
        (logs / "transcript_full.jsonl").write_text(
            json.dumps({
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                "created_at": "2026-12-09T15:00:00Z",
                "content": "<USER_REQUEST>\nfull prompt\n</USER_REQUEST>\n<ADDITIONAL_METADATA>ignore</ADDITIONAL_METADATA>",
            }) + "\n" +
            json.dumps({
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                "created_at": "2026-12-09T15:00:01Z", "content": "All done.",
            }) + "\n"
        )

        class TitleHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                if self.headers.get("x-antigravity-csrf-token") != "csrf-secret":
                    self.send_response(403)
                    self.end_headers()
                    return
                body = json.dumps({"annotations": {"title": "Install skills"}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        ls = http.server.HTTPServer(("127.0.0.1", 0), TitleHandler)
        self.addCleanup(ls.server_close)
        threading.Thread(target=ls.serve_forever, daemon=True).start()
        self.env.update(ANTIGRAVITY_CONVERSATION_ID=SESSION,
                        ANTIGRAVITY_LS_ADDRESS=f"127.0.0.1:{ls.server_address[1]}",
                        ANTIGRAVITY_CSRF_TOKEN="csrf-secret")
        info = self.start("agy")
        self.assertEqual(info["KEY"], f"agy-{SESSION}")
        self.assertEqual(info["DELIVERY"], "wait")
        data = self.events(info)
        self.assertEqual(data["status"]["title"], "Install skills")
        self.assertEqual(data["status"]["rearm"], "/webchat")
        self.assertEqual([(e["kind"], e["text"]) for e in data["events"]],
                         [("user", "full prompt"), ("assistant", "All done.")])
        self.call(info, "/api/send", "POST", {"text": "next task"})
        printed = self.run_script("wait", info["KEY"], 0).stdout
        self.assertIn("next task", printed)
        self.assertIn("run exactly this command in the background (`run_command` with `WaitMsBeforeAsync: 500`),"
                      " outside the sandbox (`BypassSandbox: true`) to keep listening", printed)
        self.run_script("stop", info["KEY"])

    def test_agy_compact_transcript_fallback_and_owner_exit(self):
        app_data = self.base / "custom-app-data"
        logs = app_data / "brain" / SESSION / ".system_generated" / "logs"
        logs.mkdir(parents=True)
        (logs / "transcript.jsonl").write_text(json.dumps({
            "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
            "created_at": "2026-12-09T15:00:00Z", "content": "hi agy",
        }) + "\n")
        fake_agy = self.bin / "agy"
        shutil.copyfile(sys.executable, fake_agy)
        fake_agy.chmod(0o755)
        self.env.update(ANTIGRAVITY_CONVERSATION_ID=SESSION, ANTIGRAVITY_APP_DATA_DIR=str(app_data),
                        ANTIGRAVITY_AGENTAPI_EXE=str(fake_agy))
        code = ("import subprocess, sys, time\n"
                f"r = subprocess.run([{sys.executable!r}, {str(self.script)!r}, 'start', 'agy'],"
                " capture_output=True, text=True, check=True)\n"
                "sys.stdout.write(r.stdout); sys.stdout.flush()\n"
                "time.sleep(600)\n")
        owner = subprocess.Popen([str(fake_agy), "-c", code], env=self.env, cwd=self.base,
                                 stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (owner.kill(), owner.stdout.close(), owner.wait()))
        key_line = until(lambda: owner.stdout.readline().strip())
        self.assertEqual(key_line, f"KEY=agy-{SESSION}")
        key = f"agy-{SESSION}"
        self.assertTrue(until(lambda: (self.logs / key / "state.json").is_file()))
        self.assertEqual(self.state(key)["owner"]["pid"], owner.pid)
        owner.kill()
        owner.wait()
        self.assertTrue(until(lambda: not (self.logs / key / "state.json").exists(), 10))

    def test_agy_missing_conversation_id(self):
        missing = self.run_script("start", "agy", check=False)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("ANTIGRAVITY_CONVERSATION_ID", missing.stderr)


class QwenTests(Sandbox):
    def qwen_transcript(self, session, records):
        path = self.qwen_home / "projects" / "p" / f"{session}.jsonl"
        path.write_text("".join(json.dumps(item) + "\n" for item in records))
        return path

    def qwen_owner(self, *sessions):
        """A live process holding open a log segment per session, like the Qwen CLI does."""
        folders = []
        for session in sessions:
            segments = self.qwen_home / "logs" / "sessions" / "p" / session / "segments"
            segments.mkdir(parents=True)
            folders.append(str(segments))
        code = ("import os, time\n"
                "held = []\n"
                f"for folder in {folders!r}:\n"
                "    held.append(open(folder + '/seg-p%d.jsonl' % os.getpid(), 'a'))\n"
                "time.sleep(600)\n")
        owner = subprocess.Popen([sys.executable, "-c", code], cwd=self.base)
        self.addCleanup(lambda: (owner.kill(), owner.wait()))
        self.env["QWEN_PID"] = str(owner.pid)
        return owner

    def test_qwen_session_from_open_log_segment(self):
        owner = self.qwen_owner(SESSION)
        self.qwen_transcript(SESSION, CLAUDE_TRANSCRIPT)
        info = self.start("qwen")
        self.assertTrue(info["KEY"].startswith(f"qwen-{owner.pid}-"))
        self.assertEqual(info["DELIVERY"], "wait")
        data = self.events(info)
        kinds = [(event["kind"], event.get("text") or event.get("input")) for event in data["events"]]
        self.assertEqual(kinds, [("user", "hello"), ("tool", "ls"), ("assistant", "Done.")])
        self.assertEqual(data["status"]["cwd"], str(self.base))
        self.assertEqual(data["status"]["rearm"], "/webchat")
        self.call(info, "/api/send", "POST", {"text": "next task"})
        printed = self.run_script("wait", info["KEY"], 0).stdout
        self.assertIn("next task", printed)
        self.assertIn("run exactly this command in the background (Bash with `run_in_background: true`)"
                      " to keep listening", printed)
        self.run_script("stop", info["KEY"])
        owner.kill()
        owner.wait()
        self.assertTrue(until(lambda: not (self.logs / info["KEY"] / "state.json").exists(), 10))

    def test_qwen_session_id_from_environment(self):
        owner = self.owner()
        self.env.update(QWEN_PID=str(owner.pid), QWEN_SESSION_ID=SESSION)
        self.qwen_transcript(SESSION, [record("user", "u1", "hi qwen")])
        info = self.start("qwen")
        self.assertTrue(info["KEY"].startswith(f"qwen-{owner.pid}-"))
        self.assertEqual([event["text"] for event in self.events(info)["events"]], ["hi qwen"])
        self.run_script("stop", info["KEY"])

    def test_qwen_clear_moves_to_the_new_transcript(self):
        other = "99999999-2222-3333-4444-555555555555"
        self.qwen_owner(SESSION, other)
        self.qwen_transcript(SESSION, CLAUDE_TRANSCRIPT)
        info = self.start("qwen")
        self.assertIn("hello", json.dumps(self.events(info)))
        # /clear: the same process holds a segment of the new session, whose transcript appears now.
        self.qwen_transcript(other, [record("user", "n1", "after clear")])
        data = until(lambda: (lambda d: d if "after clear" in json.dumps(d) else None)(self.events(info)))
        self.assertTrue(data)
        self.assertTrue(data["status"]["cleared"])
        self.assertTrue(any("Context cleared" in event.get("text", "") for event in data["events"]))
        self.assertEqual(self.start("qwen")["SERVER"], "reused")
        self.run_script("stop", info["KEY"])

    def test_qwen_missing_pid_and_transcript(self):
        missing = self.run_script("start", "qwen", check=False)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("QWEN_PID", missing.stderr)
        self.qwen_owner(SESSION)     # a live process, but no transcript under projects/
        refused = self.run_script("start", "qwen", check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("transcript", refused.stderr)


class GrokTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.grok_home = self.base / "grok"
        self.grok_home.mkdir()
        self.env["GROK_HOME"] = str(self.grok_home)

    def register(self, session, cwd, pid=None):
        pid = os.getpid() if pid is None else pid
        start = proc_start(pid)
        (self.grok_home / "active_sessions.json").write_text(json.dumps([{
            "session_id": session, "pid": pid, "pid_start": start, "cwd": cwd,
        }]))
        return start

    def host_transcript(self, session, records):
        folder = self.grok_home / "agent-host" / "projects" / "p" / "agent-transcripts" / session
        folder.mkdir(parents=True)
        path = folder / f"{session}.jsonl"
        path.write_text("".join(json.dumps(item) + "\n" for item in records))
        return path

    def test_host_transcript_is_preferred_and_wait_names_grok(self):
        cwd = str(self.base / "work")
        start = self.register(SESSION, cwd)
        meta = self.grok_home / "agent-host" / "sessions" / SESSION
        meta.mkdir(parents=True)
        (meta / "meta.json").write_text(json.dumps({"title": "Install skills"}))
        self.host_transcript(SESSION, [
            {"role": "user", "message": {"content": [{"type": "text", "text": "<user_query>\nhi grok\n</user_query>"}]}},
            {"role": "assistant", "message": {"content": [
                {"type": "text", "text": "Hello."},
                {"type": "tool_use", "id": "t1", "name": "Shell", "input": {"command": "git status"}},
            ]}},
        ])
        # A CLI log for the same session must not win.
        from urllib.parse import quote
        cli = self.grok_home / "sessions" / quote(cwd, safe="") / SESSION
        cli.mkdir(parents=True)
        (cli / "updates.jsonl").write_text(json.dumps({
            "method": "session/update",
            "params": {"update": {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "from cli"}},
                       "_meta": {"eventId": "s-1", "agentTimestampMs": 1}},
        }) + "\n")
        info = self.start("grok")
        self.assertEqual(info["KEY"], f"grok-{os.getpid()}-{start}")
        self.assertEqual(info["DELIVERY"], "wait")
        data = self.events(info)
        self.assertEqual(data["status"]["title"], "Install skills")
        self.assertEqual(data["status"]["rearm"], "/webchat")
        self.assertEqual(data["status"]["cwd"], cwd)
        shown = [(event["kind"], event.get("text") or event.get("input")) for event in data["events"]]
        self.assertEqual(shown, [("user", "hi grok"), ("assistant", "Hello."), ("tool", "git status")])
        self.assertEqual(data["events"][2]["running"], False)
        self.assertNotIn("from cli", json.dumps(shown))
        self.call(info, "/api/send", "POST", {"text": "next task"})
        printed = self.run_script("wait", info["KEY"], 0).stdout
        self.assertIn("next task", printed)
        self.assertIn("in the background (Shell or `run_terminal_command` with `block_until_ms: 0`)"
                      " to keep listening", printed)
        self.run_script("stop", info["KEY"])

    def test_cli_updates_and_session_switch(self):
        cwd = str(self.base / "work")
        self.register(SESSION, cwd)
        from urllib.parse import quote
        folder = self.grok_home / "sessions" / quote(cwd, safe="") / SESSION
        folder.mkdir(parents=True)
        (folder / "summary.json").write_text(json.dumps({"generated_title": "CLI title", "session_summary": ""}))
        (folder / "updates.jsonl").write_text(json.dumps({
            "method": "session/update",
            "params": {"update": {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "from cli"}},
                       "_meta": {"eventId": "s-1", "agentTimestampMs": 1}},
        }) + "\n")
        info = self.start("grok")
        self.assertEqual([event["text"] for event in self.events(info)["events"]], ["from cli"])
        self.assertEqual(self.events(info)["status"]["title"], "CLI title")
        other = "99999999-2222-3333-4444-555555555555"
        self.host_transcript(other, [
            {"role": "user", "message": {"content": [{"type": "text", "text": "<user_query>\nafter new\n</user_query>"}]}},
        ])
        self.register(other, cwd)
        data = until(lambda: (lambda found: found if found and "after new" in json.dumps(found) else None)(self.events(info)))
        self.assertTrue(data)
        self.assertTrue(data["status"]["cleared"])
        self.assertTrue(any(event.get("text") == "after new" for event in data["events"]))
        self.assertEqual(self.start("grok")["SERVER"], "reused")
        self.run_script("stop", info["KEY"])

    def test_missing_registry_and_transcript(self):
        missing = self.run_script("start", "grok", check=False)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("active_sessions.json", missing.stderr)
        self.register(SESSION, str(self.base))
        refused = self.run_script("start", "grok", check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("transcript", refused.stderr)


class UnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.webchat = load(WEBCHAT / "webchat.py")

    def feed(self, client, records):
        normalizer = self.webchat.NORMALIZERS[client]()
        events = {}
        for index, item in enumerate(records):
            for made in normalizer.feed(item, index * 100):
                events[made["key"]] = made
        return list(events.values()), normalizer

    def test_timestamps(self):
        ms = self.webchat.ms
        self.assertEqual(ms("2026-12-08T10:00:00.000Z"), 1796724000000)
        self.assertEqual(ms("2026-12-08T10:00:00Z"), 1796724000000)
        self.assertEqual(ms("2026-12-08T10:00:00.123456789Z"), 1796724000123)
        self.assertEqual(ms("2026-12-08T11:00:00+01:00"), 1796724000000)
        self.assertEqual(ms(1796724000000), 1796724000000)
        self.assertEqual(ms("garbage"), 0)

    def test_tail_partial_line_and_replacement(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "t.jsonl"
            path.write_bytes(b'{"a": 1}\n{"b"')
            tail = self.webchat.Tail(path)
            self.assertEqual(tail.read(), [(0, b'{"a": 1}')])
            self.assertEqual(tail.read(), [])
            with path.open("ab") as stream:
                stream.write(b': 2}\n')
            self.assertEqual(tail.read(), [(9, b'{"b": 2}')])
            replacement = Path(folder) / "new.jsonl"
            replacement.write_bytes(b'{"c": 3}\n')
            os.replace(replacement, path)
            self.assertIsNone(tail.read())
            shrunk = self.webchat.Tail(path)
            self.assertEqual(shrunk.read(), [(0, b'{"c": 3}')])
            path.write_bytes(b"")
            self.assertIsNone(shrunk.read())

    def test_tail_window_and_older_chunks(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "t.jsonl"
            lines = [json.dumps({"i": i, "pad": "x" * 50}).encode() for i in range(100)]
            path.write_bytes(b"\n".join(lines) + b"\n")
            self.webchat.WINDOW = 1000
            try:
                tail = self.webchat.Tail(path)
                seen = [json.loads(line)["i"] for _, line in tail.read()]
                while tail.start:
                    seen = [json.loads(line)["i"] for _, line in tail.older()] + seen
            finally:
                self.webchat.WINDOW = 32 << 20
            self.assertEqual(seen, list(range(100)))

    def test_loading_older_chunks_keeps_the_long_poll_and_the_turn_state(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            path = folder / "t.jsonl"
            items = []
            for index in range(40):
                items.append(record("user", f"u{index}", f"prompt {index} " + "x" * 100))
                items.append({"type": "assistant", "uuid": f"a{index}", "timestamp": "2026-12-08T10:00:01Z",
                              "message": {"content": [{"type": "text", "text": f"answer {index}"}],
                                          "stop_reason": "end_turn"}})
            path.write_text("".join(json.dumps(item) + "\n" for item in items))
            session = {"client": "claude", "transcript": str(path), "session": "s", "owner": None,
                       "home": str(folder), "cwd": "/", "title": ""}
            self.webchat.WINDOW = 3000
            try:
                app = self.webchat.App({"session": session, "delivery": "wait"}, folder,
                                       {"key": "claude-1-1", "nonce": "n"})
                app.log = lambda message: None
                app.load()
                first = app.events_since(0, -1, 0, True)
                self.assertTrue(first["has_older"])
                app.normalizer.busy = "live"
                shown = len(first["events"])
                before = min(event["ord"] for event in first["events"])
                while True:
                    page = app.older(before)
                    shown += len(page["events"])
                    if not page["has_older"]:
                        break
                    before = min(event["ord"] for event in page["events"])
            finally:
                self.webchat.WINDOW = 32 << 20
            self.assertEqual(shown, 80)
            self.assertEqual(app.normalizer.busy, "live")
            started = time.time()
            later = app.events_since(first["cursor"], first["sv"], 1, False)
            self.assertGreaterEqual(time.time() - started, 0.9)
            self.assertEqual((later["events"], later["cursor"]), ([], first["cursor"]))

    def test_an_older_chunk_leaves_live_codex_commands_alone(self):
        def item(payload, stamp="2026-12-08T10:00:00Z"):
            return {"timestamp": stamp, "type": "event_msg", "payload": payload}

        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            path = folder / "rollout.jsonl"
            old = [item({"type": "task_started"}),
                   item({"type": "item_completed", "item": {"type": "UserMessage", "id": "u1",
                                                            "content": [{"type": "text", "text": "[web #1] old"}]}})]
            old += [item({"type": "item_completed", "item": {"type": "AgentMessage", "id": f"m{index}",
                                                             "content": [{"type": "Text", "text": "x" * 300}]}})
                    for index in range(10)]
            old.append(item({"type": "task_complete"}))
            live = [item({"type": "task_started"}),
                    item({"type": "item_completed", "item": {"type": "UserMessage", "id": "u2",
                                                             "content": [{"type": "text", "text": "[web #2] now"}]}})]
            live += [item({"type": "item_completed", "item": {"type": "AgentMessage", "id": f"n{index}",
                                                              "content": [{"type": "Text", "text": "y" * 300}]}})
                     for index in range(4)]
            path.write_text("".join(json.dumps(record) + "\n" for record in old + live))
            session = {"client": "codex", "transcript": str(path), "session": THREAD, "owner": None,
                       "home": str(folder), "cwd": "/", "title": ""}
            self.webchat.WINDOW = 2500
            try:
                app = self.webchat.App({"session": session, "delivery": "native", "codex": None}, folder,
                                       {"key": "codex-x", "nonce": "n"})
                app.log = lambda message: None
                app.load()
                self.assertEqual(app.web_state(2), "delivered")
                self.assertTrue(app.normalizer.busy)
                before = min(app.events[key]["ord"] for _, key in app.order)
                while app.older(before)["has_older"]:
                    before = min(app.events[key]["ord"] for _, key in app.order)
            finally:
                self.webchat.WINDOW = 32 << 20
            self.assertEqual(app.web_state(1), "handled")
            self.assertEqual(app.web_state(2), "delivered")
            self.assertTrue(app.normalizer.busy)

    def test_codex_command_states_survive_a_restart_past_the_window(self):
        def item(payload):
            return {"timestamp": "2026-12-08T10:00:00Z", "type": "event_msg", "payload": payload}

        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            path = folder / "rollout.jsonl"
            records = [item({"type": "task_started"}),
                       item({"type": "item_completed", "item": {"type": "UserMessage", "id": "u1",
                                                                "content": [{"type": "text", "text": "[web #1] go"}]}}),
                       item({"type": "task_complete"})]
            records += [item({"type": "item_completed", "item": {"type": "AgentMessage", "id": f"m{index}",
                                                                 "content": [{"type": "Text", "text": "z" * 300}]}})
                        for index in range(20)]
            path.write_text("".join(json.dumps(record) + "\n" for record in records))
            (folder / "inbox.jsonl").write_text(json.dumps({"n": 1, "ts": 1, "text": "go", "peer": "x"}) + "\n")
            session = {"client": "codex", "transcript": str(path), "session": THREAD, "owner": None,
                       "home": str(folder), "cwd": "/", "title": ""}

            def server(window):
                self.webchat.WINDOW = window
                try:
                    app = self.webchat.App({"session": session, "delivery": "native", "codex": None}, folder,
                                           {"key": "codex-x", "nonce": "n"})
                    app.log = lambda message: None
                    app.load()
                    return app
                finally:
                    self.webchat.WINDOW = 32 << 20

            self.assertEqual(server(32 << 20).web_state(1), "handled")
            # A later server reads only the end of the grown rollout, without the echo, yet knows the state.
            again = server(3000)
            self.assertFalse(again.normalizer.echoes)
            self.assertEqual(again.web_state(1), "handled")
            read = [json.loads(line) for line in (folder / "delivery.jsonl").read_text().splitlines()]
            self.assertEqual([sorted(note) for note in read], [["echo", "ts"], ["handled", "ts"]])

    def test_moved_events_keep_one_place_in_the_order(self):
        with tempfile.TemporaryDirectory() as folder:
            session = {"client": "claude", "transcript": "", "session": "s", "owner": None, "home": folder}
            app = self.webchat.App({"session": session, "delivery": "wait"}, Path(folder), {"key": "k", "nonce": "n"})
            app.put({"key": "a", "ord": 5, "kind": "user", "text": "x"})
            app.put({"key": "b", "ord": 7, "kind": "user", "text": "y"})
            app.put({"key": "a", "ord": 9, "kind": "user", "text": "x"})
            self.assertEqual(app.order, [(7, "b"), (9, "a")])

    def test_a_result_read_before_its_call_folds_into_it(self):
        events, _ = self.feed("claude", [
            record("user", "r1", [{"type": "tool_result", "tool_use_id": "t9", "content": "late output"}]),
            record("assistant", "a1", [{"type": "tool_use", "id": "t9", "name": "Bash", "input": {"command": "x"}}]),
        ])
        by_key = {made["key"]: made for made in events}
        self.assertEqual(by_key["r1:0"]["kind"], "gone")
        self.assertEqual((by_key["a1:0"]["output"], by_key["a1:0"]["running"]), ("late output", False))

    def test_claude_records(self):
        secret = "sk-ant-SECRET"
        records = [
            {"type": "api-request-route", "credential": secret},
            {"type": "session-owner", "token": secret},
            record("user", "m1", "<command-name>/model</command-name>\n<command-args>opus</command-args>"),
            record("user", "m2", "meta text", isMeta=True),
            record("user", "s1", "sidechain", isSidechain=True),
            record("assistant", "a1", [{"type": "thinking", "thinking": "hmm", "signature": secret}]),
            record("assistant", "a2", [{"type": "thinking", "thinking": "", "signature": secret}]),
            record("assistant", "a3", [{"type": "text", "text": "Checking."}]),
            record("assistant", "a4", [{"type": "tool_use", "id": "t1", "name": "Read",
                                        "input": {"file_path": "/x/webchat.py"}}]),
            record("user", "r1", [{"type": "tool_result", "tool_use_id": "t1", "is_error": True,
                                   "content": [{"type": "text", "text": "no such file"}, {"type": "image"}]}]),
            record("user", "r2", [{"type": "tool_result", "tool_use_id": "elsewhere", "content": "orphan"}]),
            {"type": "attachment", "uuid": "q1", "timestamp": "2026-12-08T10:00:00Z",
             "attachment": {"type": "queued_command", "prompt": "typed while busy", "commandMode": "prompt",
                            "origin": {"kind": "human"}}},
            {"type": "attachment", "uuid": "q2", "timestamp": "2026-12-08T10:00:00Z",
             "attachment": {"type": "queued_command", "commandMode": "task-notification",
                            "prompt": "<task-notification><summary>Tests passed</summary></task-notification>"}},
            {"type": "attachment", "uuid": "q3", "attachment": {"type": "deferred_tools_record"}},
            {"type": "user", "uuid": "n1", "timestamp": "2026-12-08T10:00:00Z", "origin": {"kind": "task-notification"},
             "message": {"content": "<task-notification><summary>Background wait done</summary></task-notification>"}},
            {"type": "user", "uuid": "c1", "timestamp": "2026-12-08T10:00:00Z", "origin": {"kind": "auto-continuation"},
             "message": {"content": "Implement the plan"}},
            {"type": "system", "uuid": "b1", "subtype": "compact_boundary", "content": "Conversation compacted"},
            {"type": "user", "uuid": "cs", "isCompactSummary": True, "isVisibleInTranscriptOnly": True,
             "message": {"content": "This session is being continued from a previous conversation."}},
        ]
        events, normalizer = self.feed("claude", records)
        shown = [(event["kind"], event.get("text") or event.get("input") or event.get("output")) for event in events]
        self.assertEqual(shown, [
            ("system", "/model opus"), ("thinking", "hmm"), ("assistant", "Checking."),
            ("tool", "/x/webchat.py"), ("result", "orphan"), ("user", "typed while busy"),
            ("system", "Tests passed"), ("system", "Background wait done"), ("user", "Implement the plan"),
            ("system", "Conversation compacted."),
        ])
        tool = events[3]
        self.assertEqual((tool["output"], tool["is_error"], tool["running"], tool["dim"]),
                         ("no such file\n[image]", True, False, True))
        self.assertEqual(events[8]["via"], "auto-continuation")
        self.assertNotIn(secret, json.dumps(events))
        self.assertTrue(normalizer.busy)

    def test_codex_items(self):
        def item(payload):
            return {"timestamp": "2026-12-08T10:00:00.000Z", "type": "event_msg", "payload": payload}

        records = [
            item({"type": "task_started"}),
            item({"type": "item_completed", "item": {"type": "UserMessage", "id": "u1",
                                                     "content": [{"type": "text", "text": "[web #3] do it"}]}}),
            item({"type": "item_completed", "item": {"type": "Reasoning", "id": "r1", "summary_text": ["plan"],
                                                     "encrypted_content": "SECRET"}}),
            item({"type": "item_completed", "item": {"type": "Reasoning", "id": "r2", "summary_text": []}}),
            item({"type": "item_completed", "item": {"type": "CommandExecution", "id": "e1",
                                                     "command": ["/bin/zsh", "-lc", "make test"],
                                                     "aggregated_output": "FAIL", "exit_code": 2}}),
            item({"type": "item_completed", "item": {"type": "FileChange", "id": "f1", "status": "completed",
                                                     "changes": {"/a.py": {"unified_diff": "@@ -1 +1 @@"}}}}),
            item({"type": "item_completed", "item": {"type": "BrandNewThing", "id": "z1", "kind": "clock.sleep"}}),
            item({"type": "item_completed", "item": {"type": "AgentMessage", "id": "m1",
                                                     "content": [{"type": "Text", "text": "Done."}]}}),
            item({"type": "task_complete"}),
            item({"type": "turn_aborted", "reason": "interrupted"}),
        ]
        events, normalizer = self.feed("codex", records)
        by_kind = {}
        for made in events:
            by_kind.setdefault(made["kind"], []).append(made)
        self.assertEqual(by_kind["handled"][0]["n"], 3)
        self.assertEqual(by_kind["thinking"][0]["text"], "plan")
        self.assertEqual(len(by_kind["thinking"]), 1)
        command, change, unknown = by_kind["tool"]
        self.assertEqual((command["input"], command["output"], command["is_error"]), ("make test", "FAIL", True))
        self.assertIn("@@ -1 +1 @@", change["output"])
        self.assertEqual((unknown["name"], unknown["input"], unknown["dim"]), ("BrandNewThing", "clock.sleep", True))
        self.assertEqual(by_kind["assistant"][0]["text"], "Done.")
        self.assertIn("interrupted", by_kind["system"][0]["text"])
        self.assertNotIn("SECRET", json.dumps(events))
        self.assertFalse(normalizer.busy)
        self.assertNotIn("user", by_kind)
        self.assertFalse(normalizer.wanted(b'{"timestamp":"x","type":"event_msg","payload":{"type":"token_count"}}'))
        self.assertFalse(normalizer.wanted(b'{"timestamp":"x","type":"response_item","payload":{}}'))

    def test_codex_legacy_rollout(self):
        normalizer = self.webchat.Codex()
        normalizer.legacy = True
        records = [
            {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                  "content": [{"type": "input_text", "text": "<environment_context>"}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                  "content": [{"type": "input_text", "text": "fix it"}]}},
            {"type": "response_item", "payload": {"type": "function_call", "name": "shell", "call_id": "c1",
                                                  "arguments": json.dumps({"command": ["ls"]})}},
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1", "output": "a.py"}},
        ]
        events = {}
        for index, item in enumerate(records):
            for made in normalizer.feed(item, index):
                events[made["key"]] = made
        shown = [(made["kind"], made.get("text") or made.get("output")) for made in events.values()]
        self.assertEqual(shown, [("user", "fix it"), ("tool", "a.py")])

    def test_kimi_records(self):
        def loop(event):
            return {"type": "context.append_loop_event", "event": event, "time": 1796769091339}

        records = [
            {"type": "turn.prompt", "input": [{"type": "text", "text": "hi"}], "origin": {"kind": "user"},
             "promptId": "p1", "time": 1796769091339},
            loop({"type": "content.part", "stepUuid": "s1", "part": {"type": "think", "think": "hmm"}}),
            loop({"type": "content.part", "stepUuid": "s1", "part": {"type": "text", "text": "Part one. "}}),
            loop({"type": "content.part", "stepUuid": "s1", "part": {"type": "text", "text": "Part two."}}),
            loop({"type": "tool.call", "toolCallId": "k1", "name": "Bash", "args": {"command": "false"},
                  "display": {"kind": "command", "command": "false"}}),
            loop({"type": "tool.result", "toolCallId": "k1", "result": {"output": "exit 1", "isError": True}}),
            loop({"type": "tool.call", "toolCallId": "k2", "name": "Read", "args": ""}),
            {"type": "turn.prompt", "origin": {"kind": "task"}, "promptId": "p2", "time": 1796769091339,
             "input": [{"type": "text", "text": "<notification>\nTitle: Background process completed\n"
                                               "Severity: info\nwebchat wait completed.\n</notification>"}]},
            {"type": "turn.ended", "reason": "failed", "error": {"message": "quota"}, "time": 1796769091339},
            {"type": "usage.record", "time": 1796769091339},
        ]
        events, normalizer = self.feed("kimi", records)
        shown = [(made["kind"], made.get("text") or made.get("input")) for made in events]
        self.assertEqual(shown, [
            ("user", "hi"), ("thinking", "hmm"), ("assistant", "Part one. Part two."), ("tool", "false"),
            ("tool", ""), ("system", "Background process completed — webchat wait completed."),
            ("system", "Turn failed: quota"),
        ])
        self.assertEqual((events[3]["output"], events[3]["is_error"]), ("exit 1", True))
        self.assertTrue(events[4]["running"])
        self.assertFalse(normalizer.busy)

    def test_agy_records_and_window_boundary_folding(self):
        records = [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "created_at": "2026-12-09T15:00:00Z",
             "content": "<USER_REQUEST>\ninstall for agy\n</USER_REQUEST>\n"
                        "<ADDITIONAL_METADATA>\nThe current local time is now.\n</ADDITIONAL_METADATA>\n"
                        "<USER_SETTINGS_CHANGE>\nChanged model.\n</USER_SETTINGS_CHANGE>"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "created_at": "2026-12-09T15:00:01Z", "thinking": "Checking status.",
             "content": "Running checks.",
             "tool_calls": [
                 {"name": "run_command", "args": {"CommandLine": '"git status"', "WaitMsBeforeAsync": "5000"}},
                 {"name": "read_file", "args": {"Path": '"/repo/webchat/webchat.py"'}},
             ]},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE",
             "created_at": "2026-12-09T15:00:02Z",
             "content": "Created At: 2026-12-09T16:00:02+01:00\nCompleted At: 2026-12-09T16:00:03+01:00\nclean"},
            {"step_index": 3, "source": "MODEL", "type": "GENERIC", "status": "ERROR",
             "created_at": "2026-12-09T15:00:02Z", "content": "", "error": "file not found"},
            {"step_index": 4, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE",
             "created_at": "2026-12-09T15:00:04Z",
             "content": "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n<SYSTEM_MESSAGE>\n"
                        "[Message] timestamp=2026-12-09T15:00:04Z sender=conv/task-1 priority=HIGH "
                        "content=Task id \"conv/task-1\" finished with result:\nOK\nLog: file:///tmp/t.log\n"
                        "</SYSTEM_MESSAGE>"},
            {"step_index": 5, "source": "USER_IMPLICIT", "type": "USER_INPUT", "status": "DONE",
             "created_at": "2026-12-09T15:00:05Z", "content": "continue"},
            {"step_index": 6, "source": "SYSTEM", "type": "CHECKPOINT", "status": "DONE",
             "created_at": "2026-12-09T15:00:06Z"},
            {"step_index": 7, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "created_at": "2026-12-09T15:00:07Z", "content": "Finished."},
        ]
        events, normalizer = self.feed("agy", records)
        shown = [(made["kind"], made.get("text") or made.get("input")) for made in events]
        self.assertEqual(shown, [
            ("user", "install for agy"),
            ("thinking", "Checking status."),
            ("assistant", "Running checks."),
            ("tool", "git status"),
            ("tool", "/repo/webchat/webchat.py"),
            ("system", 'Task id "conv/task-1" finished with result: — OK'),
            ("user", "continue"),
            ("system", "Conversation compacted."),
            ("assistant", "Finished."),
        ])
        self.assertEqual((events[3]["output"], events[3]["is_error"], events[3]["running"], events[3]["dim"]),
                         ("clean", False, False, False))
        self.assertEqual((events[4]["output"], events[4]["is_error"], events[4]["dim"]),
                         ("file not found", True, True))
        self.assertEqual(events[6]["via"], "implicit")
        self.assertFalse(normalizer.busy)

        # A GENERIC result read after a window boundary folds into its PLANNER_RESPONSE when older lines load.
        folded, _ = self.feed("agy", [
            {"step_index": 12, "type": "GENERIC", "status": "DONE", "content": "Created At: now\nlate result"},
            {"step_index": 10, "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [
                {"name": "run_command", "args": {"CommandLine": "echo first"}},
                {"name": "run_command", "args": {"CommandLine": "echo second"}},
            ]},
        ])
        by_key = {made["key"]: made for made in folded}
        self.assertEqual(by_key["s:12"]["kind"], "gone")
        self.assertTrue(by_key["s:10:t:0"]["running"])
        self.assertEqual((by_key["s:10:t:1"]["output"], by_key["s:10:t:1"]["running"]), ("late result", False))

    def test_grok_host_and_acp_records(self):
        events, _ = self.feed("grok", [
            {"role": "user", "message": {"content": [{"type": "text", "text":
                "<timestamp>t</timestamp>\n<user_query>\ninstall for grok\n</user_query>"}]}},
            {"role": "user", "message": {"content": [{"type": "text", "text": "<system-reminder>\nskills\n</system-reminder>"}]}},
            {"role": "assistant", "message": {"content": [
                {"type": "thinking", "thinking": "Checking."},
                {"type": "text", "text": "Running."},
                {"type": "tool_use", "id": "t1", "name": "Shell", "input": {"command": "git status"}},
            ]}},
            {"role": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "clean"},
            ]}},
        ])
        shown = [(made["kind"], made.get("text") or made.get("input")) for made in events]
        self.assertEqual(shown, [
            ("user", "install for grok"),
            ("thinking", "Checking."),
            ("assistant", "Running."),
            ("tool", "git status"),
        ])
        self.assertEqual((events[3]["output"], events[3]["running"]), ("clean", False))

        def acp(kind, event_id, **update):
            return {"timestamp": 1700000000, "method": "session/update", "params": {
                "update": {"sessionUpdate": kind, **update},
                "_meta": {"eventId": event_id, "agentTimestampMs": 1700000000000},
            }}

        acp_events, _ = self.feed("grok", [
            acp("user_message_chunk", "s-1", content={"type": "text", "text": "hel"}),
            acp("user_message_chunk", "s-2", content={"type": "text", "text": "lo"}),
            acp("user_message_chunk", "s-4", content={"type": "text", "text": "!"}),
            acp("agent_thought_chunk", "s-5", content={"type": "text", "text": "think"}),
            acp("agent_message_chunk", "s-6", content={"type": "text", "text": "Hi"}),
            acp("agent_message_chunk", "s-7", content={"type": "text", "text": " there"}),
            acp("tool_call", "s-8", toolCallId="c1", title="Shell", status="pending", rawInput={"command": "ls"}),
            acp("tool_call_update", "s-9", toolCallId="c1", status="completed", rawOutput="ok"),
            acp("hook_execution", "s-10"),
            {"method": "_x.ai/session/update", "params": {"update": {"sessionUpdate": "hook_execution"},
                                                          "_meta": {"eventId": "s-11"}}},
        ])
        acp_shown = [(made["kind"], made.get("text") or made.get("input")) for made in acp_events]
        self.assertEqual(acp_shown, [
            ("user", "hello"),
            ("user", "!"),
            ("thinking", "think"),
            ("assistant", "Hi there"),
            ("tool", "ls"),
        ])
        self.assertEqual((acp_events[4]["output"], acp_events[4]["running"]), ("ok", False))

    def test_grok_cli_transcript_uses_the_cwd_marker_when_the_name_is_too_long(self):
        from urllib.parse import quote
        cwd = "/" + ("directory-" * 40)
        self.assertGreater(len(quote(cwd, safe="").encode()), 255)
        home = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(home, ignore_errors=True))
        group = home / "sessions" / "slug-hash"
        folder = group / SESSION
        folder.mkdir(parents=True)
        (group / ".cwd").write_text(cwd + "\n")
        (folder / "updates.jsonl").write_text("{}\n")
        (folder / "summary.json").write_text(json.dumps({"session_summary": "long path"}))
        found = self.webchat.grok_cli_transcript(home, cwd, SESSION)
        self.assertEqual(found, folder / "updates.jsonl")
        self.assertIsNone(self.webchat.grok_cli_transcript(home, "/short", SESSION))
        self.assertEqual(self.webchat.grok_title(home, SESSION, str(found)), "long path")


class PageTests(unittest.TestCase):
    def test_page_builds_no_markup_from_strings(self):
        source = (WEBCHAT / "page.js").read_text()
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                          "new Function", "setAttribute(\"on", ".style."):
            self.assertNotIn(forbidden, source)
        html = (WEBCHAT / "page.html").read_text()
        self.assertNotIn("<script>", html)
        self.assertNotIn("style=", html)

    def test_skill_files_have_no_user_paths_and_valid_front_matter(self):
        for path in WEBCHAT.rglob("*"):
            if path.is_file() and path.suffix in (".py", ".md", ".js", ".css", ".html", ".yaml"):
                self.assertNotIn("/home/", path.read_text(), path)
        front = (WEBCHAT / "SKILL.md").read_text().split("---\n")[1]
        self.assertIn("name: webchat\n", front)
        self.assertIn("disable-model-invocation: true\n", front)
        self.assertIn("allow_implicit_invocation: false", (WEBCHAT / "agents" / "openai.yaml").read_text())

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_hostile_markdown_renders_inert(self):
        harness = r"""
const page = require(process.argv[1]);
const made = [];
function element(tag) {
  const node = { tag, children: [], props: {} };
  made.push(node);
  return new Proxy(node, {
    get(target, name) {
      if (name === "appendChild") return (child) => (target.children.push(child), child);
      if (name === "setAttribute") return (key, value) => { target.props[key] = value; };
      if (name in target) return target[name];
      return target.props[name];
    },
    set(target, name, value) { target.props[name] = value; return true; },
  });
}
const doc = { createElement: element, createTextNode: (text) => ({ tag: "#text", text }) };
const text = "<img src=x onerror=alert(1)> **<script>alert(2)</script>** [x](javascript:alert(3)) " +
  "[ok](https://example.com/a) `<b>` https://example.org/b.\n```\n<iframe src=javascript:alert(4)>\n```";
page.render(doc, { kind: "assistant", text, key: "a" });
page.render(doc, { kind: "tool", name: "<svg onload=alert(5)>", input: "<img src=y onerror=alert(6)>",
                   output: "<script>alert(7)</script>", key: "t" });
page.render(doc, { kind: "web", n: 1, state: "queued", text: "<img src=z onerror=alert(8)>", key: "w" });
const allowed = new Set(["div", "p", "span", "strong", "em", "code", "pre", "a", "ul", "li", "details",
                         "summary", "h3", "h4", "h5", "h6"]);
const report = { tags: [...new Set(made.map((n) => n.tag))].filter((t) => !allowed.has(t)),
  handlers: made.flatMap((n) => Object.keys(n.props).filter((k) => /^on/i.test(k))),
  links: made.filter((n) => n.tag === "a").map((n) => n.props.href) };
console.log(JSON.stringify(report));
"""
        result = subprocess.run(["node", "-e", harness, str(WEBCHAT / "page.js")], capture_output=True, text=True,
                                timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["tags"], [])
        self.assertEqual(report["handlers"], [])
        self.assertEqual(report["links"], ["https://example.com/a", "https://example.org/b"])


if __name__ == "__main__":
    unittest.main()
