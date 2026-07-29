#!/usr/bin/env python3
"""Safely replace exact text in a local file.

The expected text must occur exactly once by default. The file is replaced
atomically only after all validation succeeds.
"""

from __future__ import annotations

import argparse
import os
import tempfile
from pathlib import Path


def read_argument(value: str | None, file_name: str | None, label: str) -> str:
    if (value is None) == (file_name is None):
        raise ValueError(f"provide exactly one of --{label} or --{label}-file")
    return value if value is not None else Path(file_name).read_text()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="file to update")
    parser.add_argument("--expected", help="exact text that must be replaced")
    parser.add_argument("--expected-file", help="file containing exact expected text")
    parser.add_argument("--replacement", help="replacement text")
    parser.add_argument("--replacement-file", help="file containing replacement text")
    parser.add_argument("--count", type=int, default=1, help="required occurrence count (default: 1)")
    args = parser.parse_args()

    try:
        expected = read_argument(args.expected, args.expected_file, "expected")
        replacement = read_argument(args.replacement, args.replacement_file, "replacement")
    except ValueError as error:
        parser.error(str(error))

    if args.count < 1:
        parser.error("--count must be positive")
    if not args.path.is_file():
        parser.error(f"not a regular file: {args.path}")

    original = args.path.read_text()
    matches = original.count(expected)
    if matches != args.count:
        parser.error(f"expected {args.count} occurrence(s), found {matches}; file not changed")

    updated = original.replace(expected, replacement, args.count)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=args.path.parent, delete=False) as handle:
        handle.write(updated)
        temporary_path = Path(handle.name)
    temporary_path.chmod(args.path.stat().st_mode)
    os.replace(temporary_path, args.path)
    print(f"updated {args.path}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
