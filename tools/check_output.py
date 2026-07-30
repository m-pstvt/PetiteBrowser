#!/usr/bin/env python3
"""Compare Petite Browser output modes from the terminal.

Examples:
  python tools/check_output.py https://www.bing.com
  python tools/check_output.py https://www.bing.com --save-dir /tmp/petite-output
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path


def request(base_url: str, url: str, mode: str, *, as_json: bool) -> tuple[int, dict[str, str], str]:
    headers = {"Content-Type": "application/json"}
    if as_json:
        headers["Accept"] = "application/json"
    body = json.dumps({"url": url, "mode": mode}).encode()
    outgoing = urllib.request.Request(f"{base_url.rstrip('/')}/v1/sessions", body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(outgoing, timeout=90) as response:
            return response.status, dict(response.headers.items()), response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers.items()), error.read().decode("utf-8", errors="replace")


def request_ocr(base_url: str, session_id: str, page_id: str) -> tuple[int, str]:
    outgoing = urllib.request.Request(
        f"{base_url.rstrip('/')}/v1/pages/{page_id}/ocr",
        headers={"X-Session-Id": session_id},
    )
    try:
        with urllib.request.urlopen(outgoing, timeout=90) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", errors="replace")

def header_value(headers: dict[str, str], name: str) -> str | None:
    """Read an HTTP header without depending on a server's chosen casing."""
    target = name.casefold()
    return next((value for key, value in headers.items() if key.casefold() == target), None)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", nargs="?", default="https://www.bing.com", help="page to inspect")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Petite Browser base URL")
    parser.add_argument("--save-dir", type=Path, help="directory in which to save complete responses")
    parser.add_argument("--ocr", action="store_true", help="create a session then print both raw OCR viewport samples")
    parser.add_argument("--spike", action="store_true", help="run the local Crawl4AI/OCR evaluation spike")
    parser.add_argument("--spike-output-dir", type=Path, default=Path("spike-output"), help="artifact directory used with --spike")
    parser.add_argument("--preview-lines", type=int, default=24, help="body lines to print per response")
    selector = parser.add_mutually_exclusive_group()
    selector.add_argument("--full", action="store_true", help="show full Crawl4AI Markdown only")
    selector.add_argument("--json", action="store_true", help="show JSON outline only")
    selector.add_argument("--all", action="store_true", help="compare compact Markdown, full Markdown, and JSON")
    args = parser.parse_args()

    if args.spike:
        command = [sys.executable, str(Path(__file__).with_name("run_spike.py")), args.url, "--output-dir", str(args.spike_output_dir)]
        return subprocess.run(command, check=False).returncode

    if args.ocr:
        status, headers, body = request(args.base_url, args.url, "outline", as_json=False)
        if status >= 400:
            print(body)
            return 1
        session_id = header_value(headers, "X-Session-Id")
        page_id = header_value(headers, "X-Page-Id")
        if not session_id or not page_id:
            print("missing session metadata in create-session response", file=sys.stderr)
            return 1
        status, body = request_ocr(args.base_url, session_id, page_id)
        print(f"=== OCR | HTTP {status} ===\n{body}")
        return 0 if status < 400 else 1

    if args.full:
        variants = (("full", False),)
    elif args.json:
        variants = (("outline JSON", True),)
    elif args.all:
        variants = (("outline", False), ("full", False), ("outline JSON", True))
    else:
        variants = (("outline", False),)
    if args.save_dir:
        args.save_dir.mkdir(parents=True, exist_ok=True)

    for label, as_json in variants:
        mode = "outline" if label == "outline JSON" else label
        status, headers, body = request(args.base_url, args.url, mode, as_json=as_json)
        estimate = max(1, len(body) // 4)
        print(f"\n=== {label} | HTTP {status} | {len(body):,} chars | ~{estimate:,} tokens ===")
        for name in ("content-type", "x-session-id", "x-page-id", "x-session-expires-at"):
            if value := header_value(headers, name):
                print(f"{name}: {value}")
        print("\n".join(body.splitlines()[: args.preview_lines]))
        if len(body.splitlines()) > args.preview_lines:
            print("… preview truncated; use --save-dir or increase --preview-lines")
        if args.save_dir:
            suffix = "json" if as_json else "md"
            target = args.save_dir / f"{mode}.{suffix}"
            target.write_text(body)
            print(f"saved: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
