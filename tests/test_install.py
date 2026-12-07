import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import install
from scripts.build import ROOT, build


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "지하철 user's home"
        self.assets = Path(temp.name) / "release"
        self.payload, self.checksum = build(ROOT, self.assets)
        self.env = {"HOME": str(self.home), "USERPROFILE": str(self.home),
                    "XDG_DATA_HOME": str(self.home / ".local/share"), "LOCALAPPDATA": str(self.home / "local")}
        self.run_install = [sys.executable, str(ROOT / "install.py"), "--from-dir", str(self.assets),
                            "--on-demand", "--sessions", str(self.home / ".codex/sessions"),
                            "--db", str(self.home / "index.sqlite3")]

    def test_verified_install_with_no_sessions_then_repeat(self):
        with patch.dict(os.environ, self.env):
            for _ in range(2):
                result = subprocess.run(self.run_install, check=True, capture_output=True, text=True)
                self.assertIn("0 messages", result.stdout)
            skill = self.home / ".agents/skills/codex-recall/SKILL.md"
            self.assertTrue(skill.is_file())
            self.assertTrue((self.home / "index.sqlite3").is_file())
            self.assertFalse((self.home / "Library/LaunchAgents").exists())
            self.assertFalse((self.home / ".config/systemd").exists())

    def test_tampered_asset_and_unmanaged_command_are_preserved(self):
        with patch.dict(os.environ, self.env):
            self.payload.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                install.install(self.assets)
            self.assertFalse(self.home.exists())
            self.checksum.write_text(hashlib.sha256(b"changed").hexdigest() + "  codex-recall.pyz\n", encoding="ascii")
            target = self.home / ".local/bin" / (install.ASSET if os.name == "nt" else "codex-recall")
            target.parent.mkdir(parents=True)
            target.write_bytes(b"existing user command")
            with self.assertRaisesRegex(ValueError, "installed separately"):
                install.install(self.assets)
            self.assertEqual(target.read_bytes(), b"existing user command")
