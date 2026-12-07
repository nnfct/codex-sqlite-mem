"""Install a checksum-verified codex-recall release for the current user."""

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen

TAG = "v0.1.1"
RELEASE = f"https://github.com/nnfct/codex-sqlite-mem/releases/download/{TAG}"
ASSET = "codex-recall.pyz"


def read_asset(name, local):
    if local:
        return (local / name).read_bytes()
    request = Request(f"{RELEASE}/{name}", headers={"User-Agent": f"codex-recall-installer/{TAG}"})
    with urlopen(request, timeout=45) as response:
        return response.read()


def atomic_write(path, data, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
    try:
        temp.write_bytes(data)
        temp.chmod(mode)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def install(local=None):
    manifest = read_asset("SHA256SUMS", local).decode("ascii")
    match = re.fullmatch(r"([a-f0-9]{64})  codex-recall\.pyz\n?", manifest)
    if not match:
        raise ValueError("Invalid SHA256SUMS for the release")
    payload = read_asset(ASSET, local)
    digest = hashlib.sha256(payload).hexdigest()
    if digest != match.group(1):
        raise ValueError("Release checksum mismatch")
    bindir = Path.home() / ".local/bin"
    target = bindir / (ASSET if os.name == "nt" else "codex-recall")
    receipt = bindir / ".codex-recall.sha256"
    if target.is_symlink() or receipt.is_symlink():
        raise ValueError(f"Existing symlink at the install location in {bindir}; choose a separate installation")
    if target.exists():
        current = hashlib.sha256(target.read_bytes()).hexdigest()
        previous = receipt.read_text(encoding="ascii").strip() if receipt.is_file() else None
        if current not in (digest, previous):
            raise ValueError(f"Existing program at {target} was installed separately. Move it aside to install here.")
        if current != digest:
            atomic_write(target, payload, 0o755)
    else:
        atomic_write(target, payload, 0o755)
    atomic_write(receipt, (digest + "\n").encode("ascii"), 0o600)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-dir", type=Path, help="use previously downloaded release assets")
    parser.add_argument("--on-demand", action="store_true", help="install the skill and index on reads; skip timer registration")
    parser.add_argument("--sessions", type=Path, help="custom Codex sessions root (use with a dedicated --db)")
    parser.add_argument("--db", type=Path, help="custom index database")
    args = parser.parse_args()
    if sys.version_info < (3, 9):
        parser.error("Python 3.9 or newer is required")
    target = install(args.from_dir)
    print(f"Verified {TAG} and installed {target}", flush=True)
    command = [sys.executable, str(target)]
    for option, path in (("--sessions", args.sessions), ("--db", args.db)):
        if path is not None:
            command += [option, str(path.expanduser().resolve())]
    command.append("setup")
    if args.on_demand:
        command.append("--on-demand")
    return subprocess.run(command).returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError) as exc:
        raise SystemExit(f"Installation failed: {exc}")
