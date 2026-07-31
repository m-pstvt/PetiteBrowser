#!/usr/bin/env python3
"""Interactively exercise Petite Browser's FastAPI session and link-following API."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def _post(url: str, *, payload: dict | None = None, headers: dict[str, str] | None = None) -> tuple[str, dict[str, str]]:
    request_headers = {"Accept": "text/markdown"}
    if headers:
        request_headers.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        request_headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=request_headers, method="POST")
    try:
        with urlopen(request, timeout=120) as response:
            return response.read().decode(), {key.casefold(): value for key, value in response.headers.items()}
    except HTTPError as error:
        detail = error.read().decode().strip()
        raise RuntimeError(f"Server returned {error.code}: {detail}") from error
    except URLError as error:
        raise RuntimeError(f"Cannot reach Petite Browser: {error.reason}") from error


async def _prompt() -> str:
    return await asyncio.to_thread(input, "Enter lN to follow, bN to read, tN to select, or q to quit: ")


async def browse(url: str, server: str) -> None:
    """Create one API session, then follow short IDs until the user quits."""
    server = server.rstrip("/")
    print(f"Requesting {url} from {server}…", flush=True)
    output, headers = await asyncio.to_thread(_post, f"{server}/v1/sessions", payload={"url": url, "mode": "outline"})
    try:
        session_id = headers["x-session-id"]
        page_id = headers["x-page-id"]
    except KeyError as error:
        raise RuntimeError(
            "The server response did not include session metadata. Restart the FastAPI server with the current code."
        ) from error

    while True:
        print("\n" + output)
        selection = (await _prompt()).strip().casefold()
        if selection == "q":
            print("Leaving the API session to expire.", flush=True)
            return
        if selection in {"m1", "f1"}:
            print(f"{selection} is a collapsed region marker, not an action.", flush=True)
            continue
        if not re.fullmatch(r"[lbt]\d+", selection):
            print("Enter a displayed lN, bN, or tN ID (or q).", flush=True)
            continue
        action = "Reading" if selection.startswith("b") else ("Selecting" if selection.startswith("t") else "Following")
        print(f"{action} {selection or '(empty)'} through the API…", flush=True)
        try:
            endpoint = (
                f"{server}/v1/pages/{page_id}/sections" if selection.startswith("b")
                else f"{server}/v1/pages/{page_id}/controls/{selection}/select" if selection.startswith("t")
                else f"{server}/v1/pages/{page_id}/links/{selection}/follow"
            )
            payload = {"ids": [selection]} if selection.startswith("b") else None
            output, headers = await asyncio.to_thread(
                _post, endpoint, payload=payload, headers={"X-Session-Id": session_id}
            )
            if "x-page-id" in headers:
                page_id = headers["x-page-id"]
        except RuntimeError as error:
            print(error)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Initial http(s) URL")
    parser.add_argument("--server", default="http://127.0.0.1:8000", help="Petite Browser API base URL")
    args = parser.parse_args()
    asyncio.run(browse(args.url, args.server))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
