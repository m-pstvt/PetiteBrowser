"""Playwright lifecycle management for isolated Petite Browser sessions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from .cookie_consent import ACCEPT_COOKIES_SCRIPT


@dataclass(frozen=True)
class Viewport:
    """A Playwright viewport with intentionally conservative bounds."""

    width: int = 1440
    height: int = 1800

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
        target = self.page.get_by_role("button", name=re.compile(r"^(accept( all| additional)?(?: cookies)?|allow all(?: cookies)?|agree and close)$", re.IGNORECASE)).first
        try:
            label = (await target.inner_text()).strip().casefold()
            if label in {"accept", "accept all", "accept cookies", "allow all"}:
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

    async def primary_content_text(self) -> str:
        """Return semantic main/article text with chrome and sidebars removed."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.evaluate(r"""() => {
            const visible = element => {
                const box = element.getBoundingClientRect();
                const style = getComputedStyle(element);
                return style.display !== "none" && style.visibility !== "hidden" && box.width > 0 && box.height > 0;
            };
            const candidates = [...document.querySelectorAll('main, [role="main"], article, [itemtype*="Product" i]')]
                .filter(visible);
            const roots = candidates.filter(root => !candidates.some(other => other !== root && other.contains(root)));
            const title = roots.flatMap(root => [...root.querySelectorAll("h1")]).find(visible);
            let titleRegion = title;
            while (titleRegion?.parentElement && !titleRegion.parentElement.matches('main, [role="main"], article')) {
                titleRegion = titleRegion.parentElement;
            }
            // A product/detail page commonly has auxiliary articles as siblings
            // within main. Only narrow to the h1 container when it looks like
            // a product fact region; search/category headings need the full main.
            const productLike = titleRegion && (/[$£€]\s*\d/.test(titleRegion.innerText) || titleRegion.querySelector('[itemprop="price"], [itemtype*="Product" i]'));
            const selected = productLike && titleRegion !== title ? [titleRegion] : (roots.length ? roots : [document.body]);
            return selected.map(root => {
                const clone = root.cloneNode(true);
                clone.querySelectorAll('header, nav, footer, aside, [role="banner"], [role="navigation"], [role="contentinfo"], [role="complementary"]').forEach(node => node.remove());
                return clone.innerText;
            }).join("\n").replace(/\s+\n/g, "\n").trim();
        }""")

    async def sampled_primary_blocks(self) -> list[dict[str, str]]:
        """Return visible primary-region facts from two viewports for CAI fallback."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        script = r"""() => {
            const visible = element => {
                const box = element.getBoundingClientRect();
                const style = getComputedStyle(element);
                return style.display !== "none" && style.visibility !== "hidden" && box.width > 0 && box.height > 0 && box.bottom > 0 && box.top < window.innerHeight;
            };
            const roots = [...document.querySelectorAll('main, [role="main"], article')].filter(visible);
            const title = roots.flatMap(root => [...root.querySelectorAll("h1")]).find(visible);
            let primary = title;
            while (primary?.parentElement && !primary.parentElement.matches('main, [role="main"], article')) primary = primary.parentElement;
            primary = primary && primary !== title ? primary : (roots[0] || document.body);
            return [...primary.querySelectorAll('h2, h3, h4, h5, h6, [itemprop="price"], [itemprop="ratingValue"], [itemprop="reviewCount"]')]
                .filter(visible)
                .map(element => ({text: (element.innerText || element.getAttribute('content') || '').replace(/\s+/g, ' ').trim(), tag: element.tagName.toLowerCase()}))
                .filter(item => item.text);
        }"""
        first = await self.page.evaluate(script)
        await self.page.evaluate("window.scrollBy(0, window.innerHeight)")
        await self.page.wait_for_timeout(100)
        second = await self.page.evaluate(script)
        await self.page.evaluate("window.scrollTo(0, 0)")
        blocks = {item["text"].casefold(): item for item in first}
        blocks.update({item["text"].casefold(): item for item in second})
        return list(blocks.values())

    async def visible_links(self) -> list[dict[str, str]]:
        """Return labels and targets for rendered, visible links."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.eval_on_selector_all(
            "a[href]",
            """links => links.flatMap(link => { const box = link.getBoundingClientRect(); const label = (link.innerText || link.getAttribute("aria-label") || "").replace(/\s+/g, " " ).trim(); const landmark = link.closest("footer, [role=contentinfo]") ? "footer" : (link.closest("nav, header, [role=navigation]") ? "nav" : ""); return box.width && box.height && box.bottom > 0 && box.top < window.innerHeight && box.right > 0 && box.left < window.innerWidth && label ? [{label: label, href: link.href, landmark, y: Math.round(box.top)}] : []; })""",
        )

    async def visible_accordion_controls(self) -> list[dict[str, str]]:
        """Return visible collapsed disclosure controls with stable DOM selectors."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.eval_on_selector_all(
            "button, a[href], [role=button], [aria-expanded], [aria-controls]",
            """controls => controls.flatMap((control, index) => {
                const box = control.getBoundingClientRect();
                const label = (control.innerText || control.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim();
                const expanded = control.getAttribute("aria-expanded");
                const rawHref = control.getAttribute("href") || "";
                const role = control.getAttribute("role") || "";
                const kind = expanded !== null || /\s[+＋]$/.test(label) ? "disclosure" : (role === "tab" ? "tab" : "");
                if (!kind || !label || !box.width || !box.height || box.bottom <= 0 || box.top >= window.innerHeight || box.right <= 0 || box.left >= window.innerWidth) return [];
                const key = `pb-control-${index}`;
                const landmark = control.closest("footer, [role=contentinfo]") ? "footer" : (control.closest("nav, header, [role=navigation]") ? "nav" : "");
                control.setAttribute("data-petite-browser-control", key);
                return [{label: label.replace(/\s[+＋]$/, "").trim(), selector: `[data-petite-browser-control="${key}"]`, expanded: expanded || "false", landmark, href: control.href || "", raw_href: rawHref, kind}];
            })""",
        )

    async def sampled_accordion_controls(self) -> list[dict[str, str]]:
        """Discover disclosures in the first two viewports and restore scroll."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        first = await self.visible_accordion_controls()
        await self.page.evaluate("window.scrollBy(0, window.innerHeight)")
        await self.page.wait_for_timeout(100)
        second = await self.visible_accordion_controls()
        await self.page.evaluate("window.scrollTo(0, 0)")
        controls = {control["selector"]: control for control in first}
        controls.update({control["selector"]: control for control in second})
        return list(controls.values())

    async def expand_control(self, selector: str) -> None:
        """Expand one previously discovered disclosure in the current page context."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        await self.page.locator(selector).click(timeout=5_000)
        await self.page.wait_for_timeout(250)

    async def disclosure_text(self, selector: str) -> str:
        """Read one disclosure's rendered DOM text, restoring a closed state."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        control = self.page.locator(selector)
        was_expanded = await control.get_attribute("aria-expanded") == "true"
        if not was_expanded:
            await control.click(timeout=5_000)
            await self.page.wait_for_timeout(150)
        try:
            return await control.evaluate(r"""element => {
                const contentId = element.getAttribute("aria-controls");
                const content = contentId ? document.getElementById(contentId) : null;
                const region = content || element.parentElement?.parentElement?.querySelector('[role=region]');
                if (!region) return "";
                const definitions = [...region.querySelectorAll("dt")].map(term => {
                    const value = term.parentElement?.querySelector("dd")?.innerText?.trim();
                    return value ? `**${term.innerText.trim()}:** ${value}` : "";
                }).filter(Boolean);
                if (definitions.length) return definitions.join("\n\n");
                return region.innerText.replace(/\s+\n/g, "\n").trim();
            }""")
        finally:
            if not was_expanded:
                await control.click(timeout=5_000)
                await self.page.wait_for_timeout(100)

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

    async def sampled_viewport_links(self) -> tuple[bytes, list[dict[str, str]], bytes, list[dict[str, str]]]:
        """Sample two viewports and their visible links, restoring scroll afterwards."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        first = await self.screenshot()
        first_links = await self.visible_links()
        await self.page.evaluate("window.scrollBy(0, window.innerHeight)")
        await self.page.wait_for_timeout(100)
        second = await self.screenshot()
        second_links = await self.visible_links()
        await self.page.evaluate("window.scrollTo(0, 0)")
        return first, first_links, second, second_links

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
