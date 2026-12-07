"""An incremental, local index of visible Codex rollout messages."""

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import time


# Keep the original tables compatible with the first single-file CLI.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, inode INTEGER, pos INTEGER);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY, path TEXT, pos INTEGER, stamp TEXT, role TEXT, body TEXT,
    UNIQUE(path, pos)
);
CREATE INDEX IF NOT EXISTS messages_recent ON messages(stamp DESC, id DESC);
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS checkpoints (
    path TEXT PRIMARY KEY, device INTEGER, size INTEGER, mtime_ns INTEGER,
    checked_pos INTEGER, signature BLOB, subagent INTEGER
);
"""
_STATES = """
SELECT f.path, f.inode, f.pos, c.device, c.size, c.mtime_ns, c.checked_pos,
       c.signature, c.subagent
FROM files f LEFT JOIN checkpoints c ON c.path = f.path
"""
_SCAFFOLDING = (
    "# AGENTS.md instructions", "<environment_context>", "<subagent_notification>",
    "<codex_internal_context", "<turn_aborted>", "<recommended_plugins>",
    "<skill>", "<image>",
)


def open_db(path: Path) -> sqlite3.Connection:
    """Open a private-by-default index. The caller owns the connection."""
    path = Path(path).expanduser()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    db = sqlite3.connect(path, timeout=60)
    try:
        db.row_factory = sqlite3.Row
        db.create_function("casefold", 1, str.casefold, deterministic=True)
        # Two first-time connections may try to switch journal mode together.
        # SQLite can return BUSY immediately for this pragma despite its timeout.
        deadline = time.monotonic() + 60
        while True:
            try:
                db.execute("PRAGMA journal_mode = WAL").fetchone()
                break
            except sqlite3.OperationalError as exc:
                if str(exc) != "database is locked" or time.monotonic() >= deadline:
                    raise
                time.sleep(0.025)
        db.executescript(_SCHEMA)
    except BaseException:
        db.close()
        raise
    return db


def _file_identity(value):
    # Windows volume and file IDs can use unsigned 64 or 128 bits. The prefix
    # keeps SQLite's INTEGER affinity from rounding a large decimal to REAL.
    return value if -(2**63) <= value < 2**63 else f"fs:{value:x}"


def validate_root(db: sqlite3.Connection, root: Path) -> bool:
    """Check a saved source binding even when the directory is offline."""
    root = Path(root).expanduser().resolve()
    row = db.execute("SELECT value FROM metadata WHERE key='sessions'").fetchone()
    if row is not None and row["value"] != str(root):
        raise ValueError("This index belongs to a different sessions directory. Use a separate database.")
    return row is not None


def _bind_root(db, root):
    if validate_root(db, root):
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        if validate_root(db, root):
            return
        # A prototype DB has no root marker. It only supported ~/.codex/sessions.
        # A test or relocated copy can prove its origin with a matching inode.
        if root != (Path.home() / ".codex/sessions").resolve():
            old = db.execute("SELECT path, inode FROM files").fetchall()
            if old and not any(
                (root / f["path"]).is_file()
                and _file_identity((root / f["path"]).stat().st_ino) == f["inode"] for f in old
            ):
                raise ValueError("This legacy index belongs to a different sessions directory")
        db.execute("INSERT INTO metadata VALUES ('sessions', ?)", (str(root),))


def _record(line):
    try:
        value = json.loads(line)
    except (ValueError, UnicodeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _user_text(text):
    start = "<send_user_message_question_reply>"
    end = "</send_user_message_question_reply>"
    stripped = text.strip()
    if stripped.startswith(start) and stripped.endswith(end):
        try:
            replies = json.loads(stripped[len(start):-len(end)])
        except ValueError:
            return ""
        if not isinstance(replies, list):
            return ""
        return "\n".join(
            reply["answer"] for reply in replies
            if isinstance(reply, dict) and isinstance(reply.get("answer"), str)
        )
    return text


def _message(item):
    msg = item.get("payload")
    if item.get("type") != "response_item" or not isinstance(msg, dict):
        return None
    if msg.get("type") != "message" or msg.get("recipient") not in (None, "all"):
        return None
    role = msg.get("role")
    stamp = item.get("timestamp")
    if role not in ("user", "assistant") or not isinstance(stamp, str):
        return None
    if msg.get("synthetic") or msg.get("is_hidden") or msg.get("channel") == "analysis":
        return None
    if role == "assistant" and msg.get("phase") not in (None, "commentary", "final", "final_answer"):
        return None
    metadata = msg.get("internal_chat_message_metadata_passthrough")
    kinds = metadata.get("content_item_kinds") if isinstance(metadata, dict) else None
    parts = msg.get("content")
    if not isinstance(parts, list):
        return None
    visible = []
    for i, part in enumerate(parts):
        if not isinstance(part, dict) or part.get("type") not in ("input_text", "output_text"):
            continue
        text = part.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        if role == "user":
            kind = kinds[i] if isinstance(kinds, list) and i < len(kinds) else None
            if kind not in (None, "unknown", "user.text"):
                continue
            # Prefer actual provenance when available: a person can quote a
            # reserved marker while discussing their configuration.
            if kind != "user.text" and text.lstrip().startswith(_SCAFFOLDING):
                continue
            text = _user_text(text)
        if text:
            visible.append(text)
    if visible:
        body = "\n".join(visible)
        # JSON allows escaped lone surrogates, which SQLite TEXT cannot represent.
        try:
            body.encode("utf-8")
            stamp.encode("utf-8")
        except UnicodeEncodeError:
            return None
        return stamp, role, body
    return None


def _unchanged(saved, stat_result):
    return saved is not None and (
        saved["device"], saved["inode"], saved["size"], saved["mtime_ns"], saved["checked_pos"]
    ) == (
        _file_identity(stat_result.st_dev), _file_identity(stat_result.st_ino),
        stat_result.st_size, stat_result.st_mtime_ns, saved["pos"]
    )


def _signature(stream, pos):
    """Check the start and old append boundary without rereading the previous log."""
    stream.seek(0)
    head = stream.read(min(pos, 256))
    stream.seek(max(0, pos - 256))
    tail = stream.read(min(pos, 256))
    return hashlib.blake2s(head + tail, digest_size=16).digest()


def _is_subagent(stream, end):
    # Forked agent files can contain additional *parent* session_meta records.
    # Only their first record identifies the owner of the rollout.
    stream.seek(0)
    first = stream.readline(end)
    meta = _record(first) if first.endswith(b"\n") else {}
    payload = meta.get("payload")
    source = payload.get("source") if isinstance(payload, dict) else None
    return meta.get("type") == "session_meta" and (
        source == "subagent" or (isinstance(source, dict) and "subagent" in source)
    )


def _sync_file(db, stream, key):
    stat_result = os.fstat(stream.fileno())
    end = stat_result.st_size
    saved = db.execute(_STATES + " WHERE f.path=?", (key,)).fetchone()
    if not stat.S_ISREG(stat_result.st_mode) or _unchanged(saved, stat_result):
        return 0, 0

    device, inode = _file_identity(stat_result.st_dev), _file_identity(stat_result.st_ino)
    append = (
        saved is not None and saved["device"] == device
        and saved["inode"] == inode and saved["pos"] == saved["checked_pos"]
        and saved["size"] < end and _signature(stream, saved["pos"]) == saved["signature"]
    )
    pos = saved["pos"] if append else 0
    subagent = bool(saved["subagent"]) if pos else _is_subagent(stream, end)
    # A rebuilt file may retain messages at the same source offsets. Keep their IDs
    # across legacy adoption, corrections and timestamp-only changes.
    previous = {} if append else dict(db.execute("SELECT pos, id FROM messages WHERE path=?", (key,)))
    added = 0
    if subagent:
        pos = end
    else:
        stream.seek(pos)
        while pos < end:
            line = stream.readline(end - pos)
            if not line.endswith(b"\n"):
                break
            start, pos = pos, pos + len(line)
            message = _message(_record(line))
            if message is None:
                continue
            old_id = previous.pop(start, None)
            if old_id is None:
                db.execute(
                    "INSERT INTO messages(path,pos,stamp,role,body) VALUES (?,?,?,?,?)",
                    (key, start, *message),
                )
                added += 1
            else:
                db.execute("UPDATE messages SET stamp=?, role=?, body=? WHERE id=?", (*message, old_id))
    db.executemany("DELETE FROM messages WHERE id=?", ((i,) for i in previous.values()))
    db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?)", (key, inode, pos))
    db.execute(
        "INSERT OR REPLACE INTO checkpoints VALUES (?,?,?,?,?,?,?)",
        (key, device, end, stat_result.st_mtime_ns, pos, _signature(stream, pos), subagent),
    )
    return 1, added


def sync(db: sqlite3.Connection, root: Path) -> dict:
    """Catch up complete JSONL records. Keep indexed history when a log disappears."""
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Codex sessions directory does not exist: {root}")
    _bind_root(db, root)
    known = {row["path"]: row for row in db.execute(_STATES)}
    changed = added = unreadable = 0
    for path in root.rglob("rollout-*.jsonl"):
        key = path.relative_to(root).as_posix()
        try:
            # Some Codex installations symlink individual rollouts to a log mirror.
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or _unchanged(known.get(key), info):
                continue
            with db:
                # Recheck the cursor after taking the writer lock; concurrent runs
                # can discover the same append before either has committed it.
                db.execute("BEGIN IMMEDIATE")
                with path.open("rb") as stream:
                    file_changed, messages_added = _sync_file(db, stream, key)
                changed += file_changed
                added += messages_added
        except FileNotFoundError:
            continue
        except PermissionError:
            unreadable += 1
    return {"files_changed": changed, "messages_added": added, "unreadable": unreadable}


def search(db: sqlite3.Connection, query: str, limit: int, exclude_session=None):
    """Return the most recent literal Unicode case-insensitive matches."""
    if limit < 1 or not query.strip():
        return []
    # Legacy logs must undergo the visible-message filter once. If their source
    # has disappeared, leave them on disk but withhold their unverified contents.
    sql = """
        SELECT m.* FROM messages m JOIN checkpoints c ON c.path=m.path
        WHERE c.subagent=0 AND m.pos < c.checked_pos AND instr(casefold(m.body), ?) > 0
    """
    params = [query.casefold()]
    if exclude_session:
        suffix = "-" + exclude_session + ".jsonl"
        sql += " AND substr(m.path, -length(?)) != ?"
        params.extend((suffix, suffix))
    return db.execute(sql + " ORDER BY stamp DESC, id DESC LIMIT ?", (*params, limit))


def context(db: sqlite3.Connection, id: int, radius: int):
    """Read an anchor and its neighboring messages from one database snapshot."""
    if radius < 0:
        raise ValueError("The context radius must be nonnegative")
    return db.execute("""
        WITH anchor AS (
            SELECT m.path, m.pos, c.checked_pos FROM messages m JOIN checkpoints c ON c.path=m.path
            WHERE m.id=? AND c.subagent=0 AND m.pos < c.checked_pos
        ),
        earlier AS (
            SELECT m.* FROM anchor a JOIN messages m ON m.path=a.path AND m.pos<a.pos
            ORDER BY m.pos DESC LIMIT ?
        ), later AS (
            SELECT m.* FROM anchor a JOIN messages m
            ON m.path=a.path AND m.pos>=a.pos AND m.pos<a.checked_pos
            ORDER BY m.pos LIMIT ?
        )
        SELECT * FROM earlier UNION ALL SELECT * FROM later ORDER BY pos
    """, (id, radius, radius + 1)).fetchall()
