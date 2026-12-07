import os
from contextlib import ExitStack
import plistlib
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codex_recall import automation as auto


class AutomationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.entry = self.home / "install dir" / "codex-recall.pyz"
        self.entry.parent.mkdir()
        self.entry.touch()
        self.sessions = self.home / "history 'sample'"
        self.database = self.home / "my $% data" / "index.sqlite3"
        self.database.parent.mkdir()
        self.database.write_bytes(b"private index contents")
        homedir = patch("pathlib.Path.home", return_value=self.home)
        homedir.start()
        self.addCleanup(homedir.stop)
        xdg = patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.home / ".config")})
        xdg.start()
        self.addCleanup(xdg.stop)

    def setup_cli(self):
        return auto.setup(self.entry, self.sessions, self.database)

    def mac(self, active=False, fail_once=False):
        self.active = active
        self.changes = []

        def run(cmd, *args, check=True, output=False):
            nonlocal fail_once
            self.assertEqual(cmd, "launchctl")
            code, data = 0, ""
            if args[0] == "print":
                if args[1].endswith("/" + auto.LABEL):
                    code = 0 if self.active else 1
                    if self.active:
                        data = f"\tpath = {auto._launch_path()}\n"
            elif args[0] == "bootstrap":
                self.assertFalse(self.active)
                self.changes.append(args[0])
                if fail_once:
                    fail_once = False
                    raise RuntimeError("bootstrap failed")
                self.assertTrue(Path(args[2]).is_file())
                self.active = True
            elif args[0] == "bootout":
                self.assertTrue(self.active)
                self.changes.append(args[0])
                self.active = False
            else:
                self.fail(f"unexpected launchctl arguments: {args}")
            if check:
                self.assertEqual(code, 0)
            return subprocess.CompletedProcess([cmd, *args], code, data, "")

        self.addCleanup(patch.stopall)
        patch.object(auto.sys, "platform", "darwin").start()
        patch.object(auto, "_command", side_effect=run).start()
        # Also permits mocking macOS on Windows without assuming os.getuid.
        patch.object(auto, "_gui", return_value="gui/501").start()

    def test_macos_setup_updates_known_prototype_and_teardown_preserves_data(self):
        self.mac(active=True)
        plist = auto._launch_path()
        original_argv = [str(self.home / ".local/bin/codex-recall"), "--sync"]
        plist.parent.mkdir(parents=True)
        plist.write_bytes(plistlib.dumps(auto._launch_plist(original_argv)))
        auto.teardown()
        self.assertTrue(self.active)
        self.assertTrue(plist.is_file())
        self.setup_cli()
        installed = plistlib.loads(plist.read_bytes())
        self.assertEqual(installed["ProgramArguments"], [
            sys.executable, str(self.entry), "--sessions", str(self.sessions),
            "--db", str(self.database), "sync",
        ])
        self.assertEqual(installed["StartInterval"], 15)
        self.assertEqual(self.changes, ["bootout", "bootstrap"])

        self.setup_cli()
        self.assertEqual(self.changes, ["bootout", "bootstrap"])
        sibling = auto._skill_path().parent / "notes.md"
        sibling.write_text("personal notes")
        auto.teardown()
        auto.teardown()
        self.assertFalse(self.active)
        self.assertFalse(plist.exists())
        self.assertFalse(auto._skill_path().exists())
        self.assertEqual(sibling.read_text(), "personal notes")
        self.assertEqual(self.database.read_bytes(), b"private index contents")

    def test_failed_bootstrap_restores_prior_service(self):
        self.mac(active=True, fail_once=True)
        plist = auto._launch_path()
        plist.parent.mkdir(parents=True)
        original = plistlib.dumps(auto._launch_plist([str(self.home / ".local/bin/codex-recall"), "--sync"]))
        plist.write_bytes(original)
        with self.assertRaisesRegex(RuntimeError, "bootstrap failed"):
            self.setup_cli()
        self.assertEqual(plist.read_bytes(), original)
        self.assertTrue(self.active)
        self.assertFalse(auto._skill_path().exists())

    def test_existing_unrelated_configuration_is_preserved(self):
        self.mac()
        plist = auto._launch_path()
        plist.parent.mkdir(parents=True)
        original = plistlib.dumps({"Label": auto.LABEL, "ProgramArguments": ["/bin/echo", "unrelated"]})
        plist.write_bytes(original)
        with self.assertRaises(FileExistsError):
            self.setup_cli()
        self.assertEqual(self.changes, [])
        self.assertEqual(plist.read_bytes(), original)
        self.assertFalse(auto._skill_path().exists())

        skill = auto._skill_path()
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text("my skill")
        with self.assertRaises(FileExistsError):
            self.setup_cli()
        auto.teardown()
        self.assertEqual(skill.read_text(), "my skill")
        self.assertEqual(plist.read_bytes(), original)

    def test_linux_without_systemd_registers_only_on_demand_skill(self):
        with patch.object(auto.sys, "platform", "linux"), patch.object(auto, "_systemd_available", return_value=False):
            message = self.setup_cli()
            self.assertIn("on demand", message)
            self.assertFalse(auto._unit_dir().exists())
            content = auto._skill_path().read_text(encoding="utf-8")
            line = next(line for line in content.splitlines() if "--other-sessions" in line)
            if os.name != "nt":
                self.assertEqual(shlex.split(line), [
                    sys.executable, str(self.entry), "--sessions", str(self.sessions), "--db",
                    str(self.database), "search", "--other-sessions", "--", "distinctive phrase",
                ])
            auto.teardown()
            self.assertFalse(auto._skill_path().exists())

    def test_linux_service_and_timer_lifecycle(self):
        self.ticking = False
        actions = []

        def systemctl(*args, check=True, output=False):
            code, data = 0, ""
            if args[0] == "show":
                path = auto._unit_dir() / args[-1]
                data = str(path) if path.is_file() else ""
            elif args[0] in ("is-enabled", "is-active"):
                code = 0 if self.ticking and args[-1] == auto.TIMER else 1
            elif args[0] == "enable":
                self.ticking = True
                actions.append(args[0])
            elif args[0] == "disable":
                self.ticking = False
                actions.append(args[0])
            elif args[0] == "daemon-reload":
                actions.append(args[0])
            else:
                self.fail(f"unexpected systemctl arguments: {args}")
            return subprocess.CompletedProcess(args, code, data, "")

        with ExitStack() as patches:
            patches.enter_context(patch.object(auto.sys, "platform", "linux"))
            patches.enter_context(patch.object(auto, "_systemd_available", return_value=True))
            patches.enter_context(patch.object(auto, "_systemctl", side_effect=systemctl))
            self.setup_cli()
            service = (auto._unit_dir() / auto.SERVICE).read_text(encoding="utf-8")
            self.assertIn('"$', auto._unit_arg('$'))
            self.assertIn('my \\"$$$$', auto._unit_arg('my "$$ test'))
            self.assertIn('$$%% data', service)
            self.assertIn(auto._unit_arg(str(self.entry)), service)
            self.assertIn("OnUnitInactiveSec=15s", (auto._unit_dir() / auto.TIMER).read_text())
            self.assertTrue(self.ticking)
            self.setup_cli()
            self.assertEqual(actions, ["daemon-reload", "enable"])
            auto.teardown()
            auto.teardown()
            self.assertFalse(self.ticking)
            self.assertEqual(actions, ["daemon-reload", "enable", "disable", "daemon-reload"])
            self.assertFalse((auto._unit_dir() / auto.TIMER).exists())
            self.assertFalse((auto._unit_dir() / auto.SERVICE).exists())

    def test_on_demand_leaves_existing_scheduler_untouched(self):
        self.mac(active=True)
        plist = auto._launch_path()
        plist.parent.mkdir(parents=True)
        original = b"other local job"
        plist.write_bytes(original)
        message = auto.setup(self.entry, self.sessions, self.database, background=False)
        self.assertIn("on demand", message)
        self.assertTrue(auto._skill_path().exists())
        self.assertEqual(plist.read_bytes(), original)
        self.assertEqual(self.changes, [])
        self.assertTrue(self.active)

    def test_unmanaged_skill_symlink_left_in_place(self):
        external = self.home / "another skill"
        external.mkdir()
        skill = auto._skill_path()
        skill.parent.parent.mkdir(parents=True)
        try:
            skill.parent.symlink_to(external, target_is_directory=True)
        except OSError:
            self.skipTest("directory symlinks unavailable")
        with patch.object(auto.sys, "platform", "linux"), patch.object(auto, "_systemd_available", return_value=False):
            with self.assertRaises(FileExistsError):
                self.setup_cli()
            auto.teardown()
        self.assertTrue(skill.parent.is_symlink())
        self.assertEqual(list(external.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
