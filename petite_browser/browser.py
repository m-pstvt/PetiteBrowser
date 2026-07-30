"""Playwright lifecycle management for isolated Petite Browser sessions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from .cookie_consent import ACCEPT_COOKIES_SCRIPT


@dataclass(frozen=True)
class Viewport:
    """A Playwright viewport with intentionally conservative bounds."""

    width: int = 1440
    height: int = 900

    def __post_init__(self) -> None:
        if not 320 <= self.width <= 3840 or not 320 <= self.height <= 2160:
            raise ValueError("viewport dimensions must be between 320 and 3840x2160")

    def as_playwright(self) -> dict[str, int]:
        return {"width": self.width, "height": self.height}


class BrowserSession:
    """One isolated browser context and its current Playwright page."""

    def __init__(self, *, viewport: Viewport | None = None) -> None:
        self.viewport = viewport or Viewport()
        self._playwright: Any | None = None
        self._browser: Any | None = None
        self.context: Any | None = None
        self.page: Any | None = None
        self._owns_playwright = False

    async def open(self, *, playwright: Any | None = None) -> "BrowserSession":
        """Start an isolated Chromium context, or use an injected Playwright handle."""
        if self.page is not None:
            return self
        if playwright is None:
            from playwright.async_api import async_playwright

            self._playwright = await async_playwright().start()
            self._owns_playwright = True
        else:
            self._playwright = playwright
        self._browser = await self._playwright.chromium.launch(headless=True)
        self.context = await self._browser.new_context(viewport=self.viewport.as_playwright())
        self.page = await self.context.new_page()
        return self

    async def navigate(self, url: str, *, timeout_ms: int = 30_000) -> str:
        """Navigate the current page and return its final URL after initial load."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise ValueError("url must use http or https")
        await self.page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        return self.page.url


    async def dismiss_cookie_consent(self) -> bool:
        """Click a visible, explicit cookie-consent action through Playwright."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        import re
        target = self.page.get_by_role("button", name=re.compile(r"^(accept( all| additional)? cookies|accept all|allow all(?: cookies)?|agree and close)$", re.IGNORECASE)).first
        try:
            label = (await target.inner_text()).strip().casefold()
            if label in {"accept all", "allow all"}:
                is_consent_context = await target.evaluate("""element => { let node = element; for (let depth = 0; node && depth < 7; depth += 1, node = node.parentElement) { if (/cookie|consent|privacy/i.test(node.innerText || "")) return true; } return false; }""")
                if not is_consent_context:
                    return False
            await target.click(timeout=3_000)
            await self.page.wait_for_timeout(250)
            return not await target.is_visible()
        except Exception:
            return False

    async def rendered_html(self) -> str:
        """Return the current post-interaction DOM snapshot."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.content()

    async def title(self) -> str:
        """Return the current document title."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.title()

    async def visible_links(self) -> list[dict[str, str]]:
        """Return labels and targets for rendered, visible links."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.eval_on_selector_all(
            "a[href]",
            """links => links.flatMap(link => { const box = link.getBoundingClientRect(); const label = (link.innerText || link.getAttribute("aria-label") || "").replace(/\s+/g, " " ).trim(); return box.width && box.height && box.bottom > 0 && box.top < window.innerHeight && box.right > 0 && box.left < window.innerWidth && label ? [{label: label, href: link.href}] : []; })""",
        )

    async def matching_controls(self, query: str) -> list[dict[str, Any]]:
        """Inspect current interactive elements matching query."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.evaluate("""query => [...document.querySelectorAll('button, [role="button"], input[type="button"], input[type="submit"], a[href]')].map(element => { const rect = element.getBoundingClientRect(); const style = getComputedStyle(element); return {tag: element.tagName.toLowerCase(), label: (element.innerText || element.value || element.getAttribute("aria-label") || "").replace(/\s+/g, " " ).trim(), href: element.href || null, visible: style.display !== "none" && style.visibility !== "hidden" && rect.width > 0 && rect.height > 0, x: Math.round(rect.x), y: Math.round(rect.y), width: Math.round(rect.width), height: Math.round(rect.height)}; }).filter(item => item.label.toLowerCase().includes(query.toLowerCase()))""", query)

    async def screenshot(self) -> bytes:
        """Capture the current viewport, suitable for OCR processing."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.screenshot(type="png")

    async def sampled_viewport_screenshots(self) -> tuple[bytes, bytes]:
        """Capture the current viewport and one deterministic page-down sample."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        first = await self.screenshot()
        await self.page.evaluate("window.scrollBy(0, window.innerHeight)")
        second = await self.screenshot()
        await self.page.evaluate("window.scrollTo(0, 0)")
        return first, second

    async def close(self) -> None:
        """Release the context, browser, and Playwright driver in that order."""
        if self.context is not None:
            await self.context.close()
        if self._browser is not None:
            await self._browser.close()
        if self._owns_playwright and self._playwright is not None:
            await self._playwright.stop()
        self._playwright = self._browser = self.context = self.page = None
        self._owns_playwright = False

    async def __aenter__(self) -> "BrowserSession":
        return await self.open()

    async def __aexit__(self, *_: object) -> None:
        await self.close()
