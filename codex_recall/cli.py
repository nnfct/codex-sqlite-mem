"""Command-line interface for codex-recall."""

import argparse
import json
import os
import re
import sqlite3
import sys
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

from . import __version__, automation, store


SEARCH_BYTES = 1024
CONTEXT_BYTES = 2048
SESSION_ID = re.compile(r"[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$", re.I)
CONTROLS = str.maketrans({i: " " for i in (*range(32), *range(127, 160))})


def data_directory():
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/codex-recall"
    if os.name == "nt":
        location = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
        return (location if location.is_absolute() else Path.home() / "AppData/Local") / "codex-recall"
    location = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return (location if location.is_absolute() else Path.home() / ".local/share") / "codex-recall"


def integer(low, high):
    def parse(value):
        n = int(value)
        if not low <= n <= high:
            raise argparse.ArgumentTypeError(f"expected {low} through {high}")
        return n
    return parse


def arguments(argv):
    parser = argparse.ArgumentParser(prog="codex-recall", description="Search your local Codex conversations.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--sessions", type=Path, help="Codex rollout directory (default: $CODEX_HOME/sessions or ~/.codex/sessions)")
    parser.add_argument("--db", type=Path, help="SQLite index file (default: per-user application data)")
    commands = parser.add_subparsers(dest="command", required=True)
    find = commands.add_parser("search", help="find recent messages containing a literal phrase")
    find.add_argument("phrase")
    find.add_argument("--limit", type=integer(1, 100), default=4)
    find.add_argument("--other-sessions", action="store_true", help="skip the active CODEX_THREAD_ID, if set")
    nearby = commands.add_parser("context", help="read a match and nearby messages in the same session")
    nearby.add_argument("id", type=integer(1, 2**63 - 1), metavar="ID")
    nearby.add_argument("--radius", type=integer(0, 20), default=1, help="neighbors on each side (default: 1)")
    for sub, default in ((find, SEARCH_BYTES), (nearby, CONTEXT_BYTES)):
        sub.add_argument("--max-bytes", type=integer(64, 65536), default=default,
                         help=f"total UTF-8 output budget, including labels (default: {default})")
    commands.add_parser("sync", help="index new complete messages")
    commands.add_parser("demo", help="try a search in a disposable sample index")
    commands.add_parser("status", help="show index counts and local storage size")
    setup = commands.add_parser("setup", help="index existing sessions and enable automatic collection and recall")
    setup.add_argument("--on-demand", action="store_true", help="install the skill without registering a background timer")
    commands.add_parser("teardown", help="remove managed automation and preserve the index")

    # Accept the original 'phrase', '--sync' and '--context ID' entry points.
    argv = list(argv)
    index = 0
    while index < len(argv):
        value = argv[index]
        if value in ("--sessions", "--db"):
            index += 2
        elif value.startswith(("--sessions=", "--db=")):
            index += 1
        else:
            break
    if index < len(argv):
        value = argv[index]
        if value in ("--sync", "--context"):
            argv[index] = value[2:]
        elif not value.startswith("-") and value not in commands.choices:
            argv.insert(index, "search")
    args = parser.parse_args(argv)
    if args.command == "search" and not args.phrase.strip():
        parser.error("Enter a nonempty search phrase")
    return args


def one_line(text):
    return " ".join(text.translate(CONTROLS).split())


