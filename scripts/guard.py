#!/usr/bin/env python3
"""Pre-commit guard: refuse media files, cookie jars, .env files, and anything that looks like a key."""

from __future__ import annotations

import re
import sys
from pathlib import Path

MEDIA = {
    ".mp4",
    ".m4a",
    ".mp3",
    ".webm",
    ".mov",
    ".mkv",
    ".wav",
    ".part",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
}
SECRET = re.compile(
    rb"sk-or-v1-[A-Za-z0-9]{16,}|sk-ant-[A-Za-z0-9_-]{16,}|gsk_[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}"
    rb"|\bsessionid(?:_ss)?\s*[=\t]\s*[a-f0-9]{16,}|\bmsToken\s*[=\t]\s*[A-Za-z0-9_-]{20,}"
)


def main(paths: list[str]) -> int:
    bad: list[str] = []
    for name in paths:
        p = Path(name)
        if p.suffix.lower() in MEDIA:
            bad.append(f"{name}: media file (media is never committed)")
        elif "cookie" in p.name.lower() and p.suffix == ".txt":
            bad.append(f"{name}: cookie jar")
        elif p.name == ".env" or (p.name.startswith(".env.") and p.name != ".env.example"):
            bad.append(f"{name}: env file with secrets")
        elif p.is_file() and SECRET.search(p.read_bytes()):
            bad.append(f"{name}: looks like it contains an API key or session cookie")
    for b in bad:
        print(f"blocked: {b}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
