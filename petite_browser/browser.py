"""Playwright lifecycle management for isolated Petite Browser sessions."""

from __future__ import annotations

from dataclasses import dataclass
import re
from time import monotonic
from typing import Any
from urllib.parse import quote, urldefrag, urlparse
from .access_block import DETECT_CLOUDFLARE
from .cookie_consent import ACCEPT_COOKIES_SCRIPT, REJECT_COOKIE_CONTROL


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
        self._challenge_response_url: str | None = None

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
        if hasattr(self.page, "on"):
            self.page.on("response", self._observe_document_response)
        return self

    def _observe_document_response(self, response) -> None:
        if not response.request.is_navigation_request():
            return
        from playwright.async_api import Error
        try:
            if self.page is not None and response.frame == self.page.main_frame:
                # Ordinary Cloudflare-proxied pages do not set this header.
                self._challenge_response_url = (
                    urldefrag(response.url).url if response.headers.get("cf-mitigated") == "challenge" else None
                )
        except Error:
            # A navigation request can outlive a detached frame.
            return

    def _challenge_header(self) -> bool:
        return self._challenge_response_url is not None and self.page is not None and (
            self._challenge_response_url == urldefrag(self.page.url).url
        )

    async def access_block(self) -> str | None:
        if self.page is None:
            return None
        if self._challenge_header():
            return "human-verification"
        from playwright.async_api import Error
        try:
            result = await self.page.evaluate(DETECT_CLOUDFLARE)
        except Error:
            return None
        return result if result in ("human-verification", "access-denied") else None

    async def navigate(self, url: str, *, timeout_ms: int = 30_000) -> str:
        """Navigate the current page and return its final URL after initial load."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise ValueError("url must use http or https")
        await self.page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        return self.page.url

    async def content_state(self) -> dict[str, Any]:
        """Return a compact readiness/signature snapshot of rendered content."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        if self._challenge_header():
            return {"supported": True, "access_block": "human-verification"}
        data = await self.page.evaluate(r"""() => {
            const accessBlock = (""" + DETECT_CLOUDFLARE + r""")();
            if (accessBlock) return {supported:true, access_block:accessBlock};
            const clean = value => (value || '').replace(/\s+/g, ' ').trim();
            const primary = document.querySelector('main, [role="main"], article');
            const root = primary || document.body;
            const text = clean(root?.innerText || '');
            const bodyText = clean(document.body?.innerText || '');
            const visible = element => {
                const box = element.getBoundingClientRect();
                const style = getComputedStyle(element);
                return style.display !== 'none' && style.visibility !== 'hidden'
                    && style.opacity !== '0' && box.width > 0 && box.height > 0;
            };
            const activeLoading = [...document.querySelectorAll('[aria-busy="true"], [role="progressbar"], [class*="loading" i], [class*="spinner" i], [class*="skeleton" i], [class*="preloader" i]')].some(element => {
                if (!visible(element)) return false;
                const box = element.getBoundingClientRect();
                const style = getComputedStyle(element);
                const classes = `${element.className || ''}`;
                if (element.getAttribute('aria-busy') === 'true' || element.getAttribute('role') === 'progressbar') return true;
                if (/spinner|skeleton|preloader/i.test(classes)) return true;
                // Persistent list shells such as Ace's `.scrollable-section.is-loading`
                // are not blocking unless they are a large empty overlay.
                return /loading/i.test(classes) && !clean(element.innerText)
                    && (style.position === 'fixed' || (box.width >= innerWidth * .6 && box.height >= innerHeight * .6));
            });
            let hash = 2166136261;
            for (const character of `${text.slice(0, 12000)}|${location.href}|${root?.querySelectorAll('h1,h2,h3,h4,h5,h6,article,p,li,a[href]').length || 0}`) {
                hash ^= character.charCodeAt(0);
                hash = Math.imul(hash, 16777619);
            }
            return {
                supported: true,
                signature: `${(hash >>> 0).toString(16)}:${text.length}:${root?.querySelectorAll('article,h1,h2,h3,h4,h5,h6,a[href]').length || 0}`,
                ready: Boolean((primary && text.length > 20) || (!primary && bodyText.length > 120)),
                loading: activeLoading,
                text_length: text.length,
            };
        }""")
        if not isinstance(data, dict):
            return {"supported": False, "signature": "", "ready": True, "loading": False}
        return data

    async def accessibility_tree(
        self, *, max_nodes: int = 2000, include_ignored: bool = False
    ) -> dict[str, Any]:
        """Return Chromium's accessibility tree for the current page.

        AXTree is deliberately exposed as an enrichment/diagnostic signal. It
        describes what Chromium exposes to assistive technology (roles, names,
        states and DOM node IDs); it is not a pixel-visibility map. The DOM
        geometry collector remains the source of truth for viewport position.
        """
        if self.page is None or self.context is None:
            raise RuntimeError("browser session is not open")
        max_nodes = max(100, min(int(max_nodes), 10_000))
        client = await self.context.new_cdp_session(self.page)
        try:
            payload = await client.send(
                "Accessibility.getFullAXTree", {"depth": -1}
            )
        finally:
            try:
                await client.detach()
            except Exception:
                pass

        raw_nodes = (payload or {}).get("nodes", []) if isinstance(payload, dict) else []
        raw_nodes = raw_nodes[:max_nodes]
        node_ids = {str(node.get("nodeId")) for node in raw_nodes if node.get("nodeId") is not None}

        def field_value(value: Any) -> Any:
            return value.get("value") if isinstance(value, dict) else value

        normalized: dict[str, dict[str, Any]] = {}
        for raw in raw_nodes:
            node_id = str(raw.get("nodeId", ""))
            if not node_id:
                continue
            properties: dict[str, Any] = {}
            for prop in raw.get("properties") or []:
                if isinstance(prop, dict) and prop.get("name"):
                    properties[str(prop["name"])] = field_value(prop.get("value"))
            normalized[node_id] = {
                "id": node_id,
                "parent_id": str(raw["parentId"]) if raw.get("parentId") is not None else "",
                "role": str(field_value(raw.get("role")) or ""),
                "name": str(field_value(raw.get("name")) or ""),
                "value": str(field_value(raw.get("value")) or ""),
                "description": str(field_value(raw.get("description")) or ""),
                "ignored": bool(raw.get("ignored", False)),
                "backend_dom_node_id": raw.get("backendDOMNodeId"),
                "properties": properties,
                "children": [str(child) for child in raw.get("childIds") or [] if str(child) in node_ids],
            }

        roots = [node_id for node_id, node in normalized.items() if not node["parent_id"] or node["parent_id"] not in normalized]
        if not roots and normalized:
            roots = [next(iter(normalized))]
        return {
            "supported": True,
            "nodes": list(normalized.values()),
            "roots": roots,
            "ignored_count": sum(1 for node in normalized.values() if node["ignored"]),
            "count": len(normalized),
            "include_ignored": bool(include_ignored),
        }

    async def wait_for_content_settle(
        self,
        *,
        previous_signature: str | None = None,
        timeout_ms: int = 60_000,
        poll_ms: int = 250,
        stable_polls: int = 3,
    ) -> dict[str, Any]:
        """Wait until semantic content is ready and stable.

        A fixed delay is too early for slow React/SPA pages and too late for
        fast pages. Poll the meaningful content signature instead, requiring
        several unchanged samples. The timeout is only a safety ceiling.
        """
        timeout_ms = max(1_000, min(int(timeout_ms), 60_000))
        poll_ms = max(100, min(int(poll_ms), 1_000))
        stable_polls = max(2, min(int(stable_polls), 6))
        started = monotonic()
        state = await self.content_state()
        if not state.get("supported"):
            return {**state, "settled": True, "timed_out": False, "elapsed_ms": 0}
        baseline = previous_signature
        last_signature = None
        stable = 0
        changed = baseline is None
        while True:
            if state.get("access_block"):
                return {**state, "settled": False, "timed_out": False,
                        "elapsed_ms": round((monotonic() - started) * 1000)}
            signature = state.get("signature") or ""
            if baseline is not None and signature != baseline:
                changed = True
            if state.get("loading"):
                last_signature = signature
                stable = 0
            elif signature == last_signature:
                stable += 1
            else:
                last_signature = signature
                stable = 1
            if changed and state.get("ready") and not state.get("loading") and stable >= stable_polls:
                return {**state, "settled": True, "timed_out": False,
                        "elapsed_ms": round((monotonic() - started) * 1000)}
            elapsed = (monotonic() - started) * 1000
            if elapsed >= timeout_ms:
                return {**state, "settled": False, "timed_out": True,
                        "elapsed_ms": round(elapsed)}
            await self.page.wait_for_timeout(poll_ms)
            state = await self.content_state()


    async def force_same_tab(self) -> int:
        """Make ordinary page navigation stay in this session's tab.

        Many search providers mark every result with ``target=_blank``. That
        is useful for human browsing but creates an untracked Playwright page
        for an agent. Normalize links/forms after each rendered page settles;
        API follow() already uses the current page directly, while interactive
        clicks now have the same single-tab behavior.
        """
        if self.page is None:
            raise RuntimeError("browser session is not open")
        result = await self.page.evaluate(r"""() => {
            let changed = 0;
            const normalize = root => {
                const elements = [];
                if (root?.matches?.('a[target], area[target], form[target]')) elements.push(root);
                elements.push(...(root?.querySelectorAll?.('a[target], area[target], form[target]') || []));
                for (const element of elements) {
                    const target = (element.getAttribute('target') || '').trim().toLowerCase();
                    if (target && target !== '_self') {
                        element.setAttribute('target', '_self');
                        changed += 1;
                    }
                }
            };
            normalize(document);
            if (!window.__petiteSameTab) {
                window.__petiteSameTab = true;
                // EPA and similar SPAs can reinsert result anchors after the
                // page has been rendered. Keep newly mounted links same-tab.
                window.__petiteSameTabObserver = new MutationObserver(records => {
                    for (const record of records) {
                        for (const node of record.addedNodes) if (node.nodeType === Node.ELEMENT_NODE) normalize(node);
                        if (record.type === 'attributes') normalize(record.target);
                    }
                });
                window.__petiteSameTabObserver.observe(document.documentElement, {
                    subtree: true, childList: true, attributes: true, attributeFilter: ['target']
                });
                // A capture listener runs before the browser's default link
                // action, covering a target that was just set by page JS.
                document.addEventListener('click', event => {
                    const link = event.target?.closest?.('a[target], area[target]');
                    if (link && (link.target || '').toLowerCase() !== '_self') link.target = '_self';
                }, true);
                // Treat script-driven popup navigation as ordinary page
                // navigation. Return the current window for compatibility.
                if (!window.__petiteOriginalOpen) {
                    window.__petiteOriginalOpen = window.open;
                    window.open = (url, ...args) => {
                        if (url && url !== 'about:blank') window.location.assign(url);
                        return window;
                    };
                }
            }
            return changed;
        }""")
        return int(result or 0)

    async def dismiss_cookie_consent(self) -> bool:
        """Click a visible, explicit cookie-consent action through Playwright."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        import re
        target = self.page.get_by_role("button", name=re.compile(r"^(accept( all| additional)?(?: cookies)?|allow all(?: cookies)?|agree and close)$", re.IGNORECASE)).first
        try:
            # Locator.inner_text() waits up to Playwright's 30-second default
            # when no consent banner exists. Probe presence/visibility first.
            if await target.count() == 0 or not await target.is_visible():
                return False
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

    async def dismiss_transient_overlays(self) -> dict[str, bool]:
        """Dismiss unambiguous cookie or newsletter close controls for v2."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        dismissed = {"cookie": await self.dismiss_cookie_consent(), "newsletter": False}
        try:
            dialogs = self.page.locator('[role="dialog"], [aria-modal="true"], .modal.in, .modal.show')
            for index in range(await dialogs.count()):
                dialog = dialogs.nth(index)
                if not await dialog.is_visible():
                    continue
                context = (await dialog.inner_text()).casefold()
                if not re.search(r"newsletter|subscribe|sign up|email updates|join our list|select your local|find stores|zip code|choose (?:your )?(?:local )?store", context):
                    continue
                close = dialog.get_by_role("button", name=re.compile(r"^(close|no thanks|not now|dismiss|×|x)$", re.IGNORECASE)).first
                if not await close.is_visible():
                    close = dialog.locator('[aria-label="Close" i], [data-dismiss="modal"], .close, button[title="Close" i], [class*="close" i]').first
                if not await close.is_visible():
                    continue
                await close.click(timeout=3_000)
                await self.page.wait_for_timeout(150)
                if not await dialog.is_visible():
                    dismissed["newsletter"] = True
        except Exception:
            return dismissed
        return dismissed

    async def reject_optional_cookies(self) -> bool:
        """Use explicit consent controls; never accept optional cookies."""
        if self.page is None:
            return False
        from playwright.async_api import Error

        async def click(step: str) -> bool:
            handle = await self.page.evaluate_handle(REJECT_COOKIE_CONTROL, step)
            try:
                target = handle.as_element()
                if target is None:
                    return False
                await target.click(timeout=1000)
                return True
            finally:
                await handle.dispose()

        try:
            if not await self.page.evaluate(REJECT_COOKIE_CONTROL, "present"):
                return False
            if await click("reject"):
                await self.page.wait_for_timeout(150)
            else:
                if await click("manage"):
                    # Allow the preference panel to expand before reading switches.
                    await self.page.wait_for_timeout(300)
                for _ in range(8):
                    if not await click("toggle"):
                        break
                if not await click("save"):
                    return False
                await self.page.wait_for_timeout(150)
            return not await self.page.evaluate(REJECT_COOKIE_CONTROL, "present")
        except Error:
            return False

    async def hydrate_lazy_content(self, *, max_steps: int = 12, wait_ms: int = 120) -> dict[str, int | bool]:
        """Briefly stabilize dynamic collections and scroll explicit loaders.

        Product grids often render all card containers immediately but defer
        their images and text until they approach the viewport. Hydration is
        conditional and bounded so normal articles do not pay for a full-page
        scroll. The user's original scroll position is always restored.
        """
        if self.page is None:
            raise RuntimeError("browser session is not open")
        max_steps = max(1, min(max_steps, 20))
        wait_ms = max(25, min(wait_ms, 500))
        state_script = r"""() => {
            const largest = elements => [...elements]
                .filter(element => {
                    const box = element.getBoundingClientRect();
                    return box.width > 0 && box.height > 0;
                })
                .sort((left, right) => {
                    const a = left.getBoundingClientRect(), b = right.getBoundingClientRect();
                    return (b.width * b.height) - (a.width * a.height);
                })[0] || null;
            const primary = largest(document.querySelectorAll('[role="main"]'))
                || largest(document.querySelectorAll('main'));
            const articles = document.querySelectorAll('article');
            const root = primary || (articles.length === 1 ? articles[0] : document.body);
            const clean = value => (value || '').replace(/\s+/g, ' ').trim();
            const marker = element => {
                const named = clean(element.getAttribute?.('alt') || element.getAttribute?.('aria-label') || '');
                const text = element.children.length ? '' : clean(element.textContent);
                return element.getAttribute?.('aria-busy') === 'true'
                    || /^(?:loading|loading[.…]+|please wait)$/i.test(named)
                    || /^(?:loading|loading[.…]+|please wait)$/i.test(text);
            };
            const markers = [...root.querySelectorAll('[aria-busy="true"], [alt], [aria-label], span, div, p')]
                .filter(marker).length;
            const dynamicShells = root.querySelectorAll(
                '[aria-roledescription="carousel"], [class*="carousel" i], [class*="swiper" i], [class*="slick-" i], [data-testid*="carousel" i], [class*="loading" i], [class*="locationlist" i]:not(:empty)'
            ).length;
            const dynamicLoading = [...root.querySelectorAll('[aria-busy="true"], [class*="loading" i]')].some(element => {
                const box = element.getBoundingClientRect();
                const style = getComputedStyle(element);
                return style.display !== 'none' && style.visibility !== 'hidden' && (box.width || box.height);
            });
            const contentReady = Boolean(root && clean(root.innerText).length > 20);
            const signature = [clean(root.innerText).length, root.querySelectorAll('a[href]').length,
                root.querySelectorAll('img[src], img[srcset]').length].join(':');
            return {
                markers,
                dynamic_shells: dynamicShells,
                dynamic_loading: dynamicLoading,
                content_ready: contentReady,
                signature,
                y: window.scrollY,
                height: Math.max(document.body.scrollHeight, document.documentElement.scrollHeight),
                viewport: window.innerHeight,
            };
        }"""
        initial = await self.page.evaluate(state_script)
        markers_before = initial["markers"]
        stabilization_steps = 0
        if initial.get("dynamic_shells", 0):
            previous_signature = initial.get("signature", "")
            stable_samples = 0
            minimum_observation = min(10, max_steps)
            # A carousel shell frequently renders before its fetched cards.
            # Require a small minimum observation window, then stop as soon as
            # its text/link/image signature is stable twice in succession.
            for _ in range(min(max_steps, 12)):
                await self.page.wait_for_timeout(max(200, wait_ms))
                stabilization_steps += 1
                current = await self.page.evaluate(state_script)
                signature = current.get("signature", "")
                stable_samples = stable_samples + 1 if signature == previous_signature else 0
                previous_signature = signature
                initial = current
                if stabilization_steps >= minimum_observation and stable_samples >= 2 and not current.get("dynamic_loading") and current.get("content_ready", True):
                    break
        if initial["markers"] < 3:
            return {"attempted": bool(stabilization_steps), "steps": stabilization_steps,
                    "markers_before": markers_before, "markers_after": initial["markers"]}

        original_y = initial["y"]
        steps = stabilization_steps
        current = initial
        try:
            for step in range(1, max_steps + 1):
                bottom = max(0, current["height"] - current["viewport"])
                target = min(bottom, step * current["viewport"])
                if step > 1 and target <= current["y"]:
                    break
                await self.page.evaluate("y => window.scrollTo(0, y)", target)
                await self.page.wait_for_timeout(wait_ms)
                steps += 1
                current = await self.page.evaluate(state_script)
                if target >= bottom:
                    break
        finally:
            await self.page.evaluate("y => window.scrollTo(0, y)", original_y)
            await self.page.wait_for_timeout(min(wait_ms, 100))
        final = await self.page.evaluate(state_script)
        return {
            "attempted": True,
            "steps": steps,
            "markers_before": markers_before,
            "markers_after": final["markers"],
        }

    async def visible_repeating_blocks(self) -> list[dict[str, Any]]:
        """Detect repeated visible card/grid/row siblings in the DOM."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.evaluate(r"""() => {
            const visible = element => {
                const box = element.getBoundingClientRect();
                const style = getComputedStyle(element);
                if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0' || !box.width || !box.height || box.bottom <= 0 || box.top >= innerHeight || box.right <= 0 || box.left >= innerWidth) return false;
                if (element.checkVisibility) { try { if (!element.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false; } catch (_) {} }
                return true;
            };
            const text = element => (element.innerText || '').replace(/\s+/g, ' ').trim();
            const signature = element => {
                const classes = [...element.classList].filter(name => !/active|selected|hover|focus/i.test(name)).sort().slice(0, 5);
                return `${element.tagName}:${classes.join('.')}:${element.children.length}`;
            };
            const fieldNames = element => {
                const fields = new Set();
                if (element.querySelector('[itemprop=name], h1, h2, h3, h4, h5, h6, [aria-label]')) fields.add('title');
                if (/[$£€]\s?\d|\d[.,]\d{2}\s?(?:USD|GBP|EUR)?/i.test(text(element))) fields.add('price');
                if (/\b(?:availability|in stock|out of stock)\b/i.test(text(element))) fields.add('availability');
                if (/\b(?:reviews?|ratings?)\b|★|☆/.test(text(element))) fields.add('rating');
                if (element.querySelector('a[href], button, [role=button]')) fields.add('actions');
                return [...fields];
            };
            const groups = new Map();
            for (const parent of document.querySelectorAll('body *')) {
                const children = [...parent.children].filter(child => visible(child) && text(child));
                if (children.length < 2 || children.length > 100) continue;
                const bySignature = new Map();
                for (const child of children) { const key = signature(child); if (!bySignature.has(key)) bySignature.set(key, []); bySignature.get(key).push(child); }
                for (const [key, items] of bySignature) {
                    if (items.length < 2) continue;
                    const sample = items[0];
                    const all = [...parent.children].filter(child => signature(child) === key && text(child));
                    const label = parent.getAttribute('aria-label') || parent.querySelector(':scope > h1, :scope > h2, :scope > h3')?.innerText || (parent.previousElementSibling?.innerText || '').split('\n')[0] || 'Repeated items';
                    const isControlGroup = items.every(item => item.matches('button, [role=button], label, [role=checkbox], [role=menuitem]') || item.querySelector('input[type=checkbox], input[type=radio], button, [role=checkbox], [role=menuitem]'));
                    const groupKind = parent.closest('nav, [role=navigation], [role=menu], [role=listbox]') ? 'menu' : (isControlGroup ? 'options' : 'repeating_block');
                    const itemData = items.map((item, index) => ({
                        id: `item-${index + 1}`,
                        label: ((item.querySelector('label, [itemprop=name], h1, h2, h3, h4, h5, h6, a[href]')?.innerText || text(item)).replace(/\s+/g, ' ').trim().replace(/^(?:checkbox|radio)\s+button\s+\S+\s+-\s+(?:not checked|checked)\s+/i, '').slice(0, 160)),
                        text: text(item).slice(0, 300), fields: fieldNames(item),
                        actions: [...item.querySelectorAll('a[href], button, [role=button]')].filter(visible).slice(0, 4).map((action, actionIndex) => ({id: `action-${index + 1}-${actionIndex + 1}`, label: (action.innerText || action.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().slice(0, 80)})).filter(action => action.label)
                    }));
                    const fields = [...new Set(itemData.flatMap(item => item.fields))];
                    const box = sample.getBoundingClientRect();
                    const candidate = {kind: groupKind, label: String(label).replace(/\s+/g, ' ').trim().slice(0, 120), count: all.length, fields, items: itemData, x: Math.round(box.x), y: Math.round(box.y)};
                    const groupKey = `${Math.round(box.x / 8)}:${Math.round(box.y / 8)}:${key}`;
                    if (!groups.has(groupKey) || groups.get(groupKey).count < candidate.count) groups.set(groupKey, candidate);
                }
            }
            return [...groups.values()].filter(block => block.fields.length || block.items.length >= 2).slice(0, 20);
        }""")

    async def page_map_blocks(self, *, max_items: int = 100) -> list[dict[str, Any]]:
        """Discover repeated blocks across the full DOM and mark viewport state."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.evaluate(r"""maxItems => {
            const text = element => (element.innerText || '').replace(/\s+/g, ' ').trim();
            const stateOf = element => {
                const box = element.getBoundingClientRect(); const style = getComputedStyle(element);
                if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0' || !box.width || !box.height || element.hasAttribute('inert') || element.closest('[aria-hidden="true"]')) return 'hidden';
                if (element.getAttribute('aria-expanded') === 'false') return 'collapsed';
                if (box.bottom <= 0 || box.top >= innerHeight || box.right <= 0 || box.left >= innerWidth) return 'offscreen';
                if (element.checkVisibility) { try { if (!element.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return 'hidden'; } catch (_) {} }
                return 'visible';
            };
            const signature = element => `${element.tagName}:${[...element.classList].filter(name => !/active|selected|hover|focus/i.test(name)).sort().slice(0, 5).join('.')}:${element.children.length}`;
            const fieldsFor = element => {
                const fields = new Set(); const value = text(element);
                if (element.querySelector('[itemprop=name], h1, h2, h3, h4, h5, h6, [aria-label]')) fields.add('title');
                if (/[$£€]\s?\d|\d[.,]\d{2}\s?(?:USD|GBP|EUR)?/i.test(value)) fields.add('price');
                if (/\b(?:availability|in stock|out of stock)\b/i.test(value)) fields.add('availability');
                if (/\b(?:reviews?|ratings?)\b|★|☆/.test(value)) fields.add('rating');
                if (element.querySelector('a[href], button, [role=button]')) fields.add('actions');
                return [...fields];
            };
            const productFacts = element => {
                const value = text(element);
                const prices = [...value.matchAll(/[$£€]\s?\d[\d,]*(?:\.\d{2})?(?:\s*(?:-|to)\s*[$£€]?\s?\d[\d,]*(?:\.\d{2})?)?/g)];
                const previousMatch = value.match(/\bwas\s+([$£€]\s?\d[\d,]*(?:\.\d{2})?)/i);
                const current = prices.find(match => !/was\s*$/i.test(value.slice(Math.max(0, match.index - 8), match.index)));
                const named = [...element.querySelectorAll('[itemprop="name"], [data-testid*="title" i], [data-test*="title" i], [class*="title" i], h1, h2, h3, h4, h5, h6')]
                    .map(text).find(candidate => candidate && candidate.length < 180 && !/[$£€]\s?\d/.test(candidate));
                let title = named || (current ? value.slice(0, current.index) : value);
                title = title.replace(/\s+/g, ' ').trim();
                const offerMatch = title.match(/^(?:(?:up\s+to\s+)?\d{1,3}%\s*off(?:\s*-\s*clearance)?|clearance|price drop|new|special buy|offer)\b(?:\s*-\s*)?/i);
                const offer = offerMatch ? offerMatch[0].replace(/\s*-\s*$/, '').trim() : '';
                if (offer) title = title.slice(offerMatch[0].length).trim();
                title = title.replace(/^(?:checkbox|radio)\s+button\s+\S+\s+-\s+(?:not checked|checked)\s+/i, '').trim();
                const variants = value.match(/\b(\d+\s+colou?rs?)\b/i)?.[1] || '';
                return {title: title.slice(0, 160), offer, price: current?.[0] || '', was: previousMatch?.[1] || '', variants};
            };
            const candidates = [];
            for (const parent of document.querySelectorAll('body *')) {
                const children = [...parent.children].filter(child => stateOf(child) !== 'hidden' && text(child));
                if (children.length < 2 || children.length > maxItems) continue;
                const bySignature = new Map();
                for (const child of children) { const key = signature(child); if (!bySignature.has(key)) bySignature.set(key, []); bySignature.get(key).push(child); }
                for (const [key, items] of bySignature) {
                    if (items.length < 2) continue;
                    const isControlGroup = items.every(item => item.matches('button, [role=button], label, [role=checkbox], [role=menuitem]') || item.querySelector('input[type=checkbox], input[type=radio], button, [role=checkbox], [role=menuitem]'));
                    const region = parent.closest('footer, [role=contentinfo]') ? 'footer' : (parent.closest('nav, [role=navigation], [role=menu], header, [role=banner]') ? 'navigation' : (parent.closest('aside, [role=complementary]') ? 'sidebar' : (parent.closest('form, fieldset') ? 'form' : (parent.closest('main, [role=main], article') ? 'main' : 'other'))));
                    const kind = region === 'navigation' ? 'menu' : (isControlGroup ? 'options' : 'repeating_block');
                    const label = parent.getAttribute('aria-label') || parent.querySelector(':scope > h1, :scope > h2, :scope > h3')?.innerText || (parent.previousElementSibling?.innerText || '').split('\n')[0] || (kind === 'options' ? 'Filters' : 'Repeated items');
                    const itemData = items.map(item => {
                        const box = item.getBoundingClientRect();
                        const facts = productFacts(item);
                        return {label: facts.title || text(item).slice(0, 160), text: text(item).slice(0, 500), metadata: {offer: facts.offer, price: facts.price, was: facts.was, variants: facts.variants}, state: stateOf(item), fields: fieldsFor(item), rect: [Math.round(box.x), Math.round(box.y), Math.round(box.width), Math.round(box.height)], actions: [...item.querySelectorAll('a[href], button, [role=button]')].slice(0, 4).map(action => ({label: (action.innerText || action.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().slice(0, 80), href: action.href || ''})).filter(action => action.label)};
                    });
                    const fields = [...new Set(itemData.flatMap(item => item.fields))];
                    const box = parent.getBoundingClientRect();
                    candidates.push({kind, region, label: String(label).replace(/\s+/g, ' ').trim().slice(0, 120), fields, items: itemData, rect: [Math.round(box.x), Math.round(box.y), Math.round(box.width), Math.round(box.height)]});
                }
            }
            candidates.sort((a, b) => b.items.length - a.items.length);
            const accepted = [];
            for (const candidate of candidates) {
                if (accepted.some(other => other.kind === candidate.kind && other.region === candidate.region && other.label === candidate.label && other.items.length >= candidate.items.length)) continue;
                accepted.push(candidate);
                if (accepted.length >= 30) break;
            }
            return accepted;
        }""", max(2, min(max_items, 100)))

    async def visible_media(self) -> list[dict[str, Any]]:
        """Return compact metadata for media visible in the initial viewport."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.evaluate(r"""() => [...document.querySelectorAll('img, video, audio, picture, iframe')].flatMap((element, index) => {
            const box = element.getBoundingClientRect();
            const style = getComputedStyle(element);
            if (style.display === 'none' || style.visibility === 'hidden' || !box.width || !box.height || box.bottom <= 0 || box.top >= innerHeight || box.right <= 0 || box.left >= innerWidth) return [];
            const source = element.currentSrc || element.src || element.querySelector('source')?.src || '';
            return [{id: `media-${index + 1}`, type: element.tagName.toLowerCase(), alt: (element.alt || element.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().slice(0, 200), source, width: Math.round(box.width), height: Math.round(box.height)}];
        }).slice(0, 30)""")

    async def visible_forms(self) -> list[dict[str, Any]]:
        """Describe visible form fields without exposing their values."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.evaluate(r"""() => {
            const visible = element => { const box = element.getBoundingClientRect(); const style = getComputedStyle(element); return style.display !== 'none' && style.visibility !== 'hidden' && box.width > 0 && box.height > 0 && box.bottom > 0 && box.top < innerHeight; };
            return [...document.querySelectorAll('form')].filter(visible).slice(0, 20).map((form, formIndex) => {
                const formKey = `pb-form-${formIndex}`; form.setAttribute('data-petite-browser-form', formKey);
                const fields = [...form.querySelectorAll('input, select, textarea')].filter(element => visible(element) && element.type !== 'hidden').map((element, fieldIndex) => {
                    const key = `${formKey}-field-${fieldIndex}`; element.setAttribute('data-petite-browser-field', key);
                    const options = element.tagName.toLowerCase() === 'select' ? [...element.options].map((option, index) => ({id: `${key}-option-${index}`, label: option.textContent.trim(), value: option.value})) : [];
                    return {id: `i${fieldIndex + 1}`, selector: `[data-petite-browser-field="${key}"]`, label: element.getAttribute('aria-label') || element.labels?.[0]?.innerText?.trim() || element.name || element.placeholder || `Field ${fieldIndex + 1}`, type: element.type || element.tagName.toLowerCase(), required: !!element.required, options};
                });
                const actions = [...form.querySelectorAll('button, input[type=submit], input[type=button]')].filter(visible).map((element, actionIndex) => { const key = `${formKey}-action-${actionIndex}`; element.setAttribute('data-petite-browser-action', key); return {id: `b${actionIndex + 1}`, selector: `[data-petite-browser-action="${key}"]`, label: (element.innerText || element.value || element.getAttribute('aria-label') || 'Submit').replace(/\s+/g, ' ').trim(), method: (form.method || 'get').toUpperCase()}; });
                return {id: `form-${formIndex + 1}`, selector: `[data-petite-browser-form="${formKey}"]`, label: form.getAttribute('aria-label') || form.querySelector('legend')?.innerText?.trim() || 'Form', method: (form.method || 'get').toUpperCase(), fields, actions};
            });
        }""")

    async def search_controls(self) -> list[dict[str, Any]]:
        """Find high-confidence rendered site-search inputs.

        This deliberately returns private selectors for the session service;
        they are never serialized into the LLM response.
        """
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.evaluate(r"""() => {
            const clean = value => (value || '').replace(/\s+/g, ' ').trim();
            const visible = element => {
                const box = element.getBoundingClientRect();
                const style = getComputedStyle(element);
                return style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0'
                    && box.width > 0 && box.height > 0 && box.bottom > 0 && box.top < innerHeight
                    && box.right > 0 && box.left < innerWidth;
            };
            // Search fields may be mounted above/below the current viewport
            // after SPA hydration restores scroll. They remain valid controls;
            // execute_search() scrolls them into view before filling.
            const rendered = element => {
                const box = element.getBoundingClientRect();
                const style = getComputedStyle(element);
                return style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0'
                    && box.width > 0 && box.height > 0;
            };
            const hidden = element => {
                const style = getComputedStyle(element);
                const box = element.getBoundingClientRect();
                return style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0'
                    || !box.width || !box.height || element.closest('[aria-hidden="true"]');
            };
            const excluded = element => {
                const context = [element, element.form, element.closest('[role], [class], [id], fieldset')]
                    .filter(Boolean).map(node => `${node.getAttribute?.('role') || ''} ${node.getAttribute?.('class') || ''} ${node.getAttribute?.('id') || ''} ${node.getAttribute?.('aria-label') || ''}`).join(' ');
                return /newsletter|subscribe|login|register|account|checkout|payment|comment|filter|facet|sort/i.test(context);
            };
            const candidates = [];
            const fields = [...document.querySelectorAll('input:not([type="hidden"]):not([disabled]), textarea:not([disabled])')];
            fields.forEach((field, index) => {
                const type = (field.getAttribute('type') || field.tagName.toLowerCase()).toLowerCase();
                if (!['search', 'text', 'textarea'].includes(type) || excluded(field)) return;
                const form = field.closest('form');
                const label = clean(field.getAttribute('aria-label') || field.labels?.[0]?.innerText || '');
                const placeholder = clean(field.getAttribute('placeholder') || '');
                const name = clean(field.getAttribute('name') || '').toLowerCase();
                const role = clean(field.getAttribute('role') || '').toLowerCase();
                const formText = clean(form?.getAttribute('aria-label') || form?.querySelector('legend')?.innerText || '');
                const action = form?.getAttribute('action') || '';
                let score = 0;
                if (type === 'search') score += .45;
                if (role === 'searchbox') score += .45;
                if (form?.getAttribute('role') === 'search' || field.closest('[role="search"]')) score += .35;
                if (/search|find|query/i.test(action)) score += .25;
                if (/search|find/i.test(`${label} ${placeholder} ${formText}`)) score += .25;
                // Search result pages often use a nameless text input and a
                // nested icon link as the submit control (Forbes). The route
                // and field label together are strong evidence of a real
                // editable search form.
                if (/search|results?|find/i.test(action)
                    && /search|find/i.test(`${label} ${placeholder} ${formText}`)) score += .20;
                if (/^(q|query|search|term|keyword)$/i.test(name)) score += .20;
                if (/(?:[/]search|[/]results?|[/]find)(?:[/]|$)/i.test(location.pathname)
                    && (/^(q|query|search|term|keyword)$/i.test(name) || /search|find/i.test(`${label} ${placeholder}`))) score += .50;
                if (/email|tel|phone|date|number|password/i.test(type)) return;
                const buttons = form ? [...form.querySelectorAll('button, input[type="submit"], input[type="button"]')] : [];
                const buttonLabel = button => clean(button.innerText || button.value || button.getAttribute('aria-label') || button.getAttribute('title') || '');
                const submit = buttons.find(button => /search|find|go|submit/i.test(buttonLabel(button)));
                if (submit) score += .20;
                if (/search|results?|find/i.test(action) && (submit || /^(q|query|search|term|keyword)$/i.test(name))) score += .25;
                const formAction = form ? (form.getAttribute('action') || '') : '';
                const formMethod = (form?.getAttribute('method') || 'get').toUpperCase();
                // SPA search dialogs often leave the form action empty. Use
                // schema.org SearchAction metadata first; Food52, for
                // example, advertises /search?query={q} even though its
                // visible form has no action attribute.
                let searchAction = '';
                let searchParam = '';
                const searchTarget = value => {
                    if (typeof value !== 'string' || !value.includes('{')) return;
                    try {
                        const target = new URL(value, location.href);
                        for (const [key, val] of target.searchParams.entries()) {
                            const match = val.match(/^\{([^}]+)\}$/);
                            if (match) {
                                searchAction = `${target.origin}${target.pathname}`;
                                // The URL key is the request parameter
                                // (Food52 uses `query`); the placeholder name
                                // (`q`) is only the schema input variable.
                                searchParam = key;
                                return;
                            }
                        }
                    } catch (_) {}
                };
                for (const script of [...document.querySelectorAll('script[type="application/ld+json"]')]) {
                    try {
                        const data = JSON.parse(script.textContent || '');
                        const values = Array.isArray(data) ? data : [data];
                        const visit = value => {
                            if (!value || typeof value !== 'object') return;
                            if (value.potentialAction) {
                                const actions = Array.isArray(value.potentialAction) ? value.potentialAction : [value.potentialAction];
                                for (const action of actions) searchTarget(action?.target);
                            }
                            for (const child of Object.values(value)) {
                                if (child && typeof child === 'object') visit(child);
                            }
                        };
                        for (const value of values) visit(value);
                    } catch (_) {}
                    if (searchAction) break;
                }
                for (const anchor of [...document.querySelectorAll('a[href]')]) {
                    try {
                        const target = new URL(anchor.href, location.href);
                        const looksLikeSearchPath = /(?:[/]search|[/]results?|[/]find)(?:[/]|$)/i.test(target.pathname);
                        const key = [...target.searchParams.keys()].find(value => /^(?:q|query|search|term|keyword)$/i.test(value));
                        if ((looksLikeSearchPath || key) && !searchAction) {
                            searchAction = `${target.origin}${target.pathname}`;
                            searchParam = key || '';
                            break;
                        }
                    } catch (_) {}
                }
                const queryParam = searchParam || name || 'q';
                const isVisible = visible(field);
                let opener = null;
                if (!rendered(field)) {
                    // A genuinely hidden dialog field still needs a visible
                    // opener. Offscreen-but-rendered forms remain valid qN
                    // controls and can be restored by execute_search().
                    const id = field.id;
                    if (id) opener = document.querySelector(`[aria-controls="${CSS.escape(id)}"]`);
                    if (!opener) opener = field.closest('details')?.querySelector('summary');
                    if (!opener || !visible(opener)) return;
                }
                const searchForm = Boolean(form && /(?:[/]search|[/]results?|[/]find)(?:[/]|$)/i.test(action));
                if (score < .65 && !searchForm) return;
                const key = `pb-search-${index}`;
                field.setAttribute('data-petite-browser-search-field', key);
                if (form) form.setAttribute('data-petite-browser-search-form', key);
                if (submit) submit.setAttribute('data-petite-browser-search-submit', key);
                if (opener) opener.setAttribute('data-petite-browser-search-opener', key);
                const displayLabel = clean(label || formText || placeholder || 'Site search');
                candidates.push({
                    label: displayLabel.length > 80 ? displayLabel.slice(0, 80) : displayLabel,
                    field_selector: `[data-petite-browser-search-field="${key}"]`,
                    submit_selector: submit ? `[data-petite-browser-search-submit="${key}"]` : '',
                    opener_selector: opener ? `[data-petite-browser-search-opener="${key}"]` : '',
                    form_selector: form ? `[data-petite-browser-search-form="${key}"]` : '',
                    submit_mode: submit ? 'button' : (form ? 'form' : 'enter'),
                    form_action: formAction,
                    search_action: searchAction,
                    form_method: formMethod,
                    query_param: queryParam,
                    field_name: name,
                    confidence: Math.min(1, Math.round(score * 100) / 100),
                    visible: isVisible,
                    readonly: !!field.readOnly,
                });
            });
            // During hydration some search pages temporarily detach the
            // input from its form, so the normal scoring pass cannot see an
            // action or submit button. A text input on a /search route is
            // still a useful qN control; register it directly.
            if (!candidates.some(candidate => candidate.field_selector) && /(?:[/]search|[/]results?|[/]find)(?:[/]|$)/i.test(location.pathname)) {
                const fallback = fields.find(field => {
                    const type = (field.getAttribute('type') || field.tagName.toLowerCase()).toLowerCase();
                    return ['search', 'text', 'textarea'].includes(type) && rendered(field);
                }) || [...document.querySelectorAll('input[name="query"], input[placeholder*="search" i], input[placeholder*="find" i]')].find(rendered);
                if (fallback) {
                    const key = 'pb-search-fallback';
                    const form = fallback.closest('form');
                    fallback.setAttribute('data-petite-browser-search-field', key);
                    if (form) form.setAttribute('data-petite-browser-search-form', key);
                    candidates.push({
                        label: clean(fallback.getAttribute('aria-label') || fallback.placeholder || 'Site search'),
                        field_selector: `[data-petite-browser-search-field="${key}"]`,
                        submit_selector: '', opener_selector: '',
                        form_selector: form ? `[data-petite-browser-search-form="${key}"]` : '',
                        submit_mode: form ? 'form' : 'enter',
                        form_action: form?.getAttribute('action') || `${location.origin}${location.pathname}`,
                        search_action: `${location.origin}${location.pathname}`,
                        form_method: (form?.getAttribute('method') || 'GET').toUpperCase(),
                        query_param: fallback.getAttribute('name') || 'q',
                        confidence: .75, visible: visible(fallback), readonly: !!fallback.readOnly,
                    });
                }
            }
            // Some sites mount the actual input only after a search icon or
            // button is clicked. Register the visible opener so the API can
            // click it before rediscovering the field.
            if (!candidates.length) {
                const openerCandidates = [...document.querySelectorAll('button, [role="button"], a')].map((element, index) => {
                    const box = element.getBoundingClientRect();
                    const style = getComputedStyle(element);
                    const label = [element.getAttribute('aria-label'), element.innerText, element.getAttribute('title')]
                        .map(clean)
                        .find(text => /^(?:search|find(?: stores?| locations?)?|search (?:this )?(?:site|page)|find near me)$/i.test(text));
                    // An anchor that already navigates to a search/results
                    // route is a link, not an opener for an editable field.
                    // Keep it in the normal link/navigation projection.
                    let navigatesToSearch = false;
                    if (element.tagName.toLowerCase() === 'a' && element.href) {
                        try { navigatesToSearch = /(?:[/]search|[/]results?|[/]find)(?:[/]|$)/i.test(new URL(element.href, location.href).pathname); } catch (_) {}
                    }
                    if (navigatesToSearch || !label
                        || style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0'
                        || box.width <= 0 || box.height <= 0 || box.bottom <= 0 || box.top >= innerHeight
                        || box.right <= 0 || box.left >= innerWidth) return null;
                    const key = `pb-search-opener-${index}`;
                    element.setAttribute('data-petite-browser-search-opener', key);
                    return {
                        label: label.length > 80 ? label.slice(0, 80) : label,
                        field_selector: '',
                        submit_selector: '',
                        opener_selector: `[data-petite-browser-search-opener="${key}"]`,
                        form_selector: '',
                        submit_mode: 'opener',
                        form_action: '',
                        search_action: '',
                        form_method: 'GET',
                        query_param: 'q',
                        confidence: .8,
                        visible: true,
                        readonly: false,
                    };
                }).filter(Boolean);
                candidates.push(...openerCandidates.slice(0, 3));
            }
            if (!candidates.some(candidate => candidate.field_selector) && /(?:[/]search|[/]results?|[/]find)(?:[/]|$)/i.test(location.pathname)) {
                const fallback = fields.find(field => {
                    const type = (field.getAttribute('type') || field.tagName.toLowerCase()).toLowerCase();
                    return ['search', 'text', 'textarea'].includes(type) && rendered(field);
                }) || [...document.querySelectorAll('input[name="query"], input[placeholder*="search" i], input[placeholder*="find" i]')].find(rendered);
                if (fallback) {
                    const key = 'pb-search-fallback';
                    const form = fallback.closest('form');
                    fallback.setAttribute('data-petite-browser-search-field', key);
                    if (form) form.setAttribute('data-petite-browser-search-form', key);
                    candidates.push({
                        label: clean(fallback.getAttribute('aria-label') || fallback.placeholder || 'Site search'),
                        field_selector: `[data-petite-browser-search-field="${key}"]`,
                        submit_selector: '', opener_selector: '',
                        form_selector: form ? `[data-petite-browser-search-form="${key}"]` : '',
                        submit_mode: form ? 'form' : 'enter',
                        form_action: form?.getAttribute('action') || `${location.origin}${location.pathname}`,
                        search_action: `${location.origin}${location.pathname}`,
                        form_method: (form?.getAttribute('method') || 'GET').toUpperCase(),
                        query_param: fallback.getAttribute('name') || 'q',
                        confidence: .75, visible: visible(fallback), readonly: !!fallback.readOnly,
                    });
                }
            }
            candidates.sort((left, right) => right.confidence - left.confidence || Number(right.visible) - Number(left.visible));
            const result = [];
            const seen = new Set();
            for (const candidate of candidates) {
                const key = `${candidate.form_selector}|${candidate.label}`;
                if (seen.has(key)) continue;
                seen.add(key);
                result.push(candidate);
                if (result.length >= 3) break;
            }
            return result;
        }""")

    async def wait_for_search_results(self, *, timeout_ms: int = 60_000) -> dict[str, Any]:
        """Wait for a dynamic search page to expose result records."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        timeout_ms = max(1_000, min(int(timeout_ms), 60_000))
        started = monotonic()
        while True:
            if self._challenge_header():
                return {"access_block": "human-verification", "settled": False, "timed_out": False}
            state = await self.page.evaluate(r"""() => {
                const accessBlock = (""" + DETECT_CLOUDFLARE + r""")();
                if (accessBlock) return {access_block:accessBlock};
                const clean = value => (value || '').replace(/\s+/g, ' ').trim();
                const root = document.querySelector('main, [role="main"], article') || document.body;
                const path = location.pathname.toLowerCase();
                const applicable = /(?:\/search|\/results?|\/find|epasearch)/i.test(path)
                    || [...new URLSearchParams(location.search).keys()].some(key => /^(?:q|query|search|term|keyword|querytext)$/i.test(key));
                if (!applicable) return {applicable: false, ready: true, count: 0};
                const text = clean(root.innerText);
                const empty = /(?:no results?|no matches?|did not match|0 results?|nothing found|try another search)/i.test(text);
                const visible = element => { const box = element.getBoundingClientRect(); const style = getComputedStyle(element); return style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0' && box.width > 0 && box.height > 0; };
                const epa = [...document.querySelectorAll('dt.searchresult')].filter(visible).length;
                const cards = [...root.querySelectorAll('article, [class*="search-result" i], [class*="result-item" i], [data-testid*="result" i]')].filter(visible).length;
                const links = [...root.querySelectorAll('a[href]')].filter(link => visible(link) && !link.closest('header, nav, footer, aside, [role="navigation"]') && clean(link.innerText || link.getAttribute('aria-label')).length > 2).length;
                const count = Math.max(epa, cards, Math.min(links, 20));
                const isEpa = /epasearch/i.test(path);
                const ready = empty || (isEpa ? epa >= 2 : cards >= 2 || (links >= 3 && text.length > 120));
                return {applicable: true, ready, count};
            }""")
            if state.get("access_block"):
                return {**state, "settled": False, "timed_out": False}
            if not state.get("applicable") or state.get("ready"):
                return {**state, "settled": True, "timed_out": False, "elapsed_ms": round((monotonic() - started) * 1000)}
            elapsed = (monotonic() - started) * 1000
            if elapsed >= timeout_ms:
                return {**state, "settled": False, "timed_out": True, "elapsed_ms": round(elapsed)}
            await self.page.wait_for_timeout(250)

    async def execute_search(self, control: dict[str, Any], query: str) -> dict[str, Any]:
        """Fill and submit one registered site-search control.

        Search handles may be introduced in a header and used after the page
        has been scrolled away from it. Restore the control's visibility before
        deciding that the handle is unavailable.
        """
        if self.page is None:
            raise RuntimeError("browser session is not open")

        async def reveal(locator: Any) -> bool:
            try:
                if await locator.is_visible():
                    return True
            except Exception:
                return False
            try:
                await locator.scroll_into_view_if_needed(timeout=5_000)
                await self.page.wait_for_timeout(100)
                if await locator.is_visible():
                    return True
            except Exception:
                pass
            # Responsive headers often hide their search field when scrolled.
            # Returning to the top lets the original field or its opener render.
            try:
                await self.page.evaluate("window.scrollTo(0, 0)")
                await self.page.wait_for_timeout(100)
                return await locator.is_visible()
            except Exception:
                return False

        field_selector = control.get("field_selector") or ""
        field = self.page.locator(field_selector).first if field_selector else None
        opener_selector = control.get("opener_selector") or ""
        if opener_selector:
            opener = self.page.locator(opener_selector).first
            if await reveal(opener):
                await opener.click(timeout=5_000)
                await self.page.wait_for_timeout(200)
        if field is None or not await reveal(field):
            # The header may have been rebuilt while scrolling, or an opener may
            # have just mounted a dialog. Rediscover the editable search field.
            try:
                candidates = await self.search_controls()
            except Exception:
                candidates = []
            label = (control.get("label") or "").casefold()
            matching = [candidate for candidate in candidates
                        if not label or label in (candidate.get("label") or "").casefold()
                        or (candidate.get("label") or "").casefold() in label]
            refreshed = next((candidate for candidate in matching if candidate.get("field_selector") and not candidate.get("readonly")), None)
            if refreshed is None:
                refreshed = next((candidate for candidate in candidates if candidate.get("field_selector") and not candidate.get("readonly")), None)
            if refreshed:
                control = {**control, **refreshed}
                field = self.page.locator(control["field_selector"]).first
                opener_selector = control.get("opener_selector") or ""
                if opener_selector:
                    opener = self.page.locator(opener_selector).first
                    if await reveal(opener):
                        await opener.click(timeout=5_000)
                        await self.page.wait_for_timeout(200)
            if field is None or not await reveal(field):
                raise RuntimeError("search field is unavailable")

        # Some sites (notably Algolia/React storefronts) expose a visible
        # readonly trigger in the header. Clicking it mounts a second,
        # editable dialog field; rediscover that field before filling.
        field_readonly = bool(control.get("readonly"))
        if not field_readonly:
            try:
                field_readonly = not await field.is_editable()
            except Exception:
                pass
        if field_readonly:
            trigger_selector = control.get("submit_selector") or control.get("opener_selector") or ""
            if trigger_selector:
                trigger = self.page.locator(trigger_selector).first
                if await reveal(trigger):
                    try:
                        if await trigger.is_enabled():
                            await trigger.click(timeout=10_000)
                            await self.page.wait_for_timeout(200)
                    except Exception:
                        pass
            label = (control.get("label") or "").casefold()
            refreshed = None
            # Give React/Algolia a short window to mount the dialog input.
            for _ in range(15):
                try:
                    candidates = await self.search_controls()
                except Exception:
                    candidates = []
                matching = [candidate for candidate in candidates
                            if (not label or label in (candidate.get("label") or "").casefold()
                                or (candidate.get("label") or "").casefold() in label)]
                refreshed = next((candidate for candidate in matching if not candidate.get("readonly")), None)
                if refreshed:
                    break
                await self.page.wait_for_timeout(100)
            if not refreshed:
                raise RuntimeError("search field is unavailable")
            control = {**control, **refreshed}
            field = self.page.locator(control["field_selector"]).first
            if not await reveal(field):
                raise RuntimeError("search field is unavailable")
            # Let Playwright's fill() provide the final editability check;
            # dialog frameworks can transiently report false while mounting.
        before_url = self.page.url
        before_text = await self.page.evaluate("""() => (document.querySelector('main, [role=main], article')?.innerText || document.body.innerText || '').replace(/\\s+/g, ' ').slice(0, 5000)""")
        try:
            before_state = await self.content_state()
        except Exception:
            before_state = {"supported": False, "signature": ""}
        await field.fill(query)
        submit_selector = control.get("submit_selector")
        submit_error = False
        # Keyboard submission is the closest equivalent to a human pressing
        # Enter and is the most reliable path for SPA forms such as Food52.
        # Give the page a brief chance to navigate or update before falling
        # back to an explicit submit-button click.
        enter_error = False
        try:
            await field.press("Enter")
        except Exception:
            enter_error = True
        await self.page.wait_for_timeout(350)
        probe_url = self.page.url
        try:
            probe_text = await self.page.evaluate("""() => (document.querySelector('main, [role=main], article')?.innerText || document.body.innerText || '').replace(/\s+/g, ' ').slice(0, 5000)""")
        except Exception:
            probe_text = ""
        enter_changed = probe_url != before_url or probe_text != before_text
        if (enter_error or not enter_changed) and submit_selector:
            submit = self.page.locator(submit_selector).first
            if await submit.is_visible() and await submit.is_enabled():
                try:
                    await submit.click(timeout=10_000)
                except Exception:
                    # Consent/ad layers can briefly intercept pointer events;
                    # the canonical GET fallback below remains available.
                    submit_error = True
            else:
                submit_error = True
        if before_state.get("supported"):
            settled = await self.wait_for_content_settle(
                previous_signature=before_state.get("signature"),
                timeout_ms=60_000,
                poll_ms=250,
                stable_polls=3,
            )
            blocked = settled.get("access_block")
            if not blocked:
                blocked = (await self.wait_for_search_results(timeout_ms=60_000)).get("access_block")
            if blocked:
                return {"url": self.page.url, "changed": True, "access_block": blocked}
        else:
            await self.page.wait_for_timeout(500)
        after_text = await self.page.evaluate("""() => (document.querySelector('main, [role=main], article')?.innerText || document.body.innerText || '').replace(/\\s+/g, ' ').slice(0, 5000)""")
        after_url = self.page.url
        url_changed = after_url != before_url
        changed = url_changed or after_text != before_text
        search_action = control.get("search_action") or ""
        has_search_url = bool(control.get("form_action") or search_action)
        try:
            has_search_url = has_search_url or bool(await self.page.evaluate(
                """() => /(?:[/]search|[/]results?|[/]find)(?:[/]|$)/i.test(location.pathname) || [...new URLSearchParams(location.search).keys()].some(key => /^(?:q|query|search|term|keyword)$/i.test(key))"""
            ))
        except Exception:
            pass
        is_get = (control.get("form_method") or "GET").upper() == "GET"
        after_location = urlparse(after_url)
        current_is_search = bool(re.search(r"/(?:search|results?|find)(?:/|$)", after_location.path, re.I))
        path_query_search = bool(
            not control.get("field_name")
            and re.search(r"/(?:search|results?)/?$", control.get("form_action") or "", re.I)
        )
        # Some SPA forms first perform a native GET to the homepage (for
        # example /?q=pasta), while their canonical SearchAction is /search?query=pasta.
        # Food.com uses a nameless input and encodes the query as /search/<term>.
        canonical_search_needed = bool(search_action and not current_is_search) or (
            path_query_search and current_is_search and not after_location.query
            and bool(re.search(r"/(?:search|results?)/?$", after_location.path, re.I))
        )
        if ((not url_changed or canonical_search_needed or submit_error)
                and (has_search_url or submit_error) and is_get):
            # Some commerce forms handle Enter through client-side code without
            # navigating. A GET action remains a reliable fallback contract.
            action = control.get("form_action") or control.get("search_action") or before_url
            parameter = control.get("query_param") or "q"
            if path_query_search:
                fallback_url = await self.page.evaluate(
                    """({action, query}) => { const target = new URL(action || location.href, location.href); target.pathname = target.pathname.replace(/\/+$/, '') + '/' + encodeURIComponent(query); target.search = ''; target.hash = ''; return target.href; }""",
                    {"action": action, "query": query},
                )
            else:
                fallback_url = await self.page.evaluate(
                    """({action, parameter, query}) => { const target = new URL(action || location.href, location.href); target.searchParams.set(parameter, query); return target.href; }""",
                    {"action": action, "parameter": parameter, "query": query},
                )
            if fallback_url:
                if fallback_url != before_url:
                    await self.navigate(fallback_url)
                    if before_state.get("supported"):
                        settled = await self.wait_for_content_settle(
                            previous_signature=before_state.get("signature"),
                            timeout_ms=60_000,
                            poll_ms=250,
                            stable_polls=3,
                        )
                        blocked = settled.get("access_block")
                        if not blocked:
                            blocked = (await self.wait_for_search_results(timeout_ms=60_000)).get("access_block")
                        if blocked:
                            return {"url": self.page.url, "changed": True, "access_block": blocked}
                    after_url = self.page.url
                    changed = after_url != before_url
                else:
                    # Repeating the query already present in the URL is still
                    # a valid search request; let the service render a fresh
                    # page revision instead of reporting it as unavailable.
                    changed = True
        return {"url": after_url, "changed": changed}

    async def set_form_values(self, fields: list[dict[str, Any]], values: dict[str, Any]) -> None:
        if self.page is None:
            raise RuntimeError("browser session is not open")
        for field in fields:
            if field["id"] not in values:
                continue
            locator = self.page.locator(field["selector"])
            value = values[field["id"]]
            if field["type"] in {"checkbox", "radio"}:
                if bool(value):
                    await locator.check()
                else:
                    await locator.uncheck()
            elif field["type"].startswith("select"):
                await locator.select_option(str(value))
            else:
                await locator.fill(str(value))

    async def submit_form(self, selector: str) -> None:
        if self.page is None:
            raise RuntimeError("browser session is not open")
        await self.page.locator(selector).click(timeout=5_000)
        await self.page.wait_for_timeout(250)

    async def visible_content_atoms(self) -> list[dict[str, Any]]:
        """Extract visible semantic text directly from the rendered DOM."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.evaluate(r"""() => {
            const visible = element => {
                const box = element.getBoundingClientRect();
                const style = getComputedStyle(element);
                if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0' || !box.width || !box.height || box.bottom <= 0 || box.top >= innerHeight || box.right <= 0 || box.left >= innerWidth) return false;
                if (element.checkVisibility) { try { if (!element.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false; } catch (_) {} }
                return true;
            };
            const chrome = element => element.closest('header, nav, footer, aside, [role="banner"], [role="navigation"], [role="contentinfo"], [role="complementary"], [role="dialog"], [aria-modal="true"]');
            const atoms = [];
            for (const element of document.querySelectorAll('h1, h2, h3, h4, h5, h6, p, blockquote, li, dt, dd')) {
                if (!visible(element) || chrome(element)) continue;
                if (element.matches('p, blockquote, dt, dd') && element.closest('li')) continue;
                const text = (element.innerText || '').replace(/\s+/g, ' ').trim();
                if (!text) continue;
                atoms.push({tag: element.tagName.toLowerCase(), level: /^h[1-6]$/.test(element.tagName) ? Number(element.tagName.slice(1)) : null, text: text.slice(0, 1000)});
            }
            return atoms;
        }""")

    async def dom_hierarchy(self, *, viewport_only: bool = False, max_nodes: int = 2000) -> dict[str, Any]:
        """Return a bounded semantic DOM tree with approximate visual geometry."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.evaluate(r"""({viewportOnly, maxNodes}) => {
            const semanticTags = new Set(['main', 'header', 'nav', 'footer', 'aside', 'section', 'article', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'ul', 'ol', 'li', 'form', 'label', 'button', 'a', 'input', 'select', 'textarea', 'fieldset', 'legend', 'figure', 'img', 'table', 'thead', 'tbody', 'tr', 'th', 'td', 'dl', 'dt', 'dd', 'blockquote']);
            let nodes = 0;
            const clean = value => (value || '').replace(/\s+/g, ' ').trim();
            const stateOf = element => {
                const style = getComputedStyle(element);
                const box = element.getBoundingClientRect();
                const hidden = style.display === 'none' || style.visibility === 'hidden' || element.hasAttribute('inert') || element.closest('[aria-hidden="true"]');
                if (hidden) return 'hidden';
                if (element.getAttribute('aria-expanded') === 'false') return 'collapsed';
                if (box.bottom <= 0 || box.top >= innerHeight || box.right <= 0 || box.left >= innerWidth) return 'offscreen';
                if (element.checkVisibility) { try { if (!element.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return 'hidden'; } catch (_) {} }
                return 'visible';
            };
            const walk = element => {
                if (++nodes > maxNodes || ['SCRIPT', 'STYLE', 'TEMPLATE', 'NOSCRIPT'].includes(element.tagName)) return null;
                const state = stateOf(element);
                if (viewportOnly && state !== 'visible') return null;
                const children = [...element.children].map(walk).filter(Boolean);
                const tag = element.tagName.toLowerCase();
                const role = element.getAttribute('role') || '';
                const directText = [...element.childNodes].filter(node => node.nodeType === Node.TEXT_NODE).map(node => node.nodeValue).join(' ');
                const text = clean(directText).slice(0, 240);
                const label = clean(element.getAttribute('aria-label') || element.getAttribute('alt') || element.getAttribute('name') || '');
                const meaningful = semanticTags.has(tag) || !!role || !!label || !!text || children.length > 0;
                if (!meaningful) return null;
                const box = element.getBoundingClientRect();
                return {tag, role, label, text, state, rect: [Math.round(box.x), Math.round(box.y), Math.round(box.width), Math.round(box.height)], children};
            };
            return walk(document.body) || {tag: 'body', role: '', label: '', text: '', state: 'visible', rect: [0, 0, 0, 0], children: []};
        }""", {"viewportOnly": viewport_only, "maxNodes": max(100, min(max_nodes, 10000))})

    async def content_geometry(self, *, viewport_only: bool = False, max_nodes: int = 2000) -> dict[str, Any]:
        """Return a rendered, content-only tree with document-pixel rectangles.

        This is intentionally a diagnostic map rather than the v2 response. It
        preserves visual containment while excluding human interaction chrome.
        """
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.evaluate(r"""({viewportOnly, maxNodes}) => {
            const semanticTags = new Set(['main', 'section', 'article', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'blockquote', 'ul', 'ol', 'li', 'dl', 'dt', 'dd', 'figure', 'img', 'table', 'thead', 'tbody', 'tr', 'th', 'td']);
            const atomicTextTags = new Set(['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'blockquote', 'figcaption', 'dt', 'dd', 'th', 'td']);
            // Navigation inside the primary content can be real page data
            // (Wikipedia's language/project lists, article TOCs), unlike the
            // global header navigation handled separately. Keep it in the
            // geometry map; only explicit navigation landmarks are omitted.
            const ignored = 'script, style, template, noscript, form, input, select, textarea, button, sup, .reference, .mw-ref, [role="doc-noteref"], [role="doc-biblioref"], [role="banner"], [role="navigation"], [role="contentinfo"], [role="complementary"], [role="dialog"], [aria-modal="true"], [role="menu"], [role="listbox"]';
            const clean = value => (value || '').replace(/\s+/g, ' ').trim();
            const componentOf = element => {
                const stateClass = /^(?:active|current|selected|visible|hidden|open|closed|disabled|enabled|focus|hover|loaded|loading|swiper-slide-(?:active|next|prev|visible|fully-visible)|slick-(?:active|current))$/i;
                const classes = [...element.classList].filter(value => value && !stateClass.test(value)).slice(0, 12);
                const data = [...element.attributes].map(attribute => attribute.name)
                    .filter(name => name.startsWith('data-') && !/^data-(?:reactroot|reactid)$/i.test(name)).slice(0, 8);
                const style = getComputedStyle(element);
                return {classes, data, role: element.getAttribute('role') || '', layout: style.display || ''};
            };
            let visited = 0;
            const stateOf = element => {
                const style = getComputedStyle(element);
                const box = element.getBoundingClientRect();
                // Carousels keep inactive, non-cloned panels in the DOM with
                // aria-hidden=true. They are still meaningful content cards:
                // preserve them for the compact map, but never preserve slick
                // clones or arbitrary hidden content elsewhere on the page.
                const carouselSlide = element.closest('.slick-slide:not(.slick-cloned), .swiper-slide:not(.swiper-slide-duplicate), [role="tabpanel"]');
                const carouselRoot = carouselSlide?.closest('[aria-roledescription="carousel"], [class*="carousel" i], [class*="slick" i], [class*="swiper" i], [class*="splide" i], [role="tablist"]');
                const preserveCarousel = Boolean(carouselSlide && carouselRoot && !carouselSlide.matches('.slick-cloned, .swiper-slide-duplicate'));
                if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0' || element.hasAttribute('inert')) return 'hidden';
                if (!preserveCarousel && element.closest('[aria-hidden="true"]')) return 'hidden';
                if (preserveCarousel && (box.width || box.height || element.children.length)) return 'carousel';
                // CSS layout wrappers can have no box of their own while
                // their children render normally (for example display-like
                // grid/contents shells). Keep traversing those containers.
                if ((!box.width || !box.height) && !element.children.length) return 'hidden';
                if (element.getAttribute('aria-expanded') === 'false') return 'collapsed';
                if (!box.width || !box.height) return 'visible';
                if (box.bottom <= 0) return 'above_viewport';
                if (box.top >= innerHeight) return 'below_viewport';
                return 'visible';
            };
            const walk = element => {
                if (++visited > maxNodes || element.matches(ignored)) return null;
                // Some sites use plain header/aside elements as layout
                // wrappers inside the primary content (for example Yale).
                // Ignore global chrome, but retain semantic content nested
                // under main/article landmarks.
                if (element.matches('header, aside')
                        && !element.closest('main, [role="main"], article')) return null;
                const enclosingLink = element.closest('a[href]');
                const rawLink = enclosingLink?.getAttribute('href') || '';
                const modalLink = /^javascript:/i.test(rawLink)
                    || (rawLink.startsWith('#') && (enclosingLink?.matches('[data-modal], [data-fancybox], [aria-haspopup="dialog"]') || /^zoom$/i.test(clean(enclosingLink?.innerText))));
                if (modalLink) return null;
                const filterRoot = element.closest('[data-testid*="filter" i], [data-test*="filter" i], [class*="filter" i], [id*="filter" i], [aria-label*="filter" i]');
                if (filterRoot && filterRoot !== element && !filterRoot.matches('main, [role="main"]') && filterRoot.querySelector('input, select, button, [role="checkbox"], [role="combobox"]')) return null;
                const state = stateOf(element);
                if (state === 'hidden' || (viewportOnly && state !== 'visible')) return null;
                const children = [...element.children].map(walk).filter(Boolean);
                let directText = clean([...element.childNodes]
                    .filter(node => node.nodeType === Node.TEXT_NODE)
                    .map(node => node.nodeValue).join(' '));
                // Wikipedia and similar sites split citation brackets into
                // separate nodes. They are navigation noise without a source.
                if (/^(?:\[|\]|\[\d+(?:[\s,–-]\d+)*\]|\^)$/.test(directText)) directText = '';
                const tag = element.tagName.toLowerCase();
                const rawLabel = clean(element.getAttribute('aria-label') || element.getAttribute('alt') || '');
                // Drupal's external-link module adds this long aria label to
                // every outbound-link icon. It is instructional boilerplate,
                // not page content; retaining it makes each external link
                // appear to contain the same sentence and hides the real link
                // text. Keep the link itself and its handle, but drop the icon
                // label from the content geometry.
                const label = /^links to other government and non-government sites will typically appear/i.test(rawLabel)
                    ? '' : rawLabel;
                // Direct text plus recursively collected children changes
                // inline order: "role in <a>Film</a> (1988)" becomes
                // "role in (1988) Film". Preserve the rendered text of
                // atomic prose nodes while retaining anchor children for
                // their navigation metadata.
                const contentText = atomicTextTags.has(tag) ? clean(element.innerText).slice(0, 12000) : '';
                const semantic = semanticTags.has(tag) || tag === 'a' || !!element.getAttribute('role');
                if (!semantic && !directText && !label && children.length === 0) return null;
                const component = componentOf(element);
                // Wrapper elements with a single surviving child add no visual
                // information. Carry their component signature into the child
                // before collapsing so repeated React/CSS component identity
                // remains available to the local bucket detector.
                if (!semantic && !directText && !label && children.length === 1) {
                    const child = children[0];
                    const signature = [tag, ...component.classes, ...component.data, component.role].filter(Boolean).join('.');
                    if (signature) child.componentAncestors = [signature, ...(child.componentAncestors || [])].slice(0, 4);
                    return child;
                }
                // DOM sibling order can differ from the rendered grid/flex
                // order. Keep ownership from the DOM, but order siblings by
                // their document-space position for all downstream consumers.
                children.sort((left, right) => left.rect[1] - right.rect[1] || left.rect[0] - right.rect[0] || left.rect[2] - right.rect[2]);
                const box = element.getBoundingClientRect();
                const nearestLink = enclosingLink;
                const href = nearestLink && !/^#cite/i.test(nearestLink.getAttribute('href') || '') ? nearestLink.href : '';
                const rawMediaSource = tag === 'img' ? (element.currentSrc || element.src || '') : '';
                const mediaSource = /^(?:data|blob):/i.test(rawMediaSource) ? '' : rawMediaSource;
                return {
                    tag: semantic ? tag : 'group',
                    sourceTag: tag,
                    label: label.slice(0, 160),
                    // Keep the complete paragraph for its text handle. The
                    // projector, not geometry collection, decides its brief
                    // five-word preview.
                    text: directText.slice(0, 12000),
                    contentText,
                    // Preserve the nearest anchor on nested title spans as
                    // well as on the <a> itself. Some result cards collapse
                    // the anchor wrapper during geometry simplification.
                    href,
                    mediaSource,
                    component,
                    state,
                    rect: [Math.round(box.x + scrollX), Math.round(box.y + scrollY), Math.round(box.width), Math.round(box.height)],
                    children,
                };
            };
            const featureProfile = node => {
                const features = new Set();
                let links = 0;
                const structure = [];
                const visit = current => {
                    const value = `${current.label || ''} ${current.text || ''}`.trim();
                    if (current.href) links += 1;
                    if (structure.length < 24) structure.push(current.sourceTag || current.tag || 'group');
                    if (current.tag === 'img' || current.sourceTag === 'img') features.add('image');
                    if (/^h[1-6]$/.test(current.sourceTag || current.tag)) features.add('heading');
                    if (value) {
                        if (/[$£€]\s?\d|\b(?:login to see price|from\s+\d+)/i.test(value)) features.add('price');
                        else if (value.split(/\s+/).length > 20) features.add('long_text');
                        else features.add('text');
                    }
                    current.children.forEach(visit);
                };
                visit(node);
                const [,, width, height] = node.rect;
                const component = node.component || {};
                return {features, tag: node.sourceTag || node.tag, width, height, links, structure,
                    classes: new Set(component.classes || []), data: new Set(component.data || []),
                    ancestors: new Set(node.componentAncestors || []), role: component.role || ''};
            };
            const jaccard = (left, right) => {
                const union = new Set([...left, ...right]);
                if (!union.size) return 0;
                return [...left].filter(value => right.has(value)).length / union.size;
            };
            const similarity = (left, right) => {
                const union = new Set([...left.features, ...right.features]);
                const shared = [...left.features].filter(feature => right.features.has(feature)).length;
                const content = union.size ? shared / union.size : 0;
                const shape = (Math.min(left.width, right.width) / Math.max(left.width, right.width)
                    + Math.min(left.height, right.height) / Math.max(left.height, right.height)) / 2;
                const structure = jaccard(new Set(left.structure), new Set(right.structure));
                const component = Math.max(jaccard(left.classes, right.classes), jaccard(left.data, right.data), jaccard(left.ancestors, right.ancestors));
                const tagRole = Number(left.tag === right.tag) * 0.75 + Number(left.role === right.role) * 0.25;
                return 0.25 * content + 0.25 * structure + 0.25 * component + 0.15 * tagRole + 0.10 * shape;
            };
            const annotateRepeats = node => {
                node.children.forEach(annotateRepeats);
                const candidates = node.children
                    .map((child, index) => ({child, index}))
                    .filter(({child}) => child.state !== 'hidden' && child.rect[2] > 8 && child.rect[3] > 8)
                    .map(({child, index}) => ({child, index, profile: featureProfile(child)}));
                const buckets = [];
                for (const candidate of candidates) {
                    let best = null;
                    let bestScore = 0;
                    for (const bucket of buckets) {
                        const score = similarity(candidate.profile, bucket.prototype);
                        if (score >= 0.70 && score > bestScore) { best = bucket; bestScore = score; }
                    }
                    if (!best) {
                        buckets.push({members: [candidate], prototype: candidate.profile});
                        continue;
                    }
                    best.members.push(candidate);
                    // The bucket prototype evolves with its members: optional
                    // badges or swatches cannot define the entire block.
                    const counts = new Map();
                    for (const member of best.members) for (const feature of member.profile.features) counts.set(feature, (counts.get(feature) || 0) + 1);
                    best.prototype = {
                        tag: best.prototype.tag,
                        role: best.prototype.role,
                        width: best.members.reduce((sum, member) => sum + member.profile.width, 0) / best.members.length,
                        height: best.members.reduce((sum, member) => sum + member.profile.height, 0) / best.members.length,
                        links: Math.round(best.members.reduce((sum, member) => sum + member.profile.links, 0) / best.members.length),
                        structure: best.prototype.structure,
                        classes: best.prototype.classes,
                        data: best.prototype.data,
                        ancestors: best.prototype.ancestors,
                        features: new Set([...counts].filter(([, count]) => count / best.members.length >= 0.5).map(([feature]) => feature)),
                    };
                }
                const repeated = buckets.filter(bucket => bucket.members.length >= 3).sort((a, b) => b.members.length - a.members.length);
                if (!repeated.length) return;
                node.repeats = repeated.flatMap(bucket => {
                    const runs = [];
                    let run = [];
                    for (const member of bucket.members.sort((a, b) => a.index - b.index)) {
                        const previous = run[run.length - 1];
                        const between = previous ? node.children.slice(previous.index + 1, member.index) : [];
                        const boundary = between.some(child => /^h[1-6]$/.test(child.sourceTag || child.tag) || ['section', 'article'].includes(child.sourceTag || child.tag));
                        if (previous && (member.index - previous.index > 2 || boundary)) {
                            if (run.length >= 3) runs.push(run);
                            run = [];
                        }
                        run.push(member);
                    }
                    if (run.length >= 3) runs.push(run);
                    return runs.map(members => {
                        const counts = new Map();
                        for (const member of members) for (const feature of member.profile.features) counts.set(feature, (counts.get(feature) || 0) + 1);
                        const core = [...counts].filter(([, count]) => count / members.length >= 0.75).map(([feature]) => feature);
                        const optional = [...counts].filter(([, count]) => count >= 2 && count / members.length < 0.75).map(([feature]) => feature);
                        const linkStrip = !core.some(value => ['image', 'price', 'heading', 'long_text'].includes(value))
                            && members.filter(member => member.profile.links > 0).length / members.length >= 0.75;
                        const confidence = members.reduce((sum, member) => sum + similarity(member.profile, bucket.prototype), 0) / members.length;
                        return {items: members.length, indexes: members.map(member => member.index), core, optional,
                            kind: linkStrip ? 'link_strip' : 'content', confidence: Math.round(confidence * 100) / 100};
                    });
                });
                if (node.repeats.length) node.repeat = node.repeats[0];
            };
            // When a page declares its primary content, use it as the map
            // root. Prefer an explicit page-level role=main: some sites put
            // nested <main> elements inside scoreboards/widgets.
            const largest = elements => [...elements]
                .filter(element => {
                    const box = element.getBoundingClientRect();
                    return box.width > 0 && box.height > 0;
                })
                .sort((left, right) => {
                    const a = left.getBoundingClientRect(), b = right.getBoundingClientRect();
                    return (b.width * b.height) - (a.width * a.height);
                })[0] || null;
            const primary = largest(document.querySelectorAll('[role="main"]'))
                || largest(document.querySelectorAll('main'));
            const articles = document.querySelectorAll('article');
            const root = primary || (articles.length === 1 ? articles[0] : document.body);
            let tree = walk(root);
            if (!tree && root !== document.body) {
                visited = 0;
                tree = walk(document.body);
            }
            tree ||= {tag: 'body', sourceTag: 'body', label: '', text: '', state: 'visible', rect: [0, 0, 0, 0], children: []};
            // Wikimedia-style portals put useful project/app links in a
            // visible footer rather than the primary <main>. Include that
            // structured project footer without reintroducing ordinary
            // ecommerce/legal footers on every page.
            const footer = document.querySelector('footer');
            const projectFooter = footer && footer.querySelector(
                '[class*="other-project" i], [class*="sister-project" i], [class*="related-project" i], [data-jsl10n*="portal" i]'
            );
            if (projectFooter && footer !== root) {
                const savedVisited = visited;
                const footerTree = walk(footer);
                visited = savedVisited;
                if (footerTree) {
                    tree.children = [...(tree.children || []), footerTree]
                        .sort((left, right) => left.rect[1] - right.rect[1] || left.rect[0] - right.rect[0]);
                    const right = Math.max(tree.rect[0] + tree.rect[2], footerTree.rect[0] + footerTree.rect[2]);
                    const bottom = Math.max(tree.rect[1] + tree.rect[3], footerTree.rect[1] + footerTree.rect[3]);
                    tree.rect = [tree.rect[0], Math.min(tree.rect[1], footerTree.rect[1]), right - tree.rect[0], bottom - Math.min(tree.rect[1], footerTree.rect[1])];
                }
            }
            annotateRepeats(tree);
            return tree;
        }""", {"viewportOnly": viewport_only, "maxNodes": max(100, min(max_nodes, 10000))})

    async def rendered_html(self) -> str:
        """Return the current post-interaction DOM snapshot."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.content()

    async def diagnostic_markdown(self) -> str:
        """Return an unsuppressed Markdown diagnostic of the rendered document."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        data = await self.page.evaluate(r"""() => {
            const clean = value => (value || '').replace(/[\t ]+/g, ' ').trim();
            const links = [...document.querySelectorAll('a[href]')].map(link => ({
                label: clean(link.innerText || link.getAttribute('aria-label') || link.getAttribute('title')),
                source: link.href || link.getAttribute('href') || '',
            }));
            const images = [...document.querySelectorAll('img')].map(image => {
                const box = image.getBoundingClientRect();
                return {
                    alt: clean(image.getAttribute('alt') || image.getAttribute('aria-label')),
                    source: image.currentSrc || image.src || '',
                    width: Math.round(box.width),
                    height: Math.round(box.height),
                };
            });
            const text = document.body?.innerText || '';
            return {
                title: document.title || '',
                url: location.href,
                ready: document.readyState,
                elements: document.body?.querySelectorAll('*').length || 0,
                text,
                links,
                images,
            };
        }""")
        text = re.sub(r"\n[\t ]*\n(?:[\t ]*\n)+", "\n\n", (data.get("text") or "").strip())
        lines = [f"# {data.get('title') or '(untitled page)'}", "",
                 "[diagnostic:full rendered page]", f"[url:{data.get('url') or ''}]",
                 f"[ready:{data.get('ready') or 'unknown'}; elements:{data.get('elements', 0)}; text-chars:{len(text)}]",
                 "", "## Rendered text", "", text or "(no rendered body text)"]

        seen_links: set[tuple[str, str]] = set()
        links: list[dict[str, Any]] = []
        for link in data.get("links", []):
            key = (link.get("label") or "", link.get("source") or "")
            if key not in seen_links:
                seen_links.add(key)
                links.append(link)
        lines.extend(("", f"## Links [count:{len(links)}]", ""))
        for link in links:
            lines.append(f"- {link.get('label') or '(unlabelled)'} — {link.get('source') or '(no target)'}")

        images = data.get("images", [])
        lines.extend(("", f"## Images [count:{len(images)}]", ""))
        for image in images:
            lines.append(
                f"- {image.get('alt') or '(no alt)'} — {image.get('width', 0)}×{image.get('height', 0)} — {image.get('source') or '(no source)'}"
            )
        return "\n".join(lines).rstrip() + "\n"

    async def readable_content_html(self) -> str:
        """Return visible primary DOM roots for same-snapshot differential tests."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.evaluate(r"""() => {
            const ignored = 'script, style, template, noscript, form, input, select, textarea, button, header, nav, footer, aside, sup, .reference, .mw-ref, [role="doc-noteref"], [role="doc-biblioref"], [role="banner"], [role="navigation"], [role="contentinfo"], [role="complementary"], [role="dialog"], [aria-modal="true"], [role="menu"], [role="listbox"]';
            const hidden = element => {
                const style = getComputedStyle(element);
                const box = element.getBoundingClientRect();
                return style.display === 'none' || style.visibility === 'hidden'
                    || style.opacity === '0' || element.hasAttribute('inert')
                    || !!element.closest('[aria-hidden="true"]')
                    || ((!box.width || !box.height) && !element.matches('br, hr'));
            };
            const cloneReadable = element => {
                if (element.matches(ignored) || hidden(element)) return null;
                const clone = element.cloneNode(false);
                for (const child of element.childNodes) {
                    if (child.nodeType === Node.TEXT_NODE) clone.appendChild(child.cloneNode());
                    else if (child.nodeType === Node.ELEMENT_NODE) {
                        const childClone = cloneReadable(child);
                        if (childClone) clone.appendChild(childClone);
                    }
                }
                return clone;
            };
            const mains = [...document.querySelectorAll('main, [role="main"]')]
                .filter(node => !node.parentElement?.closest('main, [role="main"]'));
            const articles = [...document.querySelectorAll('article')]
                .filter(node => !node.parentElement?.closest('main, [role="main"], article'));
            const roots = mains.length ? mains : (articles.length ? articles : [document.body]);
            const wrapper = document.createElement('main');
            for (const root of roots) {
                const clone = cloneReadable(root);
                if (clone) wrapper.appendChild(clone);
            }
            return wrapper.outerHTML;
        }""")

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
        """Return visible primary-region facts from two viewports for diagnostics."""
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

    async def navigation_links(self) -> list[dict[str, Any]]:
        """Return compact rendered header/navigation routes, including hidden submenus."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.evaluate(r"""() => {
            const clean = value => (value || '').replace(/\s+/g, ' ').trim();
            const roots = [...document.querySelectorAll('header, nav, [role="navigation"]')]
                .filter(root => !root.closest('footer'));
            const output = [];
            for (const root of roots) {
                const anchors = [...root.querySelectorAll('a[href]')];
                for (const anchor of anchors) {
                    const label = clean(anchor.innerText || anchor.getAttribute('aria-label') || anchor.querySelector('img[alt]')?.alt || '');
                    const rawHref = anchor.getAttribute('href') || '';
                    if (!label || !rawHref || rawHref.startsWith('javascript:') || rawHref === '#') continue;
                    let href;
                    try { href = new URL(rawHref, document.baseURI).href; } catch { continue; }
                    const box = anchor.getBoundingClientRect();
                    const style = getComputedStyle(anchor);
                    const visible = Boolean(box.width && box.height && style.display !== 'none' && style.visibility !== 'hidden'
                        && box.bottom > 0 && box.top < innerHeight && box.right > 0 && box.left < innerWidth);
                    let depth = 0;
                    let current = anchor.parentElement;
                    while (current && current !== root) {
                        if (current.matches('ul, ol, [role="menu"], [role="group"]')) depth += 1;
                        current = current.parentElement;
                    }
                    output.push({label, href, depth: Math.max(0, depth - 1), visible});
                }
            }
            return output;
        }""")

    async def visible_accordion_controls(self) -> list[dict[str, Any]]:
        """Return visible collapsed disclosure controls with stable DOM selectors."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.eval_on_selector_all(
            "button, a[href], summary, [role=button], [aria-expanded], [aria-controls], [data-accordion-trigger], [data-view], [class*=drop-zone-toggle i], [data-testid*=accordion i], [data-test*=accordion i]",
            r"""controls => controls.flatMap((control, index) => {
                const clean = value => (value || '').replace(/\s+/g, ' ').trim();
                const box = control.getBoundingClientRect();
                const heading = control.querySelector(':scope > h1, :scope > h2, :scope > h3, :scope > h4, :scope > h5, :scope > h6, :scope > summary');
                const rawLabel = clean(heading?.innerText || control.innerText || control.getAttribute('aria-label') || '');
                const expanded = control.getAttribute("aria-expanded");
                const rawHref = control.getAttribute("href") || "";
                const role = control.getAttribute("role") || "";
                const interactive = control.matches('button, a, summary, input, [role="button"], [role="tab"], [aria-controls], [data-accordion-trigger], [data-view], [class*=drop-zone-toggle i]');
                if (!interactive) return [];
                const accordionTrigger = control.tagName === "SUMMARY" || control.hasAttribute("data-accordion-trigger") || control.hasAttribute("data-view") || /accordion|drop-zone-toggle|support-row-toggle/i.test(`${control.getAttribute("data-testid") || ""} ${control.getAttribute("data-test") || ""} ${control.className || ""}`);
                const carousel = !!control.closest('[role="tablist"], [aria-roledescription="carousel"], [class*="carousel" i], [class*="swiper" i], [class*="slick" i], [class*="splide" i], [data-testid*="carousel" i], [data-testid*="slider" i]');
                const kind = carousel ? "carousel" : (expanded !== null || accordionTrigger || /\s[+＋]$/.test(rawLabel) ? "disclosure" : (role === "tab" ? "tab" : ""));
                // Controls are cheap handles. Inspect rendered controls across
                // the document, not just the initial viewport, so a collapsed
                // details panel remains queryable when its heading is deferred.
                if (!kind || !rawLabel || !box.width || !box.height || getComputedStyle(control).display === "none" || getComputedStyle(control).visibility === "hidden") return [];
                const controlledId = control.getAttribute('aria-controls');
                const controlled = controlledId ? document.getElementById(controlledId) : null;
                const details = control.closest('details');
                const readMore = /^(?:read|show) more$/i.test(rawLabel);
                const adjacentCandidates = readMore
                    ? [control.previousElementSibling, control.nextElementSibling, control.parentElement?.previousElementSibling, control.parentElement?.nextElementSibling]
                    : [control.nextElementSibling, control.previousElementSibling, control.parentElement?.nextElementSibling, control.parentElement?.previousElementSibling];
                const adjacent = adjacentCandidates.find(node => node && !node.matches('button, a, summary, input, select')) || null;
                const component = control.closest('details, [data-accordion], [data-collapsible], [data-view], [class*="accordion" i], [class*="collaps" i], [class*="drop-zone-toggle" i]');
                const regionSelector = ':scope > [role="region"], :scope > [data-panel], :scope > [id], :scope > [class*="dropzone" i], :scope > [class*="content" i]';
                const viewName = control.getAttribute('data-view');
                const viewRegion = viewName
                    ? [...document.querySelectorAll(`[data-view="${CSS.escape(viewName)}"]`)].map(node => node.querySelector(regionSelector)).find(Boolean)
                    : null;
                const componentRegion = viewRegion || component?.querySelector(regionSelector) || null;
                const customDropzone = control.matches('[data-view], [class*=drop-zone-toggle i]')
                    && Boolean(componentRegion);
                if (control.hasAttribute('data-view') && !customDropzone) return [];
                let content = controlled || details || componentRegion;
                if (!content && adjacent && !adjacent.matches('button, a, summary, input, select')) content = adjacent;

                const generic = /^(?:show|hide|more|less|read more|show more|show less|toggle|expand|collapse)$/i.test(rawLabel.replace(/\s[+＋]$/, ''));
                const ariaLabel = clean(control.getAttribute('aria-label') || '');
                const actionLabel = ariaLabel.match(/^(?:show|hide|toggle|expand|collapse)\s+(.+?)(?:\s+subsections?)?(?::\s*(?:show|hide))?$/i)?.[1] || '';
                const localRoot = content || component || control.parentElement;
                const localHeading = localRoot?.querySelector?.('h1, h2, h3, h4, h5, h6, [role="heading"]');
                let inferred = clean(actionLabel || localHeading?.innerText || '');
                if (generic && !inferred) {
                    const headings = [...document.querySelectorAll('main h1, main h2, main h3, main h4, main h5, main h6, article h1, article h2, article h3, article h4, article h5, article h6')]
                        .map(node => ({node, rect: node.getBoundingClientRect(), size: parseFloat(getComputedStyle(node).fontSize) || 0}))
                        .filter(item => item.rect.width && item.rect.height && item.rect.top <= box.bottom && box.top - item.rect.bottom < 500);
                    headings.sort((left, right) => {
                        const leftDistance = Math.max(0, box.top - left.rect.bottom);
                        const rightDistance = Math.max(0, box.top - right.rect.bottom);
                        return leftDistance - rightDistance || right.size - left.size;
                    });
                    inferred = clean(headings[0]?.node.innerText || '');
                }
                const label = clean((generic ? inferred : rawLabel).replace(/\s[+＋]$/, ''));
                if (!label || (generic && /^(?:show|hide|more|less|toggle|expand|collapse)$/i.test(label))) return [];
                const key = `pb-control-${index}`;
                const landmark = control.closest('footer, [role="contentinfo"]') ? 'footer'
                    : (control.closest('nav, header, aside, [role="navigation"], [role="complementary"], .vector-toc, .navbox, .sidebar') ? 'nav' : '');
                control.setAttribute("data-petite-browser-control", key);
                let contentKey = '';
                if (content && !content.matches('body, main, article, [role="main"]')) {
                    contentKey = content.getAttribute('data-petite-browser-content') || `${key}-content`;
                    content.setAttribute('data-petite-browser-content', contentKey);
                    control.setAttribute('data-petite-browser-content-target', contentKey);
                }
                const inContent = !!control.closest('main, article, [role="main"]');
                const filterContext = !!control.closest('[data-testid*="filter" i], [data-test*="filter" i], [class*="filter" i], [id*="filter" i], [aria-label*="filter" i]');
                return [{label, raw_label: rawLabel, selector: `[data-petite-browser-control="${key}"]`, content_target: contentKey, expanded: expanded || "false", landmark, in_content: inContent, filter_context: filterContext, href: control.href || "", raw_href: rawHref, kind, rect: [Math.round(box.x + scrollX), Math.round(box.y + scrollY), Math.round(box.width), Math.round(box.height)]}];
            })""",
        )

    async def sampled_accordion_controls(self) -> list[dict[str, Any]]:
        """Discover rendered disclosures across the current document."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.visible_accordion_controls()

    async def expand_control(self, selector: str) -> None:
        """Expand one previously discovered disclosure in the current page context."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        await self._click_disclosure(self.page.locator(selector))
        await self.page.wait_for_timeout(250)

    async def _click_disclosure(self, control: Any, *, timeout: int = 5_000) -> None:
        """Click a disclosure, tolerating stale/inert overlays from site dialogs.

        Some sites leave an ``open`` dialog in the DOM while its CSS hides it.
        Playwright then reports that the dialog intercepts pointer events even
        though the target disclosure is visible. A forced click is a narrow
        fallback for this timeout case; normal actionability checks remain the
        first attempt.
        """
        try:
            await control.click(timeout=timeout)
        except Exception as error:
            message = f"{type(error).__name__}: {error}".casefold()
            if "timeout" not in message:
                raise
            await control.click(timeout=timeout, force=True)

    async def disclosure_text(self, selector: str) -> str:
        """Read one disclosure's rendered DOM text, restoring a closed state."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        control = self.page.locator(selector)
        was_expanded = await control.get_attribute("aria-expanded") == "true"
        if not was_expanded:
            await self._click_disclosure(control)
            await self.page.wait_for_timeout(150)
        try:
            return await control.evaluate(r"""element => {
                const targetKey = element.getAttribute('data-petite-browser-content-target');
                const contentId = element.getAttribute('aria-controls');
                const region = targetKey
                    ? document.querySelector(`[data-petite-browser-content="${CSS.escape(targetKey)}"]`)
                    : (contentId ? document.getElementById(contentId) : null);
                if (!region) return "";
                const definitions = [...region.querySelectorAll("dt")].map(term => {
                    const value = term.parentElement?.querySelector("dd")?.textContent?.trim();
                    return value ? `**${term.textContent.trim()}:** ${value}` : "";
                }).filter(Boolean);
                if (definitions.length) return definitions.join("\n\n");
                const factRows = [...region.querySelectorAll('div')].map(row => {
                    const label = row.querySelector(':scope > b, :scope > strong');
                    if (!label) return '';
                    const values = [...row.children]
                        .filter(child => child !== label)
                        .map(child => (child.innerText || child.textContent || '').replace(/\s+/g, ' ').trim())
                        .filter(Boolean);
                    return values.length ? `**${label.textContent.trim()}:** ${values.join(' ')}` : '';
                }).filter(Boolean);
                if (factRows.length >= 2) return factRows.join("\n\n");
                const controlLabels = new Set([...region.querySelectorAll('[data-petite-browser-control]')]
                    .flatMap(item => [item.innerText, item.getAttribute('aria-label')])
                    .map(value => (value || '').replace(/\s+/g, ' ').trim().toLocaleLowerCase())
                    .filter(Boolean));
                return (region.innerText || '').split(/\n+/)
                    .map(line => line.replace(/\s+/g, ' ').trim())
                    .filter(line => line && !controlLabels.has(line.toLocaleLowerCase()))
                    .join("\n\n");
            }""")
        finally:
            if not was_expanded:
                await self._click_disclosure(control)
                await self.page.wait_for_timeout(100)

    async def matching_controls(self, query: str) -> list[dict[str, Any]]:
        """Inspect current interactive elements matching query."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        return await self.page.evaluate("""query => [...document.querySelectorAll('button, [role="button"], input[type="button"], input[type="submit"], a[href]')].map(element => { const rect = element.getBoundingClientRect(); const style = getComputedStyle(element); return {tag: element.tagName.toLowerCase(), label: (element.innerText || element.value || element.getAttribute("aria-label") || "").replace(/\s+/g, " " ).trim(), href: element.href || null, visible: style.display !== "none" && style.visibility !== "hidden" && rect.width > 0 && rect.height > 0, x: Math.round(rect.x), y: Math.round(rect.y), width: Math.round(rect.width), height: Math.round(rect.height)}; }).filter(item => item.label.toLowerCase().includes(query.toLowerCase()))""", query)

    async def reset_viewport(self) -> None:
        """Return a newly rendered page to the top of the document."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        await self.page.evaluate("window.scrollTo(0, 0)")
        await self.page.wait_for_timeout(50)

    async def screenshot(self, *, timeout: float | None = None) -> bytes:
        """Capture the current viewport, suitable for OCR processing."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        if timeout is not None:
            return await self.page.screenshot(type="png", timeout=timeout)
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

    async def scroll_viewport(self, *, screens: int = 1) -> dict[str, int | bool]:
        """Scroll down by a bounded number of viewports and report movement."""
        if self.page is None:
            raise RuntimeError("browser session is not open")
        screens = max(1, min(int(screens), 5))
        before = await self.page.evaluate(
            "() => ({y: Math.round(window.scrollY), height: Math.max(document.body.scrollHeight, document.documentElement.scrollHeight), viewport: window.innerHeight})"
        )
        await self.page.evaluate("screens => window.scrollBy(0, window.innerHeight * screens)", screens)
        await self.page.wait_for_timeout(250)
        after = await self.page.evaluate(
            "() => ({y: Math.round(window.scrollY), height: Math.max(document.body.scrollHeight, document.documentElement.scrollHeight), viewport: window.innerHeight})"
        )
        return {
            "before": int(before["y"]),
            "after": int(after["y"]),
            "height": int(after["height"]),
            "viewport": int(after["viewport"]),
            "moved": int(after["y"]) > int(before["y"]),
            "at_end": int(after["y"]) + int(after["viewport"]) >= int(after["height"]) - 2,
        }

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
