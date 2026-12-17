import argparse
import importlib.util
from pathlib import Path
import re
import unittest


REPO = Path(__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location("clients", REPO / "clients.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


clients = load()


class ClientTableTests(unittest.TestCase):
    def test_every_row_is_complete(self):
        self.assertEqual(list(clients.CLIENTS), ["claude", "codex", "kimi", "vibe", "agy", "qwen", "grok"])
        for key, row in clients.CLIENTS.items():
            with self.subTest(client=key):
                self.assertRegex(key, r"^[a-z]+$")
                self.assertEqual(row._fields, ("name", "background", "sandbox", "subagents", "pid_var", "invoke",
                                               "home_env", "home_dir", "home_sub", "markers", "root_help"))
                for field in ("name", "invoke", "home_env", "home_dir", "root_help"):
                    self.assertTrue(isinstance(getattr(row, field), str) and getattr(row, field), field)
                for field in ("background", "sandbox", "subagents", "pid_var"):
                    value = getattr(row, field)
                    self.assertTrue(value is None or (isinstance(value, str) and value), field)
                self.assertIsInstance(row.home_sub, str)
                self.assertIsInstance(row.markers, tuple)
                self.assertEqual(row.invoke.count("{skill}"), 1)
                self.assertTrue(row.home_dir.startswith("."))
                self.assertRegex(row.home_env, r"^[A-Z_]+$")
                self.assertRegex(row.root_help, r"^an? ")
        names = [row.name for row in clients.CLIENTS.values()]
        self.assertEqual(len(set(names)), len(names))

    def test_parse_and_outside_sandbox(self):
        self.assertEqual(clients.parse("kimi"), "kimi")
        with self.assertRaises(argparse.ArgumentTypeError) as caught:
            clients.parse("Kimi")
        self.assertEqual(str(caught.exception),
                         "Unknown client. Use one of: claude (Claude Code), codex (Codex), kimi (Kimi Code),"
                         " vibe (Vibe), agy (Antigravity), qwen (Qwen Code), grok (Grok).")
        self.assertEqual(clients.outside_sandbox("agy"), "outside the sandbox (`BypassSandbox: true`)")
        self.assertEqual(clients.outside_sandbox("codex"), "outside the sandbox (escalated permissions)")
        for key in ("kimi", "reviewer", "", None):
            self.assertEqual(clients.outside_sandbox(key), "outside the sandbox")

    def test_readme_table_has_the_same_clients(self):
        section = (REPO / "README.md").read_text().split("## Supported clients\n")[1].split("\n## ")[0]
        rows = [[cell.strip() for cell in line.strip("|").split("|")]
                for line in section.splitlines() if line.startswith("| `")]
        self.assertEqual([row[0].strip("`") for row in rows], list(clients.CLIENTS))
        served = set(re.findall(r'"([a-z]+)": resolve_', (REPO / "webchat" / "webchat.py").read_text()
                                .split("RESOLVERS = {")[1].split("}")[0]))
        self.assertTrue(served)
        for (key, name, home, invoke, background, webchat), row in zip(rows, clients.CLIENTS.values()):
            with self.subTest(client=key):
                self.assertEqual(name, row.name)
                self.assertEqual(invoke, f"`{row.invoke.format(skill='channel')}`")
                self.assertEqual(background, "yes" if row.background else "no")
                self.assertEqual(webchat, "yes" if key.strip("`") in served else "no")
                sub = f"/{row.home_sub}" if row.home_sub else ""
                self.assertIn(f"`${row.home_env}{sub}`", home)
                self.assertIn(f"`~/{row.home_dir}{sub}`", home)
                for marker in row.markers:
                    self.assertIn(f"`{marker}`", home)
                self.assertEqual("if it holds" in home, bool(row.markers))

    def test_no_skill_file_names_a_client_or_its_mechanism(self):
        skills = sorted(REPO.glob("*/SKILL.md"))
        self.assertEqual([path.parent.name for path in skills], ["file-channel", "light-channel", "skill", "webchat"])
        words = {"run_in_background", "WaitMsBeforeAsync", "block_until_ms", "BypassSandbox", "escalated",
                 "invoke_subagent", "spawn_subagent"}
        for row in clients.CLIENTS.values():
            words.add(row.name)
            words.update(value for value in (row.background, row.sandbox, row.subagents, row.pid_var, row.home_env)
                         if value)
        for path in skills:
            text = path.read_text()
            for word in sorted(words):
                self.assertNotIn(word, text, f"{path.parent.name}/SKILL.md names {word!r}; that belongs in clients.py")

    def test_no_script_keeps_a_table_of_its_own(self):
        # A client's display name in a script means a fact about clients has been written down twice. The names
        # left are those of code that exists for one client only: webchat's resolvers and normalizers, and the
        # places where the channel finds a session directory.
        allowed = {"channel.py": {"Grok"},
                   "webchat/webchat.py": {"Claude Code", "Codex", "Kimi Code", "Antigravity", "Qwen Code", "Grok"},
                   "light-channel/light_channel.py": set(), "file-channel/file_channel.py": set(),
                   "install.py": set()}
        for name, known in allowed.items():
            text = (REPO / name).read_text()
            found = {row.name for row in clients.CLIENTS.values() if re.search(rf"\b{row.name}\b", text)}
            self.assertEqual(found - known, set(), name)
            for word in ("run_in_background", "WaitMsBeforeAsync", "block_until_ms", "BypassSandbox", "escalated"):
                self.assertNotIn(word, text, name)


if __name__ == "__main__":
    unittest.main()
