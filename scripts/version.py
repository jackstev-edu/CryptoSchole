#!/usr/bin/env python3
"""One version number, kept in step everywhere it has to appear.

    python scripts/version.py check              every copy agrees with the VERSION file
    python scripts/version.py check --tag v0.2.0 ...and with the tag being released
    python scripts/version.py set 0.3.0          write a new version everywhere

Releasing:  python scripts/version.py set X.Y.Z  →  commit  →  push  →  git tag vX.Y.Z  →  push the tag.
The Release workflow refuses a tag that does not match, so an installed copy always runs
the image built from the same commit as its launcher and config files.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")

#: (file, pattern with one group around the version, what it is)
TEXT_SPOTS = (
    ("backend/pyproject.toml", r'(?m)^version = "([^"]+)"', "backend package"),
    ("backend/cryptoschole/__init__.py", r'(?m)^__version__ = "([^"]+)"', "backend __version__"),
    ("backend/uv.lock", r'name = "cryptoschole"\nversion = "([^"]+)"', "backend lock file"),
    ("docker-compose.yml", r"ghcr\.io/jackstev-edu/cryptoschole:v([0-9][^}\s]*)\}", "image an installed copy downloads"),
)
JSON_SPOTS = (
    ("frontend/package.json", (("version",),)),
    ("frontend/package-lock.json", (("version",), ("packages", "", "version"))),
)


def read_all() -> dict[str, str]:
    found = {"VERSION": (ROOT / "VERSION").read_text(encoding="utf-8").strip()}
    for rel, pattern, _ in TEXT_SPOTS:
        match = re.search(pattern, (ROOT / rel).read_text(encoding="utf-8"))
        found[rel] = match.group(1) if match else "<missing>"
    for rel, paths in JSON_SPOTS:
        data = json.loads((ROOT / rel).read_text(encoding="utf-8"))
        for path in paths:
            node = data
            for key in path:
                node = node.get(key, {}) if isinstance(node, dict) else {}
            found[f"{rel}:{'.'.join(k or '(root)' for k in path)}"] = node if isinstance(node, str) else "<missing>"
    return found


def check(tag: str | None) -> int:
    found = read_all()
    version = found["VERSION"]
    problems = [f"  {where}: {value}" for where, value in found.items() if value != version]
    if not SEMVER.match(version):
        problems.append(f"  VERSION is not MAJOR.MINOR.PATCH: {version!r}")
    if tag is not None and tag != f"v{version}":
        problems.append(f"  tag {tag} does not match VERSION {version} (expected v{version})")
    if problems:
        print(f"Version mismatch (VERSION says {version}):\n" + "\n".join(problems))
        print("Fix with:  python scripts/version.py set <version>")
        return 1
    print(f"version {version}: all {len(found)} copies agree" + (f", tag {tag} matches" if tag else ""))
    return 0


def set_version(version: str) -> int:
    if not SEMVER.match(version):
        print(f"{version!r} is not MAJOR.MINOR.PATCH")
        return 1
    (ROOT / "VERSION").write_text(version + "\n", encoding="utf-8", newline="\n")
    for rel, pattern, what in TEXT_SPOTS:
        path = ROOT / rel
        text = path.read_text(encoding="utf-8")
        match = re.search(pattern, text)
        if not match:
            print(f"could not find the {what} version in {rel}")
            return 1
        path.write_text(text[: match.start(1)] + version + text[match.end(1):], encoding="utf-8", newline="\n")
    for rel, paths in JSON_SPOTS:
        # Edited as text (the first N "version" fields are the project's own) so npm's formatting is untouched.
        path = ROOT / rel
        text = path.read_text(encoding="utf-8")
        text, count = re.subn(r'(?m)^(\s*"version": ")[^"]+(")', lambda m: m.group(1) + version + m.group(2), text, count=len(paths))
        if count != len(paths):
            print(f"could not find the version in {rel}")
            return 1
        path.write_text(text, encoding="utf-8", newline="\n")
    return check(None)


def main(argv: list[str]) -> int:
    if len(argv) >= 1 and argv[0] == "check":
        tag = argv[2] if len(argv) == 3 and argv[1] == "--tag" else None
        if len(argv) not in (1, 3):
            print(__doc__)
            return 2
        return check(tag)
    if len(argv) == 2 and argv[0] == "set":
        return set_version(argv[1])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
