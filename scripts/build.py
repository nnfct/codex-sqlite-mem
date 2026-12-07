"""Build a deterministic, dependency-free executable archive."""

import argparse
import hashlib
import tempfile
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
MODULES = ("__init__", "__main__", "automation", "cli", "store")
ARCHIVE_NAME = "codex-recall.pyz"
CHECKSUM_NAME = "SHA256SUMS"
LAUNCHER = b"from codex_recall.cli import main\n\nraise SystemExit(main())\n"


def build(root: Path, output: Path) -> tuple[Path, Path]:
    output.mkdir(parents=True, exist_ok=True)
    members = {"__main__.py": LAUNCHER}
    package = root / "codex_recall"
    for module in MODULES:
        source = package / (module + ".py")
        if package.is_symlink() or source.is_symlink():
            raise ValueError(f"Release source must be a regular file: {source}")
        contents = source.read_text(encoding="utf-8")
        members["codex_recall/" + source.name] = contents.encode("utf-8")

    with tempfile.TemporaryDirectory(dir=output) as temporary:
        archive = Path(temporary) / ARCHIVE_NAME
        sums = Path(temporary) / CHECKSUM_NAME
        with archive.open("wb") as stream:
            stream.write(b"#!/usr/bin/env python3\n")
            with zipfile.ZipFile(stream, "w") as bundle:
                for name, data in sorted(members.items()):
                    entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                    entry.create_system = 3  # Canonical Unix metadata on all build hosts.
                    entry.external_attr = 0o100644 << 16
                    bundle.writestr(entry, data, compress_type=zipfile.ZIP_STORED)
        archive.chmod(0o755)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        sums.write_bytes(f"{digest}  {ARCHIVE_NAME}\n".encode("ascii"))
        return archive.replace(output / archive.name), sums.replace(output / sums.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    for artifact in build(ROOT, parser.parse_args().output):
        print(artifact)
