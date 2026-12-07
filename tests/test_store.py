import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch

from codex_recall import store


def record(data):
    return (json.dumps(data, ensure_ascii=False) + "\n").encode()


def message(text, role="user", stamp="2026-01-02T00:00:00Z", **extra):
    return record({
        "type": "response_item", "timestamp": stamp,
        "payload": {"type": "message", "role": role, "content": [
            {"type": "input_text" if role == "user" else "output_text", "text": text}
        ], **extra},
    })


class StoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.root = base / "sessions"
        self.root.mkdir()
        self.log = self.root / "rollout-first.jsonl"
        self.path = base / "state" / "messages.sqlite3"
        self.db = store.open_db(self.path)
        self.addCleanup(self.db.close)

    def sync(self):
        return store.sync(self.db, self.root)

    def test_append_only_complete_lines_and_skip_unchanged_files(self):
        one, two = message("첫 기록"), message("둘째", "assistant")
        self.log.write_bytes(one + two[:-1])
        self.assertEqual(self.sync(), {"files_changed": 1, "messages_added": 1, "unreadable": 0})
        initial = list(store.search(self.db, "첫 ", 1))[0]["id"]
        with patch.object(store, "_record", side_effect=AssertionError("reparsed an unchanged log")):
            self.assertEqual(self.sync(), {"files_changed": 0, "messages_added": 0, "unreadable": 0})
        with self.log.open("ab") as f:
            f.write(b"\n")
        self.assertEqual(self.sync()["messages_added"], 1)
        self.assertEqual([r["body"] for r in store.context(self.db, initial, 2)], ["첫 기록", "둘째"])
        if os.name == "posix":
            self.assertEqual(self.path.stat().st_mode & 0o077, 0)
            self.assertEqual(self.path.parent.stat().st_mode & 0o077, 0)

    def test_only_visible_parts_and_no_child_fork_duplicates(self):
        child = self.root / "rollout-child.jsonl"
        child.write_bytes(record({"type": "session_meta", "payload": {
            "source": {"subagent": {"thread_spawn": {}}}
        }}) + record({"type": "session_meta", "payload": {"source": "cli"}})
            + message("copied parent") + message("agent-only"))
        self.log.write_bytes(b"".join([
            b"bad json\n", b"null\n", b'{"payload":null}\n',
            record({"type": "event_msg", "payload": {"type": "user_message", "message": "duplicate"}}),
            record({"type": "response_item", "payload": {"type": "reasoning", "text": "internal"}}),
            message("system", "system"), message("tool", "tool"),
            message("hidden", "assistant", phase="analysis"),
            message("call", "assistant", recipient="functions.example"),
            message("fake", synthetic=True), message("<environment_context>private</environment_context>"),
            message("<codex_internal_context>private</codex_internal_context>"),
            message("ignored", content=[
                {"type": "input_text", "text": "private scaffold"},
                {"type": "input_image", "image_url": "data:..."},
                {"type": "input_text", "text": "실제 질문"},
            ], internal_chat_message_metadata_passthrough={
                "content_item_kinds": ["agents_md.instructions", "user.image", "user.text"]
            }),
            message('<send_user_message_question_reply>[{"answer":"선택한 답"}]</send_user_message_question_reply>'),
            message("# AGENTS.md instructions는 어디에 놓나요?", internal_chat_message_metadata_passthrough={
                "content_item_kinds": ["user.text"]
            }),
            message("actual response", "assistant", phase="final_answer"),
        ]))
        self.assertEqual(self.sync()["messages_added"], 4)
        self.assertEqual(
            [r[0] for r in self.db.execute("SELECT body FROM messages ORDER BY pos")],
            ["실제 질문", "선택한 답", "# AGENTS.md instructions는 어디에 놓나요?", "actual response"],
        )
        with child.open("ab") as f:
            f.write(message("later worker output"))
        self.assertEqual(self.sync()["messages_added"], 0)

    def test_rotation_truncation_regrowth_and_archival(self):
        self.log.write_bytes(message("old body"))
        self.sync()
        # Rewrite to a larger log using the same inode rather than appending.
        self.log.write_bytes(message("rewritten body") + message("second"))
        self.sync()
        self.assertFalse(list(store.search(self.db, "old body", 10)))
        self.assertEqual(len(list(store.search(self.db, "rewritten", 10))), 1)
        self.log.write_bytes(b"")
        self.sync()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)
        other = self.root / "incoming"
        other.write_bytes(message("replacement"))
        os.replace(other, self.log)
        self.sync()
        self.log.unlink()
        self.sync()
        self.assertEqual(len(list(store.search(self.db, "replacement", 10))), 1)

    def test_unreadable_file_does_not_block_other_sessions(self):
        self.log.write_bytes(message("search me"))
        unavailable = self.root / "rollout-unavailable.jsonl"
        unavailable.write_bytes(message("later"))
        original = Path.open

        def open_with_one_denied(path, *args, **kwargs):
            if path == unavailable.resolve():
                raise PermissionError()
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", open_with_one_denied):
            self.assertEqual(self.sync()["unreadable"], 1)
        self.assertEqual(len(list(store.search(self.db, "search me", 1))), 1)
        self.assertEqual(self.sync()["messages_added"], 1)

    def test_unsigned_volume_and_128_bit_file_ids_survive_incremental_sync(self):
        self.log.write_bytes(message("first"))
        ids = {"st_dev": 2**64 - 2, "st_ino": 2**110 + 1}
        stat_path, stat_handle = Path.stat, os.fstat

        def wide(info):
            return SimpleNamespace(st_mode=info.st_mode, st_mtime_ns=info.st_mtime_ns,
                                   st_size=info.st_size, **ids)

        def file_stat(path, *args, **kwargs):
            info = stat_path(path, *args, **kwargs)
            return wide(info) if path.name == self.log.name else info

        with patch.object(Path, "stat", file_stat), patch("os.fstat", side_effect=lambda fd: wide(stat_handle(fd))):
            self.assertEqual(self.sync()["messages_added"], 1)
            self.assertEqual(self.sync()["files_changed"], 0)
            with self.log.open("ab") as stream:
                stream.write(message("second"))
            self.assertEqual(self.sync()["messages_added"], 1)
            ids["st_ino"] += 1
            self.assertEqual(self.sync()["files_changed"], 1)
            ids["st_dev"] += 1
            self.assertEqual(self.sync()["files_changed"], 1)
            self.assertEqual(self.sync()["files_changed"], 0)
            self.assertEqual(len(list(store.search(self.db, "second", 2))), 1)

    def test_legacy_migration_keeps_ids_and_binds_source(self):
        first = message("do not renumber")
        self.log.write_bytes(first + message("<turn_aborted>"))
        with self.db:
            self.db.execute("INSERT INTO files VALUES (?,?,?)", (
                self.log.name, self.log.stat().st_ino, self.log.stat().st_size
            ))
            self.db.execute("INSERT INTO files VALUES ('rollout-missing.jsonl', 123, 10)")
            self.db.executemany("INSERT INTO messages VALUES (?,?,?,?,?,?)", [
                (81, self.log.name, 0, "2026", "user", "do not renumber"),
                (82, self.log.name, len(first), "2026", "user", "<turn_aborted>"),
                (83, "rollout-missing.jsonl", 0, "2026", "user", "unverified legacy"),
            ])
        self.sync()
        self.assertEqual([r["id"] for r in store.search(self.db, "renumber", 1)], [81])
        self.assertEqual(store.context(self.db, 82, 1), [])
        self.assertEqual(store.context(self.db, 83, 1), [])
        self.assertFalse(list(store.search(self.db, "unverified", 8)))
        self.assertEqual(self.db.execute("SELECT body FROM messages WHERE id=83").fetchone()[0], "unverified legacy")
        other = self.root.parent / "unrelated"
        other.mkdir()
        with self.assertRaisesRegex(ValueError, "different sessions"):
            store.sync(self.db, other)
        with self.assertRaises(FileNotFoundError):
            store.sync(self.db, other / "missing")
        with self.assertRaisesRegex(ValueError, "different sessions"):
            store.validate_root(self.db, other / "missing")
        self.root.rename(self.root.parent / "offline")
        self.assertTrue(store.validate_root(self.db, self.root))

    @unittest.skipUnless(os.name == "posix", "POSIX file symlinks")
    def test_symlinked_rollout_is_indexed(self):
        mirror = self.root.parent / "mirror.jsonl"
        mirror.write_bytes(message("mirrored"))
        self.log.symlink_to(mirror)
        self.assertEqual(self.sync()["messages_added"], 1)
        self.assertEqual(list(store.search(self.db, "mirrored", 1))[0]["path"], self.log.name)

    def test_literal_unicode_search_order_scope_and_context(self):
        self.log.write_bytes(message("100%_ SQL 계획") + message("same session"))
        (self.root / "rollout-second.jsonl").write_bytes(
            message("100%_ sql 계획 Straße", "assistant", "2026-02-01T00:00:00Z")
        )
        self.sync()
        matches = list(store.search(self.db, "%_ sQl 계", 2))
        self.assertEqual([r["path"] for r in matches], ["rollout-second.jsonl", self.log.name])
        self.assertEqual(list(store.search(self.db, "STRASSE", 1))[0]["id"], matches[0]["id"])
        self.assertEqual(list(store.search(self.db, "계획", 1, exclude_session="second"))[0]["id"], matches[1]["id"])
        self.assertEqual(len(store.context(self.db, matches[1]["id"], 5)), 2)
        self.assertEqual(store.context(self.db, matches[1]["id"], 0)[0]["body"], "100%_ SQL 계획")
        self.assertEqual(store.context(self.db, -1, 1), [])

    def test_concurrent_sync_of_same_append_is_atomic(self):
        self.log.write_bytes(message("first"))
        self.sync()
        with self.log.open("ab") as f:
            f.writelines(message(f"new {i}") for i in range(60))
        barrier = threading.Barrier(2)

        def run(_):
            with closing(store.open_db(self.path)) as db:
                barrier.wait(timeout=5)
                return store.sync(db, self.root)["messages_added"]

        with ThreadPoolExecutor(2) as pool:
            counts = list(pool.map(run, range(2)))
        self.assertEqual(sum(counts), 60)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 61)
        self.assertEqual(self.db.execute("PRAGMA quick_check").fetchone()[0], "ok")

    def test_concurrent_creation_of_fresh_database(self):
        fresh = self.path.parent / "new.sqlite3"
        self.log.write_bytes(message("first"))
        barrier = threading.Barrier(4)

        def create(_):
            barrier.wait(timeout=10)
            with closing(store.open_db(fresh)) as db:
                return store.sync(db, self.root)["messages_added"]

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(create, range(4))), 1)


if __name__ == "__main__":
    unittest.main()
