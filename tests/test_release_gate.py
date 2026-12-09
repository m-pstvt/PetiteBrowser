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
import httpx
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

    class FixtureHandler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/?q=blocked":
                self.send_response(302)
                self.send_header("Location", "/challenge.html")
                self.end_headers()
                return
            super().do_GET()

        def end_headers(self):
            if self.path == "/header-challenge":
                self.send_header("cf-mitigated", "challenge")
            super().end_headers()

        def translate_path(self, path):
            if path in {"/debugger-test", "/watch"}:
                return str(Path(__file__).resolve().parents[1] / "benchmark" / "browse_page.html")
            if path == "/header-challenge":
                return str(root / "ordinary-article.html")
            return super().translate_path(path)

    fixtures = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(FixtureHandler, directory=root)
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


@pytest.mark.parametrize(("path", "expected"), [
    ("/challenge.html", "[blocked] Cloudflare human verification required."),
    ("/header-challenge", "[blocked] Cloudflare human verification required."),
    ("/access-denied.html", "[blocked] Cloudflare denied access."),
    ("/ordinary-article.html", "Ordinary article"),
])
def test_cloudflare_detection(servers, path, expected):
    async def run():
        async with journey(servers, path) as (opened, call):
            assert expected in opened, opened
            if expected.startswith("[blocked]"):
                assert "Draft forms" not in opened and "synthetic-fixture" not in opened
                assert expected in await call("get_page")
    asyncio.run(asyncio.wait_for(run(), timeout=12))


def test_cloudflare_follow_and_site_search(servers):
    async def run():
        async with journey(servers, "/?show=restricted") as (opened, call):
            link = handle(opened, r"Restricted report.*?\[(l\d+)")
            followed = await call("follow_link", link_id=link)
            assert followed.startswith("[blocked]") and "[page:p2]" in followed
        async with journey(servers, "/") as (opened, call):
            search = handle(opened, r"\[(q\d+)\]")
            results = await call("site_search", search_id=search, query="blocked")
            assert results.startswith("[blocked]") and "[page:p2]" in results
    asyncio.run(asyncio.wait_for(run(), timeout=15))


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


@pytest.mark.parametrize("suffix", ["", "?mode=direct", "?mode=accept-only"])
def test_cookie_consent_without_dialog_markup(servers, suffix):
    async def run():
        async with journey(servers, "/consent.html" + suffix) as (_, call):
            overlays = await call("overlay")
            if suffix == "?mode=accept-only":
                assert "cookie consent unresolved" in overlays
                assert "[close:" not in overlays
                source = await call("diagnostic_source", format="html")
                assert '<p id="consent-result">No consent choice made.</p>' in source
            else:
                assert "Delivery destination" in overlays and "cookie consent unresolved" not in overlays
                source = await call("diagnostic_source", format="html")
                assert '<p id="consent-result">Optional cookies rejected.</p>' in source
                assert "<title>Consent and shipping fixture</title>" in source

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


def test_draft_forms(servers):
    async def run():
        async with journey(servers, "/forms.html") as (opened, call):
            basic = handle(opened, r"Basic application \[(f[\w-]+)\]")
            conditional = handle(opened, r"Conditional application \[(f[\w-]+)\]")
            draft = await call("resolve_handles", handle_ids=[basic])
            name = handle(draft, r"Name \[(e[\w-]+)\]")
            email = handle(draft, r"Email \[(e[\w-]+)\]")
            date = handle(draft, r"Start date \[(e[\w-]+)\]")
            assert "leave this alone" not in draft and "Submit [j" in draft
            invalid = await call("fill_form", form_id=basic, values={email: "private-invalid"})
            assert "retained; invalid" in invalid and "private-invalid" not in invalid
            valid = await call("fill_form", form_id=basic, values={
                name: "Synthetic applicant", email: "fake@example.test", date: "2026-12-10",
            })
            assert valid.count("edited; retained") == 3, valid
            assert not any(value in valid for value in ("Synthetic applicant", "fake@example.test", "2026-12-10"))

            draft = await call("resolve_handles", handle_ids=[conditional])
            assert "Timezone" not in draft
            extra = handle(draft, r"Add details \[(e[\w-]+)\]")
            rejected = await call("fill_form", form_id=basic, values={name: "Wrong", extra: True})
            assert "batch rejected" in rejected, rejected
            assert "edited; retained" in await call("fill_form", form_id=conditional, values={extra: True})
            draft = await call("resolve_handles", handle_ids=[conditional])
            timezone = handle(draft, r"Timezone \[(e[\w-]+)\]")
            utc = handle(draft, r"UTC \[(o[\w-]+)\]")
            weekend = handle(draft, r"Weekend \[(e[\w-]+)\]")
            filled = await call("fill_form", form_id=conditional, values={timezone: utc, weekend: True})
            assert filled.count("edited; retained") == 2, filled
            # Diagnostic-only assertion on the live DOM, not the cached page view.
            checked = await call("diagnostic_source", format="html")
            assert "Fixture verified the draft and unchanged note" in checked, checked
            assert '<p id="status">Fixture verified the draft and unchanged note.</p>' in checked
            assert "<title>Application drafts</title>" in checked

    asyncio.run(run())


