"""Opt-in, offline regression tests through MCP, HTTP, and real Chromium."""

import asyncio
from contextlib import asynccontextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import socket
import sys
from threading import Thread
from time import monotonic, sleep

import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from petite_browser.main import app


pytestmark = pytest.mark.skipif(
    os.getenv("PETITE_RUN_RELEASE_GATE") != "1",
    reason="Set PETITE_RUN_RELEASE_GATE=1 with Playwright Chromium installed.",
)


@pytest.fixture(scope="module")
def servers():
    root = Path(__file__).parent / "fixtures" / "release"
    fixtures = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=root)
    )
    fixtures_thread = Thread(target=fixtures.serve_forever, daemon=True)
    api = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    with fixtures, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        api_port = listener.getsockname()[1]
        api_thread = Thread(target=api.run, kwargs={"sockets": [listener]}, daemon=True)
        fixtures_thread.start()
        api_thread.start()
        try:
            deadline = monotonic() + 10
            while not api.started and api_thread.is_alive() and monotonic() < deadline:
                sleep(0.02)
            assert api.started, "Local Petite API did not start"
            yield f"http://127.0.0.1:{api_port}", f"http://127.0.0.1:{fixtures.server_port}"
        finally:
            api.should_exit = True
            api_thread.join(timeout=10)
            fixtures.shutdown()
            fixtures_thread.join(timeout=5)


@asynccontextmanager
async def journey(servers, path, version=None):
    api, origin = servers
    args = ["-m", "petite_browser.mcp_server", "--server", api]
    if version:
        args.extend(("--api-version", version))
    config = StdioServerParameters(command=sys.executable, args=args)
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()
        calls = chars = 0
        started = monotonic()

        async def invoke(tool, **kwargs):
            nonlocal calls, chars
            response = await client.call_tool(tool, kwargs)
            output = "\n".join(block.text for block in response.content if block.type == "text")
            assert not response.isError and not output.lstrip().startswith("[error:"), output
            calls += 1
            chars += len(output)
            return output

        opened = await invoke("open_page", url=origin + path)
        session_id = re.search(r"\[session:([^\]]+)\]", opened)
        assert session_id, opened

        async def call(tool, **kwargs):
            return await invoke(tool, session_id=session_id[1], **kwargs)

        try:
            yield opened, call
            print(f"{version or 'default'} {path}: {calls} calls, {chars} response chars, "
                  f"{monotonic() - started:.2f}s")
        finally:
            await call("close_session")


def handle(output, pattern):
    match = re.search(pattern, output)
    assert match, output
    return match[1]


@pytest.mark.parametrize("version", [None, "v2"], ids=["default", "v2"])
def test_navigation(servers, version):
    async def run():
        async with journey(servers, "/", version) as (opened, call):
            link = handle(opened, r"Observatory opening report.*?\[(l\d+)")
            article = await call("follow_link", link_id=link)
            assert "14 March 1986" in article

    asyncio.run(run())


@pytest.mark.parametrize("version", [None, "v2"], ids=["default", "v2"])
def test_site_search(servers, version):
    async def run():
        async with journey(servers, "/", version) as (opened, call):
            search = handle(opened, r"\[(q\d+)\]")
            link = handle(opened, r"Observatory opening report.*?\[(l\d+)")
            results = await call("site_search", search_id=search, query="observatory")
            assert "Search results for observatory" in results
            # The result can reuse the handle without sending its label again.
            assert f"[{link}]" in results
            assert "14 March 1986" in await call("follow_link", link_id=link)

    asyncio.run(run())


def test_stacked_overlays(servers):
    async def run():
        async with journey(servers, "/overlays.html") as (_, call):
            overlays = await call("overlay")
            assert "Site notice" in overlays and "Shipping country" in overlays
            close = r"\[close:(o[\w-]+)\]"
            assert len(re.findall(close, overlays)) == 1, overlays
            remaining = await call("overlay", close_handle=handle(overlays, close))
            assert "Shipping country" in remaining and "Site notice" not in remaining
            shipping = await call("overlay")
            result = await call("overlay", close_handle=handle(shipping, close))
            assert "No visible overlays" in result
            assert re.search(r"Sizes.*\bM\b", result), result
            assert "Country selected" not in await call("get_page")

    asyncio.run(run())


def test_reload_recovery(servers):
    async def run():
        async with journey(servers, "/recovery.html") as (opened, call):
            assert "[incomplete]" not in opened
            assert opened.index("Desk Lamp 0") < opened.index("White Reading Lamp")
            controls = await call("resolve_handles", handle_ids=["c1"])
            for prefix in "gka":
                action = handle(controls, rf"\[({prefix}[\w-]+)\]")
                controls = await call("browser_action", action=action)
            assert "[incomplete]" in controls and "[reload]" in controls
            assert "White Reading Lamp" not in controls
            recovered = await call("resolve_handles", handle_ids=["reload"])
            assert "[incomplete]" not in recovered
            assert "White Reading Lamp — £18" in recovered
            assert recovered.index("White Reading Lamp") < recovered.index("Desk Lamp 3")
            assert handle(controls, r"\[page:(p\d+)\]") != handle(recovered, r"\[page:(p\d+)\]")

    asyncio.run(run())