def excerpt(text, size, phrase=""):
    """A single-line UTF-8 window that keeps the search hit visible."""
    line = one_line(text)
    raw = line.encode("utf-8")
    if len(raw) <= size:
        return line
    needle = one_line(phrase).casefold()
    mark = "…".encode("utf-8")
    start = 0
    if needle:
        folded = line.casefold()
        hit_start = folded.find(needle)
        if hit_start >= 0:
            hit_end = hit_start + len(needle)
            if len(line) != len(folded):
                # Map length-changing folds (e.g. ß -> ss) back to source offsets.
                offset = 0
                for i, char in enumerate(line):
                    next_offset = offset + len(char.casefold())
                    if offset <= hit_start < next_offset:
                        source_start = i
                    if hit_end <= next_offset:
                        hit_start, hit_end = source_start, i + 1
                        break
                    offset = next_offset
            hit = len(line[:hit_start].encode("utf-8"))
            hit_size = len(line[hit_start:hit_end].encode("utf-8"))
            leading = min(size // 4, max(0, size - len(mark) * 2 - hit_size))
            start = min(max(0, hit - leading), max(0, len(raw) - size + len(mark)))
    prefix = mark if start else b""
    room = size - len(prefix)
    suffix = mark if start + room < len(raw) else b""
    chunk = raw[start:start + room - len(suffix)].decode("utf-8", "ignore")
    return prefix.decode() + chunk + suffix.decode()


def render(rows, budget, phrase="", anchor=None):
    """Keep labels, separators and final newlines within one output budget."""
    rows = list(rows)
    if not rows:
        return b"No matches.\n" if anchor is None else b"Unknown message ID.\n"
    output = bytearray()
    if anchor is not None:
        center = next(i for i, row in enumerate(rows) if row["id"] == anchor)
        stem = Path(rows[center]["path"]).stem
        match = SESSION_ID.search(stem)
        session = match.group() if match else one_line(stem)[:80]
        header = f"Session {session}\n".encode()
        if len(header) + 100 <= budget:
            output.extend(header)
    slots = max(1, (budget - len(output)) // 112)
    if anchor is None:
        rows = rows[:slots]
    else:
        selected = sorted(range(len(rows)), key=lambda i: abs(i - center))[:slots]
        rows = [rows[i] for i in sorted(selected)]
    for index, row in enumerate(rows):
        share = (budget - len(output)) // (len(rows) - index)
        focus = "*" if anchor == row["id"] else ""
        label = f'{focus}#{row["id"]} {one_line(row["stamp"][:10])} {row["role"]} '.encode()
        if len(label) + 5 > share:
            continue
        body = excerpt(row["body"], share - len(label) - 1, phrase)
        output.extend(label + body.encode() + b"\n")
    return bytes(output)


def index_status(db, database):
    sessions, source_bytes = db.execute("select count(*), coalesce(sum(pos), 0) from files").fetchone()
    messages = db.execute("""
        SELECT count(*) FROM messages m JOIN checkpoints c ON c.path=m.path
        WHERE c.subagent=0 AND m.pos<c.checked_pos
    """).fetchone()[0]
    # Include sidecars while WAL is open. Use logical sizes for portability.
    index_bytes = sum(p.stat().st_size for p in
                      (database, Path(str(database) + "-wal"), Path(str(database) + "-shm")) if p.is_file())
    print(f"{sessions:,} session files | {messages:,} messages | {index_bytes:,} index bytes | "
          f"{source_bytes:,} source bytes processed")


def demo():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "sessions"
        root.mkdir()
        # All records are synthetic. Use the same ingest and retrieval paths as a real log.
        turns = (("user", "What did we decide about offline search?"),
                 ("assistant", "Use SQLite so the notebook works on the train."))
        with (root / "rollout-sample.jsonl").open("w", encoding="utf-8") as stream:
            for tick, (role, text) in enumerate(turns):
                kind = "input_text" if role == "user" else "output_text"
                item = {"type": "response_item", "timestamp": f"2026-01-01T12:00:0{tick}Z",
                        "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}}
                stream.write(json.dumps(item) + "\n")
        with closing(store.open_db(Path(temp) / "demo.sqlite3")) as db:
            first = store.sync(db, root)
            second = store.sync(db, root)
            hits = list(store.search(db, "offline search", 1))
            rows = store.context(db, hits[0]["id"], 1)
            output = render(rows, 512, anchor=hits[0]["id"])
            print(f"Demo | {first['messages_added']} messages indexed | {second['files_changed']} files "
                  f"reprocessed on repeat | {len(output)} UTF-8 bytes returned", flush=True)
            sys.stdout.buffer.write(output)


def main(argv=None):
    args = arguments(sys.argv[1:] if argv is None else argv)
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    sessions = (args.sessions or (home / "sessions")).expanduser().resolve()
    database = (args.db or (data_directory() / "messages.sqlite3")).expanduser().resolve()
    try:
        if args.command == "demo":
            demo()
            return 0
        if args.command == "teardown":
            print(automation.teardown())
            return 0
        if args.command == "setup":
            entry = Path(sys.argv[0]).resolve()
            if not zipfile.is_zipfile(entry):
                raise ValueError("Run install.py or run setup from an installed codex-recall.pyz")
        with closing(store.open_db(database)) as db:
            if args.command != "status" and sessions.is_dir():
                counts = store.sync(db, sessions)
                if counts["unreadable"] and args.command in ("setup", "sync"):
                    print(f"Skipped {counts['unreadable']} unreadable session files; later syncs retry.")
            else:
                store.validate_root(db, sessions)
            if args.command in ("sync", "setup", "status"):
                if not sessions.is_dir() and args.command != "status":
                    print(f"Waiting for Codex session files at {sessions}")
                index_status(db, database)
            elif args.command == "search":
                exclude = os.environ.get("CODEX_THREAD_ID") if args.other_sessions else None
                found = store.search(db, args.phrase, args.limit, exclude_session=exclude)
                sys.stdout.buffer.write(render(found, args.max_bytes, phrase=args.phrase))
            elif args.command == "context":
                rows = list(store.context(db, args.id, args.radius))
                sys.stdout.buffer.write(render(rows, args.max_bytes, anchor=args.id))
                return 0 if rows else 1
        if args.command == "setup":
            print(automation.setup(entry, sessions, database, background=not args.on_demand))
        return 0
    except (ValueError, OSError, sqlite3.Error, RuntimeError) as exc:
        print(f"codex-recall: {exc}", file=sys.stderr)
        return 1