def test_reviewed_form_button(servers, monkeypatch):
    operator_key = "fixture-only-operator-key-123456789"
    monkeypatch.setenv("PETITE_DRAFT_REVIEW_KEY", operator_key)

    async def run():
        async with journey(servers, "/forms.html") as (opened, call):
            form = handle(opened, r"Basic application \[(f[\w-]+)\]")
            draft = await call("resolve_handles", handle_ids=[form])
            button = handle(draft, r"Next \[(j[\w-]+)\]")
            assert "Review note" not in draft and "Submit [j" in draft
            headers = {"X-Session-Id": handle(opened, r"\[session:([^\]]+)\]")}
            page = handle(opened, r"\[page:(p\d+)\]")
            path = f"/v3/pages/{page}/forms/{form}/buttons/{button}"
            async with httpx.AsyncClient(base_url=servers[0], headers=headers) as http:
                preview = (await http.get(path)).json()
                assert preview["label"] == "Next" and preview["url"].endswith("/forms.html")
                submit = handle(draft, r"Submit \[(j[\w-]+)\]")
                assert (await http.get(f"/v3/pages/{page}/forms/{form}/buttons/{submit}")).status_code == 409
                body = {"review": preview["review"]}
                approved = {"X-Petite-Review-Key": operator_key}
                assert (await http.post(path, json=body)).status_code == 403
                assert (await http.post(path, headers=approved, json={"review": "0.invalid"})).status_code == 409
                assert "Review note" not in await call("resolve_handles", handle_ids=[form])
                moved = await http.post(path, headers=approved, json=body)
                assert moved.status_code == 200, moved.text
                assert moved.headers["X-Page-Id"] != page
                assert (await http.post(path, headers=approved, json=body)).status_code == 409
                new_page = moved.headers["X-Page-Id"]
                assert f"[page:{new_page}]" in await call("get_page", page_id=new_page)
                assert "Review note" in await call("resolve_handles", handle_ids=[form])
                resolved = await http.post(f"/v3/pages/{new_page}/resolve", json={"ids": [form]})
                assert "Review note" in resolved.text and "Submit [j" in resolved.text
                source = await http.get(f"/v3/pages/{new_page}/source", params={"format": "html"})
                assert "<title>Application drafts</title>" in source.text

    asyncio.run(run())


def test_agent_owned_lookup_and_price_comparison(servers):
    async def run():
        async with journey(servers, "/tyre-lookup.html") as (opened, call):
            assert opened.startswith("Draft forms (resolve_handles):")
            form = handle(opened, r"Vehicle lookup \[(f[\w-]+)\]")
            draft = await call("resolve_handles", handle_ids=[form])
            reg = handle(draft, r"Registration \[(e[\w-]+)\]")
            postcode = handle(draft, r"Postcode \[(e[\w-]+)\]")
            button = handle(draft, r"Search \[(j[\w-]+)\]")
            filled = await call("fill_form", form_id=form, values={reg:"TEST123", postcode:"TE1 2ST"})
            assert filled.count("edited; retained") == 2, filled
            clicked = await call("browser_action", action=button)
            assert "Overlays (use overlay)" in clicked and "Tyre Size Options" in clicked
            dialog = await call("overlay")
            option = handle(dialog, r"165/60 R14 75H[^\n]+\[click:(o[\w-]+)\]")
            prices = await call("browser_action", action=option)
            found = re.findall(r"([\w ]+) — £(\d+\.\d{2})", prices)
            cheapest = sorted((float(price), name.strip()) for name, price in found)[:3]
            assert cheapest == [(52.50, "Budget Drive"), (59.99, "Economy Road"), (69.35, "Road Touring")], prices

    asyncio.run(run())


def test_debugger_button_confirmation(servers, monkeypatch):
    from playwright.async_api import async_playwright

    operator_key = "fixture-only-operator-key-123456789"
    monkeypatch.setenv("PETITE_DRAFT_REVIEW_KEY", operator_key)

    async def run():
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(servers[1] + "/debugger-test")
                await page.locator("#server").fill(servers[0])
                await page.locator("#url").fill(servers[1] + "/forms.html")
                await page.locator("#api-version").select_option("v3")
                await page.locator("#open").click()
                try:
                    await page.wait_for_function("document.querySelector('#output').textContent.includes('Basic application')", timeout=6000)
                except Exception as error:
                    raise AssertionError((errors, await page.locator("#status").text_content())) from error
                output = page.locator("#output")
                form = handle(await output.inner_text(), r"Basic application \[(f[\w-]+)\]")

                async def command(value):
                    await page.locator("#command").fill(value)
                    await page.locator("#execute").click()
                    await page.wait_for_function("document.querySelector('#status').textContent === 'Ready'")
                    return await output.inner_text()

                draft = await command(f"r {form}")
                button = handle(draft, r"Next \[(j[\w-]+)\]")
                await page.locator("#draft-help summary").click()
                await page.locator("#review-key").fill(operator_key)
                page.once("dialog", lambda dialog: dialog.dismiss())
                assert "cancelled" in await command(f"review {form} {button}")
                assert "Review note" not in await command(f"r {form}")
                await page.locator("#review-key").fill(operator_key)

                async def accept(dialog):
                    assert 'Click "Next"' in dialog.message and "/forms.html" in dialog.message
                    await dialog.accept()

                page.once("dialog", accept)
                assert "Button clicked" in await command(f"review {form} {button}")
                assert "Review note" in await command(f"r {form}")
                assert operator_key not in await page.locator("#context").input_value()
                await page.locator("#close").click()
                await page.locator("#console-card").wait_for(state="hidden")
            finally:
                await browser.close()

    asyncio.run(run())


