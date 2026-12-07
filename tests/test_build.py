import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from scripts.build import build


class ZipappTests(unittest.TestCase):
    def test_runnable_reproducible_archive_contains_only_runtime_code(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "codex_recall"
            package.mkdir()
            source = {
                "__init__.py": "",
                "__main__.py": "from .cli import main\nraise SystemExit(main())\n",
                "cli.py": "def main():\n    print('fixture CLI')\n    return 0\n",
                "automation.py": "",
                "store.py": "",
            }
            for name, contents in source.items():
                (package / name).write_bytes(contents.encode("ascii"))
            (package / "rollout-test.jsonl").write_text("synthetic private fixture")
            (package / "extra.py").write_text("# synthetic unlisted module\n")
            (root / "messages.sqlite3").write_bytes(b"synthetic database")

            first, sums = build(root, root / "out-one")
            expected = hashlib.sha256(first.read_bytes()).hexdigest()
            self.assertEqual(sums.read_bytes(), f"{expected}  {first.name}\n".encode("ascii"))
            with ZipFile(first) as bundle:
                self.assertEqual(set(bundle.namelist()), {"__main__.py", *("codex_recall/" + n for n in source)})
            if os.name == "posix":
                self.assertTrue(os.access(first, os.X_OK))
            result = subprocess.check_output([sys.executable, "-I", str(first)], cwd=root, text=True)
            self.assertEqual(result.strip(), "fixture CLI")

            for name, contents in source.items():
                (package / name).write_bytes(contents.replace("\n", "\r\n").encode("ascii"))
                os.utime(package / name, (946684800, 946684800))
            second, second_sums = build(root, root / "out-two")
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertEqual(sums.read_bytes(), second_sums.read_bytes())
