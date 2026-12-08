"""Bounded observation of the visible browser view after an action."""

import asyncio
import re
from collections import Counter
from contextlib import asynccontextmanager
from time import monotonic

from playwright.async_api import Error as PlaywrightError


LOAD_EVIDENCE = r"""() => {
    const main = document.querySelector('main,[role=main]') || document.body;
    const visible = el => el.getClientRects().length &&
        el.checkVisibility({checkVisibilityCSS:true}) &&
        !el.closest('header,footer,nav,[aria-hidden=true],dialog,[role=dialog]');
    const links = new Set([...main.querySelectorAll('a[href]')].filter(visible)
        .map(a => a.href.split('#')[0]));
    return {links: links.size, text: (main.innerText || '').slice(0, 12000),
        busy: [main, ...main.querySelectorAll('[aria-busy=true],[role=progressbar]')]
            .some(el => el.matches('[aria-busy=true],[role=progressbar]') && visible(el))};
}"""


def incomplete_reason(before, after):
    if after["busy"]:
        return "A loading indicator is still visible."
    count = re.search(
        r"\bshowing\s+([\d,]+)(?:\s*[-–]\s*([\d,]+))?\s+of\s+[\d,]+\s+(?:items|results)\b",
        after["text"], re.I,
    )
    if count and int((count[2] or count[1]).replace(",", "")) > 0:
        if before["links"] >= 8 and after["links"] * 4 <= before["links"]:
            return "The page reports results, but most content links disappeared."
    return None


VIEW = r"""() => {
    const visible = el => {
        const r = el.getBoundingClientRect();
        return r.width && r.height && r.bottom > 0 && r.top < innerHeight &&
            r.right > 0 && r.left < innerWidth && el.checkVisibility({checkVisibilityCSS:true}) &&
            !el.closest('[aria-hidden=true]');
    };
    const clean = text => (text || '').replace(/\s+/g, ' ').trim().slice(0, 240);
    const lines = [];
    for (const el of document.querySelectorAll('h1,h2,h3,p,li,tr,main div,article a[href],main a[href],label,input,select,textarea,[contenteditable=true],[role=status],[role=alert],dialog[open],[role=dialog],[aria-live]')) {
        if (!visible(el) || el.closest('header,footer,nav')) continue;
        if (el.matches('div:not([role]):not([aria-live])') && el.children.length) continue;
        // Field labels are evidence; input values may contain private data.
        const field = el.matches('input,select,textarea,[contenteditable=true]');
        const text = field ? el.getAttribute('aria-label') ||
            Array.from(el.labels || [], label => label.innerText).join(' ') ||
            el.getAttribute('placeholder') : el.innerText;
        const line = clean(text);
        if (line && !lines.includes(line)) lines.push(line);
        if (lines.length >= 120) break;
    }
    return {lines, busy: [...document.querySelectorAll('[aria-busy=true],[role=progressbar]')].some(visible)};
}"""


class ActionObserver:
    def __init__(self, page):
        self.page = page
        self.url = page.url
        self.before = []
        self.activity = asyncio.Event()
        self.pending = set()

    def started(self, request):
        if request.resource_type in {"document", "fetch", "xhr"}:
            self.pending.add(request)

    def finished(self, request):
        if request in self.pending:
            self.pending.discard(request)
            self.activity.set()

    async def wait(self, *, timeout=4.0):
        deadline = monotonic() + timeout
        previous = None
        stable_since = monotonic()
        latest = self.before
        while True:
            self.activity.clear()
            try:
                view = await self.page.evaluate(VIEW)
                latest = view["lines"]
                if latest != previous:
                    previous = latest
                    stable_since = monotonic()
                if latest != self.before and not view["busy"] and not self.pending and monotonic() - stable_since >= .3:
                    break
            except PlaywrightError:
                if self.page.is_closed():
                    raise
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(self.activity.wait(), min(.15, remaining))
            except asyncio.TimeoutError:
                pass
        added = list((Counter(latest) - Counter(self.before)).elements())
        removed = list((Counter(self.before) - Counter(latest)).elements())
        return latest != self.before or self.page.url != self.url, added, removed


@asynccontextmanager
async def observe_action(page):
    observer = ActionObserver(page)
    observer.before = (await page.evaluate(VIEW))["lines"]
    listeners = (("request", observer.started), ("requestfinished", observer.finished),
                 ("requestfailed", observer.finished))
    for event, callback in listeners:
        page.on(event, callback)
    try:
        yield observer
    finally:
        for event, callback in listeners:
            page.remove_listener(event, callback)
