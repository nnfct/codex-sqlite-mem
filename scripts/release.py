"""Publish the current, already-pushed version tag to GitHub Releases."""

import argparse
import re
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path

from build import ROOT, build


def output(*command: str) -> str:
    return subprocess.check_output(command, cwd=ROOT, text=True).strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", help="Release tag, for example v0.1.0")
    parser.add_argument("--notes-file", type=Path, help="Markdown release notes")
    args = parser.parse_args()
    tag = args.tag
    version = runpy.run_path(str(ROOT / "codex_recall" / "__init__.py"))["__version__"]
    installer_tag = runpy.run_path(str(ROOT / "install.py"))["TAG"]
    if installer_tag != tag:
        parser.error(f"Installer is pinned to {installer_tag}, expected {tag}")
    if tag != f"v{version}":
        parser.error(f"Tag must match package version v{version}")
    if output("git", "status", "--porcelain"):
        parser.error("Commit the intended release changes and use a clean checkout")
    origin = output("git", "remote", "get-url", "origin").rstrip("/")
    match = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+)",
        origin,
    )
    if not match:
        parser.error("Expected a github.com HTTPS or SSH origin")
    repo = match.group(1).removesuffix(".git")
    ref = f"refs/tags/{tag}"
    head = output("git", "rev-parse", "HEAD")
    local = output("git", "rev-parse", "--verify", ref + "^{commit}")
    refs = output("git", "ls-remote", "origin", ref, ref + "^{}")
    remote = {name: sha for sha, name in (line.split() for line in refs.splitlines())}
    if local != head or remote.get(ref + "^{}", remote.get(ref)) != head:
        parser.error("The local and pushed version tag must both resolve to HEAD")

    subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=ROOT, check=True,
    )
    artifacts = build(ROOT, ROOT / "dist")
    subprocess.run([sys.executable, str(artifacts[0]), "--version"], cwd=ROOT, check=True)
    if output("git", "status", "--porcelain") or output("git", "rev-parse", "HEAD") != head:
        parser.error("Checkout changed during testing or packaging")
    notes = ["--notes-file", str(args.notes_file.resolve())] if args.notes_file else ["--generate-notes"]
    subprocess.run(
        ["gh", "release", "create", tag, "--repo", repo, "--verify-tag",
         "--title", tag, *notes, *(str(path) for path in artifacts)],
        cwd=ROOT, check=True,
    )
    with tempfile.TemporaryDirectory() as temporary:
        subprocess.run(
            ["gh", "release", "download", tag, "--repo", repo, "--dir", temporary,
             "--pattern", artifacts[0].name, "--pattern", artifacts[1].name],
            cwd=ROOT, check=True,
        )
        for artifact in artifacts:
            if (Path(temporary) / artifact.name).read_bytes() != artifact.read_bytes():
                raise SystemExit(f"Published asset does not match the build: {artifact.name}")
    print(f"Verified release assets for {repo} {tag}")


if __name__ == "__main__":
    main()
