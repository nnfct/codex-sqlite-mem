# codex-sqlite-mem

**English** · [한국어](README.md)

Ask a new Codex session “Why did we choose SQLite?” and it can look up what you actually decided. `codex-sqlite-mem` indexes past conversations on your machine. A search returns a short excerpt and a message ID. Codex can use that ID to read the question and the reply together.

![codex-sqlite-mem before and after. A question buried in raw logs leads to the original decision to use SQLite so the notebook works offline on the train.](docs/images/session-recall-before-after-en.webp)

## Quick start

On the machine where you use Codex, send this request to a coding agent with local terminal access.

> Install https://github.com/nnfct/codex-sqlite-mem on this machine so Codex can look up decisions from my previous conversations.

To install it yourself, clone the repository and run the installer with Python 3.9 or later with SQLite support.

```sh
git clone https://github.com/nnfct/codex-sqlite-mem.git
cd codex-sqlite-mem
python3 install.py
```

On Windows, use `py -3 install.py` for the last step. The installer checks the pinned release against its SHA-256 manifest, indexes existing sessions, and reports how many files and messages it found. It also registers the `codex-recall` skill so future Codex sessions can search when a question depends on earlier work.

**Try it before installing.** From the checkout, run `python3 -m codex_recall demo`, or `py -3 -m codex_recall demo` on Windows. The demo uses a temporary database containing this sample conversation.

```text
Demo | 2 messages indexed | 0 files reprocessed on repeat | 155 UTF-8 bytes returned
Session rollout-sample
*#1 2026-01-01 user What did we decide about offline search?
#2 2026-01-01 assistant Use SQLite so the notebook works on the train.
```

## Before and after

![Demo comparison. Searching for the question returns 64 tokens and 200 bytes from the raw log, or 18 tokens and 60 bytes from SQLite. Reading the question and reply returns 130 tokens and 412 bytes, or 44 tokens and 155 bytes.](docs/images/codex-sqlite-mem-comparison-en.png)

Both paths retrieved the same sample text. We searched the raw JSONL with `rg -F` and used `-C 1` to include the reply. For the index, we ran `codex-recall search` and then `context` with the matching ID. The figures measure each command’s output in UTF-8 bytes and `o200k_base` tokens. Actual sizes depend on the messages and tokenizer.

## Search your own sessions

```sh
codex-recall search "offline search"
codex-recall context 42
codex-recall status
```

Replace `42` with an ID from your search. Results are newest first. In the context view, `*` marks the selected message, with nearby messages from the same session in chronological order. Search matches case-insensitive Unicode substrings. A distinctive word or project name from the original exchange works well.

| Command | Default output |
| --- | --- |
| `search` | Up to four matches within 1,024 bytes total |
| `context` | The selected message and one neighbor on each side within 2,048 bytes total |

Use `codex-recall context 42 --radius 2 --max-bytes 4096` for a wider window. The budget includes labels and newlines. Use `search --other-sessions "offline search"` to skip the current thread when Codex supplies its ID.

On macOS and Linux, the executable is `~/.local/bin/codex-recall` if that directory is outside your PATH. In Windows PowerShell, use `py -3 "$HOME/.local/bin/codex-recall.pyz" search "offline search"`. The installed skill already knows the full path.

## Collection and privacy

The first sync reads existing `rollout-*.jsonl` files under `$CODEX_HOME/sessions` (normally `~/.codex/sessions`). Later syncs check for changes and ingest new complete messages. The index stores user and assistant text and filters out tool output, internal instructions, reasoning, and subagent logs.

| Platform | When the index refreshes | Default database |
| --- | --- | --- |
| macOS | On lookup and about every 15 seconds while logged in with launchd | `~/Library/Application Support/codex-recall/messages.sqlite3` |
| Linux / WSL | On lookup, plus a 15-second timer when a systemd user manager is available | `~/.local/share/codex-recall/messages.sqlite3` by default, or `$XDG_DATA_HOME/codex-recall/messages.sqlite3` |
| Windows | On lookup | `%LOCALAPPDATA%\codex-recall\messages.sqlite3` |

Indexing and lookup run locally and work offline. When Codex calls the tool, the returned excerpt enters that session’s model context. The database is a plaintext copy. Indexed messages remain there if their source log is later removed.

For lookup-only collection, install with `python3 install.py --on-demand`. To use a different log directory, pair it with its own index as shown below.

```sh
python3 install.py --sessions "/path/to/sessions" --db "/path/to/index/messages.sqlite3"
codex-recall --sessions "/path/to/sessions" --db "/path/to/index/messages.sqlite3" search "offline"
```

Use `codex-recall teardown` to remove the managed timer and skill while keeping the database and logs. To switch collection modes, run teardown and then install in the desired mode. For an offline installation, download both release assets into one directory and run `python3 install.py --from-dir /path/to/assets`. [Release downloads](https://github.com/nnfct/codex-sqlite-mem/releases/latest)

[Download the English share image (1280 × 640 JPG)](docs/images/social-preview-en.jpg?raw=true)
