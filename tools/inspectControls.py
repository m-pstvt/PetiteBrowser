#!/usr/bin/env python3
"""Inspect live, clickable Playwright controls on a page.

Examples:
  python tools/inspectControls.py https://www.bbc.co.uk
  python tools/inspectControls.py https://www.bbc.co.uk --query "accept"
"""

from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.parse
import urllib.request


def header_value(headers: dict[str, str], name: str) -> str | None:
    target = name.casefold()
    return next((value for key, value in headers.items() if key.casefold() == target), None)


def call(request: urllib.request.Request) -> tuple[int, dict[str, str], str]:
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            return response.status, dict(response.headers.items()), response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers.items()), error.read().decode("utf-8", errors="replace")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="page to inspect")
    parser.add_argument("--query", default="cookie", help="case-insensitive control-label substring (default: cookie)")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Petite Browser base URL")
    args = parser.parse_args()
    base_url = args.base_url.rstrip("/")

    create = urllib.request.Request(
        f"{base_url}/v1/sessions",
        data=json.dumps({"url": args.url, "mode": "outline"}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    status, headers, body = call(create)
    if status >= 400:
        print(body)
        return 1
    session_id = header_value(headers, "X-Session-Id")
    page_id = header_value(headers, "X-Page-Id")
    if not session_id or not page_id:
        print("The API response did not include X-Session-Id and X-Page-Id headers.")
        return 1

    query = urllib.parse.urlencode({"q": args.query})
    controls = urllib.request.Request(
        f"{base_url}/v1/pages/{page_id}/controls?{query}",
        headers={"X-Session-Id": session_id},
    )
    status, _, body = call(controls)
    print(json.dumps(json.loads(body), indent=2) if body else "{}")
    return 0 if status < 400 else 1


if __name__ == "__main__":
    raise SystemExit(main())