def test_watch_follows_agent_session(servers, monkeypatch):
    from playwright.async_api import async_playwright
    watch_key = "fixture-only-watch-key-123456789abc"
    monkeypatch.setenv("PETITE_WATCH_KEY", watch_key)

    async def run():
        api, fixtures = servers
        async with httpx.AsyncClient(base_url=api) as http, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page()
            await page.goto(fixtures + "/watch")
            await page.locator("#server").fill(api)
            await page.locator("#watch-key").fill(watch_key)
            await page.locator("#watch-start").click()
            await page.wait_for_function("document.querySelector('#watch-list-status').textContent.includes('Waiting')")
            opened = await http.post("/v3/sessions", json={"url": fixtures + "/"})
            opened.raise_for_status()
            sid = opened.headers["X-Session-Id"]
            headers = {"X-Session-Id": sid}
            other = None

            async def frame(path, headers):
                for _ in range(10):
                    result = await http.get(path, headers=headers)
                    if result.status_code != 429:
                        return result
                    await asyncio.sleep(0.15)
                return result

            first = await frame("/v3/watch/frame", headers)
            assert first.status_code == 200 and first.content.startswith(b"\x89PNG")
            assert first.headers["Cache-Control"] == "no-store"
            assert (await http.get("/v3/watch/frame")).status_code == 422
            assert (await http.get("/v2/watch/frame", headers=headers)).status_code == 410
            try:
                assert (await http.get("/watch/sessions")).status_code == 403
                authorized = {"X-Petite-Watch-Key": watch_key}
                listed = await http.get("/watch/sessions", headers=authorized)
                assert sid not in listed.text and listed.headers["Cache-Control"] == "no-store"
                viewer_path = f"/watch/sessions/{listed.json()[0]['id']}/frame"
                assert (await http.get(viewer_path)).status_code == 403
                assert (await frame(viewer_path, authorized)).status_code == 200
                await page.wait_for_function("document.querySelector('#watch-frame').naturalWidth > 0")
                assert await page.locator("#watch-viewport").evaluate(
                    "el => el.scrollHeight > el.clientHeight && getComputedStyle(el).overflowY === 'auto'"
                )
                searched = await http.get(f"/v3/pages/{opened.headers['X-Page-Id']}/search",
                                          params={"query": "astronomy"}, headers=headers)
                searched.raise_for_status()
                await page.wait_for_function("document.querySelector('#watch-activity').textContent.includes('astronomy')")
                second = await http.post("/v2/sessions", json={"url": fixtures + "/overlays.html"})
                second.raise_for_status()
                other = second.headers["X-Session-Id"]
                await page.locator("#watch-list button[aria-pressed=true]").filter(has_text="Product options · V2").wait_for()
                assert await page.locator("#watch-list button").count() == 2
                await page.get_by_role("button", name="Local archive · V3").click()
                await page.wait_for_function("document.querySelector('#watch-frame').naturalWidth > 0")
                previous = await page.locator("#watch-frame").get_attribute("src")
                link = handle(opened.text, r"Observatory opening report.*?\[(l\d+)")
                moved = await http.post(f"/v3/pages/{opened.headers['X-Page-Id']}/links/{link}/follow", headers=headers)
                moved.raise_for_status()
                after = await frame("/v3/watch/frame", headers)
                assert after.status_code == 200 and after.content != first.content
                assert "Following" in after.headers["X-Petite-Activity"]
                await page.wait_for_function("document.querySelector('#watch-activity').textContent.includes('/article.html')")
                await page.wait_for_function(
                    "previous => document.querySelector('#watch-frame').src !== previous", arg=previous
                )
                await page.locator("#watch-stop").click()
                assert await page.locator("#watch-frame").get_attribute("src") is None
                assert await page.locator("#watch-status").inner_text() == "Not watching."
                await page.get_by_role("button", name="Observatory opening report · V3").click()
                await page.locator("#watch-frame").wait_for(state="visible")
                await http.delete(f"/v3/sessions/{sid}")
                await page.wait_for_function("document.querySelector('#watch-status').textContent.includes('expired')")
                assert await page.locator("#watch-frame").is_hidden()
            finally:
                await browser.close()
                await http.delete(f"/v3/sessions/{sid}")
                if other:
                    await http.delete(f"/v2/sessions/{other}")

    asyncio.run(run())
