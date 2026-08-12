#!/usr/bin/env python3
"""Check the Petite Browser MCP server from a terminal without opening ports."""

from __future__ import annotations

import argparse
import asyncio
import re
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


SESSION_RE = re.compile(r"\[session:([^\]]+)\]")
PAGE_RE = re.compile(r"\[page:([^\]]+)\]")


def result_text(result) -> str:
    return "\n".join(
        block.text for block in result.content if getattr(block, "type", None) == "text"
    )


async def check(server_url: str, url: str | None, query: str | None) -> int:
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "petite_browser.mcp_server", "--server", server_url],
    )
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            names = [tool.name for tool in listed.tools]
            print("MCP connection: OK")
            print(f"Tools ({len(names)}): {', '.join(names)}")

            if not url:
                return 0

            opened = await session.call_tool("open_page", {"url": url})
            opened_text = result_text(opened)
            print("\n--- open_page ---\n")
            print(opened_text)

            session_match = SESSION_RE.search(opened_text)
            page_match = PAGE_RE.search(opened_text)
            if not session_match or not page_match:
                print("\nCould not find session/page handles in open_page response.", file=sys.stderr)
                return 2

            if query:
                searched = await session.call_tool(
                    "search_page",
                    {
                        "session_id": session_match.group(1),
                        "page_id": page_match.group(1),
                        "query": query,
                    },
                )
                print("\n--- search_page ---\n")
                print(result_text(searched))

            await session.call_tool(
                "close_session",
                {"session_id": session_match.group(1)},
            )
            print("\nMCP round-trip: OK")
            return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--server",
        default="http://127.0.0.1:8000",
        help="Petite Browser API URL inside this container",
    )
    parser.add_argument("--url", help="Optional URL to open through MCP")
    parser.add_argument("--search", help="Optional page query after opening --url")
    args = parser.parse_args()
    if args.search and not args.url:
        parser.error("--search requires --url")
    return asyncio.run(check(args.server, args.url, args.search))


if __name__ == "__main__":
    raise SystemExit(main())
