#!/usr/bin/env python3
"""Create a session and print its post-consent Crawl4AI Markdown."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path


def call(request: urllib.request.Request) -> tuple[int, dict[str, str], str]:
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            return response.status, dict(response.headers.items()), response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers.items()), error.read().decode("utf-8", errors="replace")


def header_value(headers: dict[str, str], name: str) -> str | None:
    return next((value for key, value in headers.items() if key.casefold() == name.casefold()), None)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="page to inspect")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--output", type=Path, help="write Markdown to this file")
    args = parser.parse_args()
    base_url = args.base_url.rstrip("/")
    create = urllib.request.Request(
        f"{base_url}/v1/sessions",
        data=json.dumps({"url": args.url, "mode": "outline"}).encode(),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    status, headers, body = call(create)
    if status >= 400:
        print(body, file=sys.stderr)
        return 1
    session_id = header_value(headers, "X-Session-Id")
    page_id = header_value(headers, "X-Page-Id")
    if not session_id or not page_id:
        print("missing session metadata", file=sys.stderr)
        return 1
    status, _, markdown = call(urllib.request.Request(f"{base_url}/v1/pages/{page_id}/cai", headers={"X-Session-Id": session_id}))
    if status >= 400:
        print(markdown, file=sys.stderr)
        return 1
    if args.output:
        args.output.write_text(markdown)
        print(f"saved: {args.output}")
    else:
        print(markdown, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
