"""In-memory browser-session registry with inactivity expiry."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .browser import BrowserSession, Viewport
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
    links: dict[str, str] = field(default_factory=dict)


@dataclass
class SessionRecord:
    id: str
    browser: Any
    page: PageRecord
    last_activity_at: datetime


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

    async def create(self, *, url: str, viewport: Viewport | None = None) -> dict[str, Any]:
        browser = self._browser_factory(viewport=viewport) if viewport else self._browser_factory()
        try:
            await browser.open()
            final_url = await browser.navigate(url)
            consent_accepted = await browser.dismiss_cookie_consent()
            html = await browser.rendered_html()
            markdown = await self._markdown_converter(html)
            title = await browser.title()
            links = await browser.visible_links()
        except Exception:
            await browser.close()
            raise

        now = self._now()
        session_id = f"s_{secrets.token_urlsafe(9)}"
        page = PageRecord(id="p_1", url=final_url, markdown=markdown)
        outline = build_outline(title=title, markdown=markdown, links=links)
        page.links = {action["id"]: links[index]["href"] for index, action in enumerate(outline["actions"])}
        self._sessions[session_id] = SessionRecord(session_id, browser, page, now)
        return {
            "session_id": session_id,
            "page_id": page.id,
            "url": final_url,
            "expires_at": (now + SESSION_TTL).isoformat(),
            "warnings": [] if not consent_accepted else ["cookie_consent_accepted"],
            "markdown": markdown,
            **outline,
        }

    async def get(self, session_id: str) -> SessionRecord:
        record = self._sessions.get(session_id)
        if record is None or self._now() - record.last_activity_at >= SESSION_TTL:
            if record is not None:
                await self.delete(session_id)
            raise SessionExpiredError(session_id)
        record.last_activity_at = self._now()
        return record

    async def ocr_samples(self, session_id: str, page_id: str) -> tuple[str, str]:
        """Capture and OCR both deterministic viewport samples for the current page."""
        record = await self.get(session_id)
        if record.page.id != page_id:
            raise ValueError("page is not current for this session")
        first, second = await record.browser.sampled_viewport_screenshots()
        return await self._ocr_reader(first), await self._ocr_reader(second)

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
