#!/usr/bin/env python3
"""Print DOM hierarchy, content geometry, or the V3 Petite Page Map for a URL."""

from __future__ import annotations

import argparse
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


_GEOMETRY_LINE = re.compile(r"^(?P<indent>\s*)- `(?P<tag>[^`]+)`(?: role:[^ ]+)? \[[^]]+\](?P<repeat> \[repeating:[^]]+\])?(?: (?P<text>.*))?$")


def humanize_geometry(markdown: str) -> str:
    """Remove diagnostic geometry from a tree without changing its nesting."""
    lines: list[str] = []
    for line in markdown.splitlines():
        if line.startswith("[session:") or line.startswith("[coordinates:"):
            continue
        match = _GEOMETRY_LINE.match(line)
        if not match:
            lines.append(line)
            continue
        text = (match.group("text") or "").strip()
        # A text-bearing generic wrapper is only a vehicle for its text. Keep
        # structural tags such as ul/li when they have no local text.
        label = text or match.group("tag")
        if match.group("repeat"):
            label += match.group("repeat")
        lines.append(f"{match.group('indent')}- {label}")
    return "\n".join(lines).rstrip() + "\n"


def request(method: str, url: str, *, payload: dict | None = None, headers: dict[str, str] | None = None) -> tuple[str, dict[str, str]]:
    request_headers = {"Accept": "text/markdown"}
    request_headers.update(headers or {})
    data = json.dumps(payload).encode() if payload is not None else None
    if data is not None:
        request_headers["Content-Type"] = "application/json"
    try:
        with urlopen(Request(url, data=data, headers=request_headers, method=method), timeout=120) as response:
            return response.read().decode(), {key.casefold(): value for key, value in response.headers.items()}
    except HTTPError as error:
        raise RuntimeError(f"Server returned {error.code}: {error.read().decode().strip()}") from error
    except URLError as error:
        raise RuntimeError(f"Cannot reach Petite Browser: {error.reason}") from error


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Initial http(s) URL")
    parser.add_argument("--server", default="http://127.0.0.1:8000", help="Petite Browser API base URL")
    parser.add_argument("--api-version", choices=("v2", "v3"), default="v2", help="API projection to use (default: v2)")
    parser.add_argument("--visible", "--viewport-only", dest="viewport_only", action="store_true", help="Show only nodes intersecting the initial viewport")
    parser.add_argument("--geometry", action="store_true", help="Print content-only rendered geometry instead of the raw DOM hierarchy")
    parser.add_argument("--axtree", action="store_true", help="Print the complete Chromium accessibility tree for diagnostics")
    parser.add_argument("--ax-search", metavar="QUERY", help="Search Chromium accessibility labels and print compact matches")
    parser.add_argument("--include-ignored", action="store_true", help="Include AXTree nodes ignored by accessibility")
    parser.add_argument("--patterns", action="store_true", help="Print inferred repeated-subtree patterns")
    parser.add_argument("--projection", action="store_true", help="Print the compact geometry projection")
    parser.add_argument("--map", action="store_true", help="Print the V3 PPM regions and collections")
    parser.add_argument("--map-json", action="store_true", help="Print the machine-readable V3 PPM JSON graph")
    parser.add_argument("--human", action="store_true", help="Hide diagnostic tags and coordinates while preserving geometry indentation")
    parser.add_argument("--max-nodes", type=int, default=2000, help="Maximum DOM nodes to print (default: 2000)")
    args = parser.parse_args()

    server = args.server.rstrip("/")
    prefix = f"{server}/{args.api_version}"
    if (args.map or args.map_json) and args.api_version != "v3":
        parser.error("--map/--map-json requires --api-version v3")
    session_output, headers = request("POST", f"{prefix}/sessions", payload={"url": args.url})
    session_id = headers.get("x-session-id")
    page_id = headers.get("x-page-id")
    if not session_id or not page_id:
        raise RuntimeError("Session response did not include X-Session-Id and X-Page-Id headers")
    try:
        query = f"viewport_only={'true' if args.viewport_only else 'false'}&max_nodes={max(100, min(args.max_nodes, 10000))}"
        endpoint = "map" if (args.map or args.map_json) else ("projection" if args.projection else ("patterns" if args.patterns else ("axtree" if args.axtree else ("axtree/search" if args.ax_search else ("geometry" if args.geometry else "hierarchy")))))
        if endpoint == "map" and args.map_json:
            query += "&format=json"
        if endpoint == "axtree":
            query = f"max_nodes={max(100, min(args.max_nodes, 10000))}&include_ignored={'true' if args.include_ignored else 'false'}"
        elif endpoint == "axtree/search":
            from urllib.parse import urlencode
            query = urlencode({"query": args.ax_search, "limit": 20})
        output, _ = request("GET", f"{prefix}/pages/{page_id}/{endpoint}?{query}", headers={"X-Session-Id": session_id})
        if args.human and endpoint == "geometry":
            output = humanize_geometry(output)
        print(output, end="")
    finally:
        request("DELETE", f"{prefix}/sessions/{session_id}", headers={"X-Session-Id": session_id})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
