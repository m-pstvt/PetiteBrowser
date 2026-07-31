"""In-memory browser-session registry with inactivity expiry."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .browser import BrowserSession, Viewport
from .compact import compact_page
from .link_filter import canonical_target, navigation_target, unique_navigation_links
from .markdown import rendered_html_to_markdown
from .ocr import ocr_screenshot
from .outline import build_outline

SESSION_TTL = timedelta(minutes=5)


class SessionExpiredError(KeyError):
    """Raised when a session is missing or idle past its expiry time."""


@dataclass
class PageRecord:
    id: str
    url: str
    markdown: str = ""
    compact: str | None = None
    links: dict[str, str] = field(default_factory=dict)
    chrome: dict[str, str] = field(default_factory=dict)
    controls: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass
class SessionRecord:
    id: str
    browser: Any
    page: PageRecord
    last_activity_at: datetime
    links: dict[str, str] = field(default_factory=dict)
    next_link_number: int = 1
    next_button_number: int = 1
    next_tab_number: int = 1


class SessionService:
    """Creates and retains isolated browser contexts for the v1 API."""

    def __init__(
        self,
        *,
        browser_factory: Callable[..., BrowserSession] = BrowserSession,
        markdown_converter: Callable[..., Any] = rendered_html_to_markdown,
        ocr_reader: Callable[[bytes], Any] = ocr_screenshot,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._browser_factory = browser_factory
        self._markdown_converter = markdown_converter
        self._ocr_reader = ocr_reader
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._sessions: dict[str, SessionRecord] = {}

    @staticmethod
    def _register_page_links(record: SessionRecord, page: PageRecord, outline: dict[str, Any], links: list[dict[str, str]]) -> None:
        """Give every rendered link a new session-wide ID and retain old IDs."""
        page.links = {}
        for action, link in zip(outline["actions"], links):
            link_id = f"l{record.next_link_number}"
            record.next_link_number += 1
            action["id"] = link_id
            href = link["href"]
            page.links[link_id] = href
            record.links[link_id] = href

    @staticmethod
    def _link_ids(page: PageRecord) -> dict[str, str]:
        return {navigation_target(href): link_id for link_id, href in page.links.items()}

    @staticmethod
    def _is_navigation_control(control: dict[str, str]) -> bool:
        raw_href = control.get("raw_href", control.get("href", "")).strip().casefold()
        return bool(raw_href and not raw_href.startswith(("#", "javascript:")))

    @staticmethod
    def _register_page_controls(record: SessionRecord, page: PageRecord, controls: list[dict[str, str]]) -> list[dict[str, str]]:
        """Assign short IDs only to collapsed disclosures on this page revision."""
        page.controls = {}
        exposed: list[dict[str, str]] = []
        for control in controls:
            if (control.get("expanded") == "true" or SessionService._is_navigation_control(control)
                    or control.get("landmark") in {"nav", "footer"}):
                continue
            kind = control.get("kind", "disclosure")
            if kind == "tab":
                control_id = f"t{record.next_tab_number}"
                record.next_tab_number += 1
            else:
                control_id = f"b{record.next_button_number}"
                record.next_button_number += 1
                kind = "disclosure"
            item = {"id": control_id, "label": control["label"], "selector": control["selector"], "kind": kind}
            page.controls[control_id] = item
            exposed.append({"id": control_id, "label": control["label"], "kind": kind})
        return exposed

    async def _render_page(self, browser: Any, *, current_url: str) -> tuple[str, str, list[dict[str, str]], str | None, list[str], dict[str, str], list[dict[str, str]], str]:
        """Collect DOM data and two OCR samples, restoring the initial viewport."""
        first, first_links, second, second_links = await browser.sampled_viewport_links()
        html = await browser.rendered_html()
        markdown = await self._markdown_converter(html)
        title = await browser.title()
        primary_content_text = await browser.primary_content_text()
        primary_blocks = await browser.sampled_primary_blocks()
        controls = await browser.sampled_accordion_controls()
        # A link styled as a disclosure (for example, a product-range picker)
        # navigates instead of expanding in place. Retain it as a normal link.
        control_links = [
            {"label": control["label"], "href": control["href"], "landmark": control.get("landmark", "")}
            for control in controls
            if self._is_navigation_control(control) and control.get("landmark") not in {"nav", "footer"}
        ]
        links = unique_navigation_links([*first_links, *control_links], current_url=current_url)
        second_by_target = {canonical_target(link["href"]): link for link in second_links}
        chrome_targets: dict[str, str] = {}
        for link in links:
            target = canonical_target(link["href"])
            landmark = link.get("landmark", "")
            second_link = second_by_target.get(target)
            remains_fixed = second_link is not None and abs(link.get("y", 0) - second_link.get("y", 0)) <= 120
            if landmark == "footer":
                chrome_targets[target] = "f1"
            elif landmark == "nav" or remains_fixed:
                # Matching targets alone is not enough: a tall product card
                # can span two viewports. Sticky chrome stays at the same y.
                chrome_targets[target] = "m1"
        try:
            first_ocr, second_ocr = await self._ocr_reader(first), await self._ocr_reader(second)
        except Exception:
            return markdown, title, links, None, ["visibility_detection_unavailable"], chrome_targets, controls, primary_content_text, primary_blocks
        # The second sample is continuation content, not merely chrome evidence.
        return markdown, title, links, first_ocr + "\n" + second_ocr, [], chrome_targets, controls, primary_content_text, primary_blocks

    def _result(self, record: SessionRecord, page: PageRecord, *, title: str, links: list[dict[str, str]], warnings: list[str], consent_accepted: bool, chrome_targets: dict[str, str], controls: list[dict[str, str]], ocr_text: str | None, primary_content_text: str, primary_blocks: list[dict[str, str]]) -> dict[str, Any]:
        outline = build_outline(title=title, markdown=page.markdown, links=links)
        self._register_page_links(record, page, outline, links)
        page.chrome = {
            link_id: chrome_targets[target]
            for target, link_id in self._link_ids(page).items()
            if target in chrome_targets
        }
        exposed_controls = self._register_page_controls(record, page, controls)
        if ocr_text is not None:
            page.compact, _ = compact_page(
                page.markdown, ocr_text, links, page_url=page.url,
                link_ids=self._link_ids(page), suppressed_link_ids=set(page.chrome), controls=exposed_controls,
                chrome_sections=list(dict.fromkeys(page.chrome.values())),
                primary_content_text=primary_content_text,
                primary_blocks=primary_blocks,
            )
        return {
            "session_id": record.id,
            "page_id": page.id,
            "url": page.url,
            "expires_at": (record.last_activity_at + SESSION_TTL).isoformat(),
            "warnings": warnings + (["cookie_consent_accepted"] if consent_accepted else []),
            "markdown": page.markdown,
            "content": page.compact,
            "chrome": [{"id": kind} for kind in dict.fromkeys(page.chrome.values())],
            "controls": exposed_controls,
            **outline,
        }

    async def create(self, *, url: str, viewport: Viewport | None = None) -> dict[str, Any]:
        browser = self._browser_factory(viewport=viewport) if viewport else self._browser_factory()
        try:
            await browser.open()
            final_url = await browser.navigate(url)
            consent_accepted = await browser.dismiss_cookie_consent()
            rendered = await self._render_page(browser, current_url=final_url)
        except Exception:
            await browser.close()
            raise
        markdown, title, links, ocr_text, warnings, chrome_targets, controls, primary_content_text, primary_blocks = rendered
        now = self._now()
        page = PageRecord(id="p_1", url=final_url, markdown=markdown)
        record = SessionRecord(f"s_{secrets.token_urlsafe(9)}", browser, page, now)
        self._sessions[record.id] = record
        return self._result(record, page, title=title, links=links, warnings=warnings, consent_accepted=consent_accepted, chrome_targets=chrome_targets, controls=controls, ocr_text=ocr_text, primary_content_text=primary_content_text, primary_blocks=primary_blocks)

    async def follow(self, session_id: str, page_id: str, link_id: str) -> dict[str, Any]:
        """Follow any session link without replacing its browser context."""
        record = await self.get(session_id)
        try:
            href = record.links[link_id]
        except KeyError as error:
            raise KeyError(link_id) from error
        final_url = await record.browser.navigate(href)
        consent_accepted = await record.browser.dismiss_cookie_consent()
        markdown, title, links, ocr_text, warnings, chrome_targets, controls, primary_content_text, primary_blocks = await self._render_page(record.browser, current_url=final_url)
        page = PageRecord(id=f"p_{int(record.page.id.removeprefix('p_')) + 1}", url=final_url, markdown=markdown)
        record.page = page
        record.last_activity_at = self._now()
        return self._result(record, page, title=title, links=links, warnings=warnings, consent_accepted=consent_accepted, chrome_targets=chrome_targets, controls=controls, ocr_text=ocr_text, primary_content_text=primary_content_text, primary_blocks=primary_blocks)

    async def _activate_control(self, session_id: str, page_id: str, control_id: str, *, kind: str) -> dict[str, Any]:
        record = await self.get(session_id)
        if record.page.id != page_id:
            raise ValueError("page is not current for this session")
        try:
            control = record.page.controls[control_id]
        except KeyError as error:
            raise KeyError(control_id) from error
        if control["kind"] != kind:
            raise ValueError(f"control is not a {kind}")
        await record.browser.expand_control(control["selector"])
        markdown, title, links, ocr_text, warnings, chrome_targets, controls, primary_content_text, primary_blocks = await self._render_page(record.browser, current_url=record.page.url)
        page = PageRecord(id=f"p_{int(record.page.id.removeprefix('p_')) + 1}", url=record.page.url, markdown=markdown)
        record.page = page
        record.last_activity_at = self._now()
        return self._result(record, page, title=title, links=links, warnings=warnings, consent_accepted=False, chrome_targets=chrome_targets, controls=controls, ocr_text=ocr_text, primary_content_text=primary_content_text, primary_blocks=primary_blocks)

    async def expand(self, session_id: str, page_id: str, control_id: str) -> dict[str, Any]:
        """Expand a currently exposed disclosure and rerender in the same context."""
        return await self._activate_control(session_id, page_id, control_id, kind="disclosure")

    async def select_tab(self, session_id: str, page_id: str, control_id: str) -> dict[str, Any]:
        """Activate a product/tab choice and rerender in the same context."""
        return await self._activate_control(session_id, page_id, control_id, kind="tab")

    async def get(self, session_id: str) -> SessionRecord:
        record = self._sessions.get(session_id)
        if record is None or self._now() - record.last_activity_at >= SESSION_TTL:
            if record is not None:
                await self.delete(session_id)
            raise SessionExpiredError(session_id)
        record.last_activity_at = self._now()
        return record

    async def ocr_samples(self, session_id: str, page_id: str) -> tuple[str, str]:
        record = await self.get(session_id)
        if record.page.id != page_id:
            raise ValueError("page is not current for this session")
        first, second = await record.browser.sampled_viewport_screenshots()
        return await self._ocr_reader(first), await self._ocr_reader(second)

    async def section_text(self, session_id: str, page_id: str, control_ids: list[str]) -> list[dict[str, str]]:
        """Return requested disclosure text directly from the rendered DOM."""
        record = await self.get(session_id)
        if record.page.id != page_id:
            raise ValueError("page is not current for this session")
        sections: list[dict[str, str]] = []
        for control_id in control_ids:
            try:
                control = record.page.controls[control_id]
            except KeyError as error:
                raise KeyError(control_id) from error
            if control["kind"] != "disclosure":
                raise ValueError("control is not a collapsed section")
            sections.append({
                "id": control_id,
                "label": control["label"],
                "markdown": await record.browser.disclosure_text(control["selector"]),
            })
        return sections

    async def controls(self, session_id: str, page_id: str, query: str) -> list[dict[str, Any]]:
        record = await self.get(session_id)
        if record.page.id != page_id:
            raise ValueError("page is not current for this session")
        return await record.browser.matching_controls(query)

    async def delete(self, session_id: str) -> None:
        record = self._sessions.pop(session_id, None)
        if record is not None:
            await record.browser.close()

    async def close_all(self) -> None:
        for session_id in list(self._sessions):
            await self.delete(session_id)
