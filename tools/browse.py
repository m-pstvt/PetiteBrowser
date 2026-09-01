#!/usr/bin/env python3
"""Interactively exercise Petite Browser's V2 Markdown API."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def _request(method: str, url: str, *, payload: dict | None = None, headers: dict[str, str] | None = None) -> tuple[str, dict[str, str]]:
    request_headers = {"Accept": "text/markdown"}
    if headers:
        request_headers.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        request_headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=120) as response:
            return response.read().decode(), {key.casefold(): value for key, value in response.headers.items()}
    except HTTPError as error:
        detail = error.read().decode().strip()
        raise RuntimeError(f"Server returned {error.code}: {detail}") from error
    except URLError as error:
        raise RuntimeError(f"Cannot reach Petite Browser: {error.reason}") from error


def _post(url: str, *, payload: dict | None = None, headers: dict[str, str] | None = None) -> tuple[str, dict[str, str]]:
    return _request("POST", url, payload=payload, headers=headers)


def _get(url: str, *, headers: dict[str, str] | None = None) -> tuple[str, dict[str, str]]:
    return _request("GET", url, headers=headers)


def _delete(url: str, *, headers: dict[str, str] | None = None) -> tuple[str, dict[str, str]]:
    return _request("DELETE", url, headers=headers)


def _get_complete_text(endpoint: str, text_id: str, page_output: str, *, headers: dict[str, str]) -> tuple[str, dict[str, str]]:
    """Fetch all text chunks advertised by a v2 text handle."""
    advertised = re.search(rf"\[{re.escape(text_id)};w:(\d+)\]", page_output)
    first, response_headers = _get(f"{endpoint}?{urlencode({'start_word': 0, 'word_count': 100})}", headers=headers)
    footer = re.search(rf"\[{re.escape(text_id)};w:(\d+)-(\d+)/(\d+)\]", first)
    if not footer:
        return first, response_headers

    total = int(footer.group(3))
    if advertised:
        total = max(total, int(advertised.group(1)))
    parts = [first[:footer.start()].rstrip()] if first[:footer.start()].strip() else []
    start = int(footer.group(2)) + 1
    while start < total:
        chunk, response_headers = _get(
            f"{endpoint}?{urlencode({'start_word': start, 'word_count': 100})}", headers=headers
        )
        next_footer = re.search(rf"\[{re.escape(text_id)};w:(\d+)-(\d+)/(\d+)\]", chunk)
        if not next_footer:
            parts.append(chunk.rstrip())
            break
        body = chunk[:next_footer.start()].rstrip()
        if body:
            parts.append(body)
        next_start = int(next_footer.group(2)) + 1
        if next_start <= start:
            break
        start = next_start
        total = max(total, int(next_footer.group(3)))
    final_footer = f"[{text_id};w:0-{max(0, total - 1)}/{total}]"
    return "\n\n".join(parts) + "\n\n" + final_footer + "\n", response_headers


async def _prompt() -> str:
    return await asyncio.to_thread(input, "Enter lN/link, nN/navigation, iN [iN…]/items, bN/control, ax <query>/axtree-search, qN query/site-search, tN/text, xN(index,count)/xN(all), scroll, r ids/resolve, s words/search, fm/full-md, fh/full-html, or q: ")


async def browse(
    url: str,
    server: str,
    diagnostic_format: str | None = None,
    api_version: str = "v2",
) -> None:
    """Create one API session, then follow short IDs until the user quits."""
    server = server.rstrip("/")
    if api_version not in {"v2", "v3"}:
        raise ValueError("api_version must be v2 or v3")
    prefix = f"{server}/{api_version}"
    print(f"Requesting {url} from {prefix}…", flush=True)
    output, headers = await asyncio.to_thread(
        _post, f"{prefix}/sessions", payload={"url": url}
    )
    try:
        session_id = headers["x-session-id"]
        page_id = headers["x-page-id"]
    except KeyError as error:
        raise RuntimeError(
            "The server response did not include session metadata. Restart the FastAPI server with the current code."
        ) from error

    if diagnostic_format:
        try:
            output, _ = await asyncio.to_thread(
                _get,
                f"{prefix}/pages/{page_id}/source?{urlencode({'format': diagnostic_format})}",
                headers={"X-Session-Id": session_id},
            )
            print("\n" + output)
        finally:
            await asyncio.to_thread(
                _delete, f"{prefix}/sessions/{session_id}", headers={"X-Session-Id": session_id}
            )
        return

    while True:
        print("\n" + output)
        raw_selection = (await _prompt()).strip()
        selection = raw_selection.casefold()
        if selection == "q":
            try:
                await asyncio.to_thread(_delete, f"{prefix}/sessions/{session_id}", headers={"X-Session-Id": session_id})
                print("Closed the API session.", flush=True)
            except RuntimeError as error:
                print(error, flush=True)
            return
        ax_search = re.fullmatch(r"ax(?:\s+(.+))?|axtree-search\s+(.+)", raw_selection, re.IGNORECASE)
        if ax_search:
            query = next((value for value in ax_search.groups() if value), "").strip()
            if not query:
                print("Use ax <query> to search accessibility labels; full AXTree is diagnostic-only via tools/menu.py --axtree.", flush=True)
                continue
            print(f"Searching AXTree for {query!r} through the API…", flush=True)
            try:
                output, headers = await asyncio.to_thread(
                    _get,
                    f"{prefix}/pages/{page_id}/axtree/search?{urlencode({'query': query, 'limit': 20})}",
                    headers={"X-Session-Id": session_id},
                )
            except RuntimeError as error:
                print(error)
            continue
        site_search = re.fullmatch(r"(q\d+)\s+(.+)", raw_selection, re.IGNORECASE)
        if site_search:
            search_id, query = site_search.groups()
            print(f"Searching the site for {query!r} through the API…", flush=True)
            try:
                output, headers = await asyncio.to_thread(
                    _post,
                    f"{prefix}/pages/{page_id}/search/{search_id.casefold()}",
                    payload={"query": query},
                    headers={"X-Session-Id": session_id},
                )
                if "x-page-id" in headers:
                    page_id = headers["x-page-id"]
            except RuntimeError as error:
                print(error)
            continue
        if selection.startswith("s ") and selection[2:].strip():
            print(f"Searching for {selection[2:].strip()!r} through the API…", flush=True)
            try:
                output, headers = await asyncio.to_thread(
                    _get, f"{prefix}/pages/{page_id}/search?{urlencode({'query': selection[2:].strip()})}", headers={"X-Session-Id": session_id}
                )
            except RuntimeError as error:
                print(error)
            continue
        if selection in {"fm", "fh"}:
            diagnostic_format = "md" if selection == "fm" else "html"
            print(f"Fetching full rendered {diagnostic_format.upper()} through the API…", flush=True)
            try:
                diagnostic, _ = await asyncio.to_thread(
                    _get,
                    f"{prefix}/pages/{page_id}/source?{urlencode({'format': diagnostic_format})}",
                    headers={"X-Session-Id": session_id},
                )
                print("\n" + diagnostic)
            except RuntimeError as error:
                print(error)
            continue
        resolve_ids = selection[2:].split() if selection.startswith("r ") else (["scroll"] if selection == "scroll" else [])
        resolve_pattern = r"(?:[ltmb]\d+|x\d+(?:\((?:all|\d+,\d+)\))?|scroll)"
        if resolve_ids and all(re.fullmatch(resolve_pattern, handle_id) for handle_id in resolve_ids):
            print(f"Resolving {' '.join(resolve_ids)} through the API…", flush=True)
            try:
                output, headers = await asyncio.to_thread(
                    _post, f"{prefix}/pages/{page_id}/resolve", payload={"ids": resolve_ids}, headers={"X-Session-Id": session_id}
                )
                if "x-page-id" in headers:
                    page_id = headers["x-page-id"]
            except RuntimeError as error:
                print(error)
            continue
        item_ids = selection.split()
        if item_ids and all(re.fullmatch(r"i\d+", item_id) for item_id in item_ids):
            print(f"Fetching {' '.join(item_ids)} through the API…", flush=True)
            try:
                output, headers = await asyncio.to_thread(
                    _post, f"{prefix}/pages/{page_id}/items", payload={"ids": item_ids}, headers={"X-Session-Id": session_id}
                )
                if "x-page-id" in headers:
                    page_id = headers["x-page-id"]
            except RuntimeError as error:
                print(error)
            continue
        if not (re.fullmatch(r"[lbnx tmf]\d+".replace(" ", ""), selection)
                or re.fullmatch(r"x\d+\((?:all|\d+,\d+)\)", selection)):
            print("Enter lN, nN, iN [iN…], bN, ax/axtree, qN query, tN, xN, xN(index,count), xN(all), scroll, r IDs, s words, fm, fh, or q.", flush=True)
            continue
        kind = selection[0]
        action = {"l": "Following", "n": "Opening", "b": "Expanding", "x": "Fetching", "t": "Reading", "m": "Inspecting", "f": "Describing"}[kind]
        print(f"{action} {selection} through the API…", flush=True)
        try:
            request_headers = {"X-Session-Id": session_id}
            if kind == "l":
                output, headers = await asyncio.to_thread(_post, f"{prefix}/pages/{page_id}/links/{selection}/follow", headers=request_headers)
            elif kind == "b":
                output, headers = await asyncio.to_thread(_post, f"{prefix}/pages/{page_id}/controls/{selection}/expand", headers=request_headers)
            elif kind == "n":
                output, headers = await asyncio.to_thread(_get, f"{prefix}/pages/{page_id}/navigation/{selection}", headers=request_headers)
            elif kind == "x":
                output, headers = await asyncio.to_thread(
                    _post, f"{prefix}/pages/{page_id}/resolve", payload={"ids": [selection]}, headers=request_headers
                )
            elif kind == "t":
                output, headers = await asyncio.to_thread(
                    _get_complete_text, f"{prefix}/pages/{page_id}/text/{selection}", selection, output, headers=request_headers
                )
            elif kind == "m":
                output, headers = await asyncio.to_thread(_get, f"{prefix}/pages/{page_id}/media/{selection}", headers=request_headers)
            else:
                output, headers = await asyncio.to_thread(_get, f"{prefix}/pages/{page_id}/forms/{selection}", headers=request_headers)
            if "x-page-id" in headers:
                page_id = headers["x-page-id"]
        except RuntimeError as error:
            print(error)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Initial http(s) URL")
    parser.add_argument("--server", default="http://127.0.0.1:8000", help="Petite Browser API base URL")
    parser.add_argument("--api-version", choices=("v2", "v3"), default="v2", help="API projection to use (default: v2)")
    parser.add_argument("--full", choices=("md", "html"), help="Print the unsuppressed rendered page diagnostic and exit")
    args = parser.parse_args()
    asyncio.run(browse(args.url, args.server, args.full, args.api_version))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
