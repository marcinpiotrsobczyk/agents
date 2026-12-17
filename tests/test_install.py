import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]


def proc_start(pid):
    data = Path(f"/proc/{pid}/stat").read_bytes()
    return int(data[data.rindex(b")") + 2:].split()[19])


class Sandbox(unittest.TestCase):
    """A copy of the repository and a stand-in home; nothing touches the real profiles or channels."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        for name in ("install.py", "channel.py", "PROTOCOL.md", "clients.py"):
            shutil.copyfile(REPO / name, self.repo / name)
        shutil.copytree(REPO / "skill", self.repo / "skill", symlinks=True)
        # Never the live data of this checkout: the mailbox and the tasks stay where they are.
        own = shutil.ignore_patterns("data", "__pycache__")
        for name in ("light-channel", "file-channel", "webchat"):
            shutil.copytree(REPO / name, self.repo / name, ignore=own)
        self.skill = self.repo / "skill"
        self.skills = {"channel": self.skill, "light-channel": self.repo / "light-channel",
                       "file-channel": self.repo / "file-channel", "webchat": self.repo / "webchat"}
        self.home = self.base / "home"
        self.home.mkdir()
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "KIMI_CODE_HOME", "VIBE_HOME",
                                   "ANTIGRAVITY_GEMINI_DIR", "QWEN_CONFIG_DIR", "GROK_HOME", "GROK_SESSION_ID",
                                   "CLAUDE_PID", "QWEN_PID", "CHANNEL_INSTALL_EXTRA_ROOTS")}
        self.env.update(HOME=str(self.home), CHANNEL_INSTALL_TEST_HOME=str(self.home))

    def install(self, *args, check=True):
        result = subprocess.run([sys.executable, self.repo / "install.py", *map(str, args)],
                                cwd=self.base, env=self.env, capture_output=True, text=True, timeout=10)
        if check:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def profile(self, path, *markers):
        root = self.home / path
        root.mkdir(parents=True)
        for marker in markers:
            (root / marker).touch()
        return root

    def snapshot(self):
        """Every path under the stand-in home, with symlink targets and file contents."""
        entries = []
        for top, dirs, files in os.walk(self.home):
            for name in dirs + files:
                path = Path(top) / name
                if path.is_symlink():
                    state = os.readlink(path)
                elif path.is_file():
                    state = path.read_bytes()
                else:
                    state = None
                entries.append((str(path), state))
        return sorted(entries)

    def assertLinked(self, root):
        for name, source in self.skills.items():
            link = root / "skills" / name
            self.assertTrue(link.is_symlink(), link)
            self.assertEqual(link.resolve(), source)
            self.assertTrue((link / "SKILL.md").is_file())

    def created(self, output):
        return [line for line in output.splitlines() if line.startswith("linked (")]


class InstallTests(Sandbox):
    def test_automatic_mode_uses_defaults_without_searching_home(self):
        main = self.profile(".claude", ".credentials.json")
        other = self.profile("profiles/.claude", "history.jsonl")
        deepest = self.profile("x/y/.claude", "history.jsonl")
        codex = self.profile(".codex")
        kimi = self.profile(".kimi-code")
        vibe = self.profile(".vibe")
        agy = self.profile(".gemini/config")
        qwen = self.profile(".qwen")
        grok = self.profile(".grok")
        project = self.profile("work/project/.claude")
        project_agy = self.profile("work/project/.gemini/config")
        project_qwen = self.profile("work/project/.qwen")
        project_grok = self.profile("work/project/.grok")
        too_deep = self.profile("a/b/c/.claude", ".credentials.json")
        result = self.install()
        for root in (main, codex, kimi, vibe, agy, qwen, grok):
            self.assertLinked(root)
        for root in (other, deepest, project, project_agy, project_qwen, project_grok, too_deep):
            self.assertFalse(os.path.lexists(root / "skills"))
        self.assertEqual(len(self.created(result.stdout)), 28)

    def test_bare_gemini_directory_without_config_is_ignored(self):
        gemini = self.profile(".gemini")
        codex = self.profile(".codex")
        result = self.install()
        self.assertLinked(codex)
        self.assertFalse(os.path.lexists(gemini / "skills"))
        self.assertFalse(os.path.lexists(gemini / "config"))
        self.assertEqual(len(self.created(result.stdout)), 4)

    def test_extra_roots_support_multiple_paths_and_spaces_without_markers(self):
        main = self.profile(".claude", "history.jsonl")
        extra = self.profile("profiles/custom")
        other = self.profile("another profile")
        self.env["CHANNEL_INSTALL_EXTRA_ROOTS"] = os.pathsep.join(("", str(extra), "", str(other), ""))
        result = self.install()
        for root in (main, extra, other):
            self.assertLinked(root)
        self.assertEqual(len(self.created(result.stdout)), 12)
        self.assertFalse(os.path.lexists(self.base / "skills"))

    def test_missing_extra_root_prevents_all_writes(self):
        self.profile(".codex")
        self.env["CHANNEL_INSTALL_EXTRA_ROOTS"] = str(self.home / "missing")
        before = self.snapshot()
        result = self.install(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("conflict (extra):", result.stdout)
        self.assertIn("Nothing was written", result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_environment_roots_need_no_marker(self):
        default_codex = self.profile(".codex")
        default_kimi = self.profile(".kimi-code")
        default_vibe = self.profile(".vibe")
        default_agy = self.profile(".gemini/config")
        default_qwen = self.profile(".qwen")
        default_grok = self.profile(".grok")
        claude = self.profile("custom-claude")
        codex = self.profile("custom-codex")
        kimi = self.profile("custom-kimi")
        vibe = self.profile("custom-vibe")
        agy = self.profile("custom-gemini/config")
        qwen = self.profile("custom-qwen")
        grok = self.profile("custom-grok")
        self.env.update(CLAUDE_CONFIG_DIR=str(claude), CODEX_HOME=str(codex),
                        KIMI_CODE_HOME=str(kimi), VIBE_HOME=str(vibe),
                        ANTIGRAVITY_GEMINI_DIR=str(self.home / "custom-gemini"),
                        QWEN_CONFIG_DIR=str(qwen), GROK_HOME=str(grok))
        self.install()
        self.assertLinked(claude)
        self.assertLinked(codex)
        self.assertLinked(kimi)
        self.assertLinked(vibe)
        self.assertLinked(agy)
        self.assertLinked(qwen)
        self.assertLinked(grok)
        self.assertFalse(os.path.lexists(default_codex / "skills"))
        self.assertFalse(os.path.lexists(default_kimi / "skills"))
        self.assertFalse(os.path.lexists(default_vibe / "skills"))
        self.assertFalse(os.path.lexists(default_agy / "skills"))
        self.assertFalse(os.path.lexists(default_qwen / "skills"))
        self.assertFalse(os.path.lexists(default_grok / "skills"))

    def test_explicit_roots_disable_autodetection(self):
        marked = self.profile(".claude", ".credentials.json")
        default_codex = self.profile(".codex")
        default_kimi = self.profile(".kimi-code")
        default_vibe = self.profile(".vibe")
        default_agy = self.profile(".gemini/config")
        default_qwen = self.profile(".qwen")
        default_grok = self.profile(".grok")
        configured = self.profile("configured", "history.jsonl")
        configured_agy = self.profile("configured-gemini/config")
        extra = self.profile("extra")
        self.env.update(CLAUDE_CONFIG_DIR=str(configured), CODEX_HOME=str(configured),
                        KIMI_CODE_HOME=str(configured), VIBE_HOME=str(configured),
                        ANTIGRAVITY_GEMINI_DIR=str(self.home / "configured-gemini"),
                        QWEN_CONFIG_DIR=str(configured), GROK_HOME=str(configured))
        self.env["CHANNEL_INSTALL_EXTRA_ROOTS"] = str(extra)
        for option in ("--claude", "--codex", "--kimi", "--vibe", "--agy", "--qwen", "--grok"):
            with self.subTest(option=option):
                clean = self.profile(f"clean{option}")
                result = self.install(option, clean)
                self.assertLinked(clean)
                self.assertEqual(len(self.created(result.stdout)), 4)
        for root in (marked, default_codex, default_kimi, default_vibe, default_agy, default_qwen, default_grok,
                     configured, configured_agy, extra):
            self.assertFalse(os.path.lexists(root / "skills"))

    def test_existing_webchat_entry_writes_nothing(self):
        clean = self.profile("clean")
        taken = self.profile("taken")
        (taken / "skills").mkdir()
        (taken / "skills" / "webchat").mkdir()
        before = self.snapshot()
        result = self.install("--claude", clean, "--kimi", taken, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"conflict (kimi): {taken / 'skills' / 'webchat'} is a directory", result.stdout)
        self.assertIn("Nothing was written", result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_conflicts_write_nothing(self):
        def install_from_files(link):
            link.mkdir()
            (link / "SKILL.md").write_text("old install\n")
            (link / "notes.txt").write_text("someone else's file\n")

        cases = {
            "directory": lambda link: link.mkdir(),
            "file-install": install_from_files,
            "foreign-symlink": lambda link: link.symlink_to(self.base, target_is_directory=True),
            "broken-symlink": lambda link: link.symlink_to(self.base / "missing"),
            "file": lambda link: link.write_text("x\n"),
        }
        for name, make in cases.items():
            with self.subTest(name=name):
                clean = self.profile(f"{name}/clean")
                taken = self.profile(f"{name}/taken")
                (taken / "skills").mkdir()
                make(taken / "skills" / "channel")
                before = self.snapshot()
                for extra in ((), ("--dry-run",)):
                    # The clean root comes first, so a write before the conflict check would show up.
                    result = self.install("--claude", clean, "--codex", taken, *extra, check=False)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"conflict (codex): {taken / 'skills' / 'channel'} is ", result.stdout)
                    self.assertIn("Nothing was written", result.stderr)
                    self.assertEqual(self.snapshot(), before)

    def test_unusable_roots_write_nothing(self):
        clean = self.profile("clean")
        blocked = self.profile("blocked")
        (blocked / "skills").write_text("x\n")
        missing = self.home / "missing"
        for root, reported, problem in ((blocked, blocked / "skills", "a file, not a directory"),
                                        (missing, missing, "not an existing directory")):
            with self.subTest(root=root):
                before = self.snapshot()
                result = self.install("--claude", clean, "--claude", root, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"conflict (claude): {reported} is {problem}", result.stdout)
                self.assertEqual(self.snapshot(), before)

    def test_second_run_is_a_noop(self):
        root = self.profile(".claude", "history.jsonl")
        self.install()
        link = root / "skills" / "channel"
        inode = os.lstat(link).st_ino
        before = self.snapshot()
        result = self.install()
        self.assertEqual(self.created(result.stdout), [])
        self.assertIn(f"already linked (claude): {link}", result.stdout)
        self.assertEqual(os.lstat(link).st_ino, inode)
        self.assertEqual(self.snapshot(), before)

    def test_materialize_installs_from_ephemeral_clone(self):
        store = self.base / "share" / "agents"
        grok = self.profile(".grok")
        result = self.install("--materialize", store, "--grok", grok)
        self.assertIn(f"materialized: {self.repo} -> {store}", result.stdout)
        self.skills = {"channel": store / "skill", "light-channel": store / "light-channel",
                       "file-channel": store / "file-channel", "webchat": store / "webchat"}
        self.assertLinked(grok)
        self.assertEqual(len(self.created(result.stdout)), 4)
        self.assertTrue((store / "channel.py").is_file())
        self.assertTrue((store / "clients.py").is_file())
        self.assertTrue((store / "channels").is_dir())
        self.assertTrue((store / "light-channel" / "light_channel.py").is_file())
        self.assertTrue((store / "light-channel" / "agents" / "openai.yaml").is_file())
        self.assertTrue((store / "file-channel" / "file_channel.py").is_file())
        self.assertTrue((store / "file-channel" / "data").is_dir())
        markers = [store / "channels" / "keep-me.txt", store / "light-channel" / "data" / "main.jsonl",
                   store / "file-channel" / "data" / "main" / "log.jsonl"]
        for marker in markers:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("data\n")
        stale = store / "file-channel" / "dropped.py"
        stale.write_text("a file an earlier version shipped\n")
        (self.repo / "skill" / "SKILL.md").write_text(
            (self.repo / "skill" / "SKILL.md").read_text() + "\n")
        # The clone's own data never travels: the copy keeps what its sessions wrote.
        (self.repo / "file-channel" / "data" / "main").mkdir(parents=True)
        (self.repo / "file-channel" / "data" / "main" / "log.jsonl").write_text("from the clone\n")
        result = self.install("--materialize", store, "--grok", grok)
        self.assertIn("already linked (grok)", result.stdout)
        for marker in markers:
            self.assertEqual(marker.read_text(), "data\n")
        self.assertFalse(stale.exists())
        # Every script of the copy finds the client table there, through the client's link.
        for script, args in ((grok / "skills" / "channel" / "channel.py", ("rules", "grok")),
                             (grok / "skills" / "light-channel" / "light_channel.py", ("rules", "grok")),
                             (grok / "skills" / "file-channel" / "file_channel.py", ("tasks",))):
            ran = subprocess.run([sys.executable, script, *args], cwd=self.base, env=self.env,
                                 capture_output=True, text=True, timeout=10)
            self.assertEqual(ran.returncode, 0, ran.stderr)

    def test_materialize_dry_run_lists_every_skill_and_writes_nothing(self):
        store = self.base / "share" / "agents"
        grok = self.profile(".grok")
        before = self.snapshot()
        result = self.install("--dry-run", "--materialize", store, "--grok", grok)
        self.assertIn(f"would materialize: {self.repo} -> {store}", result.stdout)
        for name, directory in (("channel", "skill"), ("light-channel", "light-channel"),
                                ("file-channel", "file-channel"), ("webchat", "webchat")):
            self.assertIn(f"would link (grok): {grok / 'skills' / name} -> {store / directory}", result.stdout)
        self.assertFalse(store.exists())
        self.assertEqual(self.snapshot(), before)

    def test_every_skill_needs_its_skill_file(self):
        root = self.profile(".claude", "history.jsonl")
        (self.repo / "light-channel" / "SKILL.md").unlink()
        result = self.install(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(self.repo / "light-channel" / "SKILL.md"), result.stderr)
        self.assertFalse(os.path.lexists(root / "skills"))

    def test_same_root_from_multiple_sources_links_each_skill_once(self):
        root = self.profile(".claude", "history.jsonl")
        self.env["CLAUDE_CONFIG_DIR"] = str(root)
        self.env["CHANNEL_INSTALL_EXTRA_ROOTS"] = os.pathsep.join((str(root), str(root)))
        self.assertEqual(len(self.created(self.install().stdout)), 4)
        self.assertLinked(root)

    def test_dry_run_lists_plan_and_writes_nothing(self):
        root = self.profile(".claude", "history.jsonl")
        before = self.snapshot()
        result = self.install("--dry-run")
        self.assertIn(f"would link (claude): {root / 'skills' / 'channel'} -> {self.skill}", result.stdout)
        self.assertIn(f"would link (claude): {root / 'skills' / 'light-channel'} -> {self.skills['light-channel']}",
                      result.stdout)
        self.assertIn(f"would link (claude): {root / 'skills' / 'webchat'} -> {self.skills['webchat']}", result.stdout)
        self.assertEqual(self.created(result.stdout), [])
        self.assertEqual(self.snapshot(), before)

    def test_no_profiles_found(self):
        root = self.profile(".claude")
        gemini = self.profile(".gemini")
        self.env["CHANNEL_INSTALL_EXTRA_ROOTS"] = os.pathsep
        result = self.install(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--claude ROOT, --codex ROOT, --kimi ROOT, --vibe ROOT, --agy ROOT, --qwen ROOT"
                      " or --grok ROOT", result.stderr)
        self.assertFalse(os.path.lexists(root / "skills"))
        self.assertFalse(os.path.lexists(gemini / "config"))


class UninstallTests(Sandbox):
    def links(self, root):
        skills = root / "skills"
        return sorted(path.name for path in skills.iterdir() if path.is_symlink()) if skills.is_dir() else []

    def removed(self, output):
        return [line for line in output.splitlines() if line.startswith("unlinked (")]

    def test_uninstall_removes_every_link_and_a_second_run_is_a_noop(self):
        claude = self.profile(".claude", "history.jsonl")
        codex = self.profile(".codex")
        self.profile(".vibe")
        empty = self.snapshot()
        self.install()
        result = self.install("--uninstall")
        self.assertEqual(len(self.removed(result.stdout)), 12)
        self.assertIn(f"unlinked (claude): {claude / 'skills' / 'light-channel'}", result.stdout)
        for root in (claude, codex):
            self.assertEqual(list((root / "skills").iterdir()), [])
        after = self.snapshot()
        self.assertEqual([entry for entry in after if not entry[0].endswith("/skills")], empty)
        result = self.install("--uninstall")
        self.assertEqual(self.removed(result.stdout), [])
        self.assertIn("Nothing to uninstall", result.stdout)
        self.assertEqual(self.snapshot(), after)
        self.install()
        self.assertLinked(claude)

    def test_uninstall_works_only_in_the_listed_roots(self):
        marked = self.profile(".claude", "history.jsonl")
        first = self.profile("first")
        second = self.profile("second")
        self.install()
        self.install("--claude", first, "--codex", second)
        result = self.install("--uninstall", "--codex", second)
        self.assertEqual(len(self.removed(result.stdout)), 4)
        self.assertEqual(self.links(second), [])
        self.assertLinked(first)
        self.assertLinked(marked)

    def test_uninstall_leaves_what_the_installer_did_not_link(self):
        root = self.profile("taken")
        skills = root / "skills"
        skills.mkdir()
        (skills / "channel").mkdir()
        (skills / "channel" / "SKILL.md").write_text("someone else's skill\n")
        (skills / "light-channel").write_text("x\n")
        (skills / "webchat").symlink_to(self.base / "elsewhere" / "webchat")
        (skills / "other").mkdir()
        (skills / "outside").symlink_to(self.base, target_is_directory=True)
        # A link to something deeper in the repository is not one the installer makes.
        (skills / "deep").symlink_to(self.repo / "skill" / "agents", target_is_directory=True)
        before = self.snapshot()
        result = self.install("--uninstall", "--kimi", root)
        self.assertEqual(self.removed(result.stdout), [])
        self.assertIn(f"kept (kimi): {skills / 'channel'} is a directory", result.stdout)
        self.assertIn(f"kept (kimi): {skills / 'light-channel'} is a file", result.stdout)
        self.assertIn(f"kept (kimi): {skills / 'webchat'} is a symlink to ", result.stdout)
        for name in ("other", "outside", "deep"):
            self.assertNotIn(str(skills / name), result.stdout)
        self.assertIn("Nothing to uninstall", result.stdout)
        self.assertEqual(self.snapshot(), before)

    def test_uninstall_removes_the_link_to_a_skill_that_was_renamed(self):
        root = self.profile(".claude", "history.jsonl")
        self.install()
        stale = root / "skills" / "channels2"
        stale.symlink_to(self.repo / "channels2", target_is_directory=True)
        self.assertFalse(stale.exists())
        result = self.install("--uninstall")
        self.assertIn(f"unlinked (claude): {stale}", result.stdout)
        self.assertEqual(len(self.removed(result.stdout)), 5)
        self.assertFalse(os.path.lexists(stale))

    def test_uninstall_dry_run_lists_the_links_and_writes_nothing(self):
        root = self.profile(".claude", "history.jsonl")
        self.install()
        before = self.snapshot()
        result = self.install("--uninstall", "--dry-run")
        for name, source in self.skills.items():
            self.assertIn(f"would unlink (claude): {root / 'skills' / name} -> {source}", result.stdout)
        self.assertEqual(self.removed(result.stdout), [])
        self.assertEqual(self.snapshot(), before)

    def test_uninstall_removes_links_to_the_materialized_copy_and_keeps_the_copy(self):
        for case in ("named", "default"):
            with self.subTest(case=case):
                store = self.base / case / "agents"
                grok = self.profile(f"{case}/.grok")
                if case == "named":
                    where = ("--materialize", store)
                else:
                    # The copy in its default place is found without being named.
                    where = ()
                    self.env["CHANNEL_INSTALL_MATERIALIZE"] = str(store)
                self.install("--materialize", store, "--grok", grok)
                self.assertEqual(len(self.links(grok)), 4)
                marker = store / "light-channel" / "data" / "main.jsonl"
                marker.write_text("data\n")
                result = self.install("--uninstall", *where, "--grok", grok)
                self.assertEqual(len(self.removed(result.stdout)), 4)
                self.assertEqual(self.links(grok), [])
                self.assertIn(f"left in place: {store}", result.stdout)
                self.assertEqual(marker.read_text(), "data\n")
                self.assertTrue((store / "skill" / "SKILL.md").is_file())

    def test_uninstall_never_makes_the_copy(self):
        root = self.profile(".claude", "history.jsonl")
        store = self.base / "share" / "agents"
        self.install()
        result = self.install("--uninstall", "--materialize", store)
        self.assertEqual(len(self.removed(result.stdout)), 4)
        self.assertFalse(store.exists())
        self.assertNotIn("left in place", result.stdout)
        self.assertEqual(self.links(root), [])

    def test_uninstall_needs_no_skill_files_and_no_profile(self):
        shutil.rmtree(self.repo / "light-channel")
        result = self.install("--uninstall")
        self.assertIn("Nothing to uninstall", result.stdout)
        root = self.profile(".codex")
        (root / "skills").mkdir()
        (root / "skills" / "light-channel").symlink_to(self.repo / "light-channel")
        result = self.install("--uninstall")
        self.assertEqual(len(self.removed(result.stdout)), 1)
        self.assertEqual(self.links(root), [])


class SkillTests(Sandbox):
    def test_repository_skill_layout(self):
        skill = REPO / "skill"
        manifest = skill / "SKILL.md"
        self.assertFalse(manifest.is_symlink())
        text = manifest.read_text()
        self.assertTrue(text.startswith("---\n"))
        front = text.split("---\n")[1]
        self.assertIn("name: channel\n", front)
        self.assertIn("disable-model-invocation: true\n", front)
        self.assertRegex(front, r"(?m)^description: \S")
        for name in ("PROTOCOL.md", "channel.py"):
            self.assertEqual(os.readlink(skill / name), f"../{name}")
            self.assertEqual((skill / name).resolve(), REPO / name)
        self.assertIn("allow_implicit_invocation: false", (skill / "agents" / "openai.yaml").read_text())

    def join(self, script, agent, cwd, *args, **env):
        result = subprocess.run([sys.executable, script, "join", agent, *args], cwd=cwd,
                                env={**self.env, **env}, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        return dict(line.split("=", 1) for line in result.stdout.splitlines()
                    if line.startswith(("CHANNEL=", "SENDER=")))

    @unittest.skipUnless(Path("/proc/self/cwd").exists(), "Claude session lookup requires Linux")
    def test_clients_share_one_channel_through_their_links(self):
        claude = self.profile(".claude", ".credentials.json")
        codex = self.profile(".codex")
        kimi = self.profile(".kimi-code")
        vibe = self.profile(".vibe")
        agy = self.profile(".gemini/config")
        qwen = self.profile(".qwen")
        grok = self.profile(".grok")
        self.install()
        session = self.base / "session"
        session.mkdir()
        first = self.join(codex / "skills" / "channel" / "channel.py", "codex", session, "--new", "test")
        # Give the Claude and Qwen CLIs a live process whose startup directory is the session directory.
        with subprocess.Popen([sys.executable, "-c", "input()"], cwd=session, stdin=subprocess.PIPE) as process:
            try:
                second = self.join(claude / "skills" / "channel" / "channel.py", "claude", self.base,
                                   CLAUDE_PID=str(process.pid))
                seventh = self.join(qwen / "skills" / "channel" / "channel.py", "qwen", self.base,
                                    QWEN_PID=str(process.pid))
            finally:
                process.terminate()
        third = self.join(kimi / "skills" / "channel" / "channel.py", "kimi", session)
        fourth = self.join(vibe / "skills" / "channel" / "channel.py", "vibe", session)
        fifth = self.join(agy / "skills" / "channel" / "channel.py", "agy", session)
        sixth = self.join(self.skill / "channel.py", "codex", session)
        (grok / "active_sessions.json").write_text(json.dumps([{
            "session_id": "11111111-2222-3333-4444-555555555555",
            "pid": os.getpid(), "pid_start": proc_start(os.getpid()), "cwd": str(session),
        }]))
        eighth = self.join(grok / "skills" / "channel" / "channel.py", "grok", self.base, GROK_HOME=str(grok))
        for joined in (second, third, fourth, fifth, sixth, seventh, eighth):
            self.assertEqual(first["CHANNEL"], joined["CHANNEL"])
        self.assertEqual(Path(first["CHANNEL"]).parent.parent, self.repo / "channels")
        for stray in (self.skill / "channels", session / "channels"):
            self.assertFalse(os.path.lexists(stray), stray)
