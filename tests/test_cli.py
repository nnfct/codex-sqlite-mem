import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codex_recall.cli import data_directory
from scripts.build import ROOT


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.sessions = self.home / "my sessions"
        self.sessions.mkdir()
        self.database = self.home / "data" / "index.sqlite3"
        self.log = self.sessions / "rollout-00000000-0000-0000-0000-000000000001.jsonl"

    def append(self, role, text):
        kind = "input_text" if role == "user" else "output_text"
        item = {"type": "response_item", "timestamp": "2026-01-01T00:00:00Z",
                "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}}
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(item) + "\n")

    def run_cli(self, *args, root=None, check=True):
        cmd = [sys.executable, "-m", "codex_recall", "--db", str(self.database),
               "--sessions", str(root or self.sessions), *args]
        return subprocess.run(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=check)

    def test_long_unicode_hit_and_context_share_a_total_budget(self):
        self.append("user", ("한국어🙂" * 200) + "찾던 Straße" + ("바람" * 150))
        self.append("assistant", "다음 내용 " * 400)
        for budget in (64, 160, 512, 1024):
            with self.subTest(budget=budget):
                hit = self.run_cli("search", "찾던 STRASSE", "--max-bytes", str(budget)).stdout
                self.assertLessEqual(len(hit), budget)
                self.assertIn("찾던 Straße", hit.decode("utf-8"))
                ident = hit.split()[0][1:].decode("ascii")
                answer = self.run_cli("context", ident, "--max-bytes", str(budget)).stdout
                self.assertLessEqual(len(answer), budget)
                self.assertIn("*#" + ident, answer.decode("utf-8"))
        self.assertIn(b"messages", self.run_cli("--sync").stdout)
        self.assertEqual(self.run_cli("--context", ident).stdout, self.run_cli("context", ident).stdout)

    def test_late_append_refreshes_and_an_offline_root_cannot_read_another_index(self):
        self.append("user", "initial note")
        self.assertEqual(self.run_cli("search", "later").stdout, b"No matches.\n")
        self.append("assistant", "later decision")
        self.assertIn(b"later decision", self.run_cli("later").stdout)
        self.sessions.rename(self.home / "moved")
        self.assertIn(b"later decision", self.run_cli("search", "later").stdout)
        wrong = self.run_cli("search", "later", root=self.home / "absent", check=False)
        self.assertNotEqual(wrong.returncode, 0)
        self.assertEqual(wrong.stdout, b"")

    def test_empty_or_relative_xdg_does_not_put_private_data_in_workdir(self):
        with patch("sys.platform", "linux"), patch("os.name", "posix"):
            for value in ("", "relative"):
                with patch.dict(os.environ, {"XDG_DATA_HOME": value, "HOME": str(self.home)}):
                    self.assertEqual(data_directory(), self.home / ".local/share/codex-recall")
