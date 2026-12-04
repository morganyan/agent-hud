#!/usr/bin/env python3
"""Fail if files or commits about to be published contain private data.

Without arguments it checks the names and contents of the files committed at HEAD. With --commits it checks
every file version, commit message and author or committer identity in a revision
range, as a pre-push hook would. --patterns adds regular expressions from a file
kept outside the repository (one per line, # for comments).
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

PRIVATE_FILES = {"PROJECT_STATE.md", "DECISIONS.md"}
GENERIC = {
    "home path": re.compile(
        rb"/(?:home|users)/[^/\s\"'<>]+|[a-z]:(?:\\\\|\\|/)+users(?:\\\\|\\|/)+",
        re.IGNORECASE,
    ),
    "email address": re.compile(rb"[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,24}\b"),
}
ALLOWED_EMAILS = re.compile(rb"(?:@users\.noreply\.github\.com|^noreply@anthropic\.com)$")
# Look like addresses but are systemd template units ("name@instance.service", the
# instance without dots, so no address can hide in it) or "@2x.png" image names.
NOT_EMAIL = re.compile(
    rb"^[^@]+@[^.@]+\.(?:service|socket|timer|target|path|mount|slice|scope)$|@\d+x\.png$"
)


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], capture_output=True, check=True).stdout


def _patterns(path: Path | None) -> dict[str, re.Pattern[bytes]]:
    patterns = dict(GENERIC)
    if path is not None:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if line and not line.startswith("#"):
                patterns[f"private pattern {number}"] = re.compile(line.encode(), re.IGNORECASE)
    return patterns


def _findings(where: str, data: bytes, patterns: dict[str, re.Pattern[bytes]]) -> list[str]:
    found = []
    for name, pattern in patterns.items():
        for match in pattern.finditer(data):
            text = match.group()
            if name == "email address" and (ALLOWED_EMAILS.search(text) or NOT_EMAIL.search(text)):
                continue
            line = data.count(b"\n", 0, match.start()) + 1
            found.append(f"{where}:{line}: {name}")
    return found


def _check_tree(
    commit: str, patterns: dict[str, re.Pattern[bytes]], seen: set[str], label: str
) -> list[str]:
    """Check committed names and contents (a symlink's blob is its target path)."""
    found = []
    for entry in _git("ls-tree", "-r", "-z", commit).split(b"\0"):
        if not entry:
            continue
        info, raw_name = entry.split(b"\t", 1)
        kind, blob = info.split()[1:3]
        name = raw_name.decode(errors="replace")
        where = f"{label}{name}"
        if Path(name).name in PRIVATE_FILES:
            found.append(f"{where}: private tracking document")
        found += [f"{line} (file name)" for line in _findings(where, raw_name, patterns)]
        if kind == b"blob" and blob.decode() not in seen:
            seen.add(blob.decode())
            found += _findings(where, _git("cat-file", "blob", blob.decode()), patterns)
    return found


def check_tree(patterns: dict[str, re.Pattern[bytes]]) -> list[str]:
    return _check_tree("HEAD", patterns, set(), "")


def check_commits(revisions: str, patterns: dict[str, re.Pattern[bytes]]) -> list[str]:
    found = []
    seen: set[str] = set()
    for commit in _git("rev-list", revisions).decode().split():
        label = f"commit {commit[:12]}"
        meta = _git("show", "-s", "--format=%an%x00%ae%x00%cn%x00%ce%x00%B", commit)
        author, author_email, committer, committer_email, message = meta.split(b"\0", 4)
        for role, name, email in (
            ("author", author, author_email),
            ("committer", committer, committer_email),
        ):
            if not ALLOWED_EMAILS.search(email):
                found.append(f"{label}: {role} email is not a noreply address")
            found += _findings(f"{label} {role} name", name, patterns)
        found += _findings(f"{label} message", message, patterns)
        found += _check_tree(commit, patterns, seen, f"{label}:")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--commits", metavar="RANGE", help="check a revision range, e.g. main")
    parser.add_argument("--patterns", type=Path, help="file with extra private patterns")
    args = parser.parse_args(argv)
    patterns = _patterns(args.patterns)
    found = check_commits(args.commits, patterns) if args.commits else check_tree(patterns)
    for line in found:
        print(line, file=sys.stderr)
    if found:
        print(f"check_public: {len(found)} problem(s); nothing may be published", file=sys.stderr)
        return 1
    print("check_public: clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
