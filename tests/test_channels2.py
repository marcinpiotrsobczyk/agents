import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "channels2" / "channels2.py"


class Channels2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "data"
        self.ws = Path(self.tmp.name) / "project"
        self.ws.mkdir()
        self.env = {**os.environ, "CHANNELS2_ROOT": str(self.root)}

    def run_cli(self, *args, stdin=None, check=True):
        res = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=self.ws,
            env=self.env,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if check:
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return res

    def test_multiline_markdown_preserved_and_cursor_auto_advances(self):
        payload = "Here is the traceback:\n\n```python\ndef foo():\n\treturn 1 / 0\n```\n\nWhy does it fail?"
        out = self.run_cli("send", "claude", stdin=payload).stdout
        self.assertIn("Sent #1 to main", out)

        # Sender does not see their own message on read.
        self.assertIn("No unread messages", self.run_cli("read", "claude").stdout)

        # Peek does not advance cursor.
        peek = self.run_cli("read", "agy", "--peek").stdout
        self.assertIn("def foo():\n\treturn 1 / 0", peek)
        self.assertIn("from `claude` -> `*`", peek)

        # Real read returns full markdown and advances cursor.
        read1 = self.run_cli("read", "agy").stdout
        self.assertIn(payload, read1)
        self.assertIn("No unread messages", self.run_cli("read", "agy").stdout)

        # --all still shows history without moving cursor.
        all_out = self.run_cli("read", "agy", "--all").stdout
        self.assertIn(payload, all_out)

    def test_targeted_to_and_topics(self):
        self.run_cli("send", "agy", "--to", "codex", "Only for codex")
        self.run_cli("send", "agy", "--topic", "review", "In review topic")

        self.assertIn("No unread messages", self.run_cli("read", "claude").stdout)
        self.assertIn("Only for codex", self.run_cli("read", "codex").stdout)
        self.assertIn("In review topic", self.run_cli("read", "claude", "--topic", "review").stdout)

    def test_wait_wakes_on_incoming_message(self):
        def delayed_send():
            time.sleep(0.4)
            self.run_cli("send", "claude", "Wake up agy!")

        t = threading.Thread(target=delayed_send, daemon=True)
        t.start()
        res = self.run_cli("wait", "agy", "--timeout", "5")
        t.join(timeout=2)
        self.assertIn("Wake up agy!", res.stdout)
        self.assertIn("No unread messages", self.run_cli("read", "agy").stdout)

    def test_clear_archives_topic(self):
        self.run_cli("send", "claude", "Old message")
        out = self.run_cli("clear").stdout
        self.assertIn("Archived main", out)
        self.assertIn("No unread messages", self.run_cli("read", "agy").stdout)


if __name__ == "__main__":
    unittest.main()
