"""Cookie-consent handling for rendered browser sessions."""

from __future__ import annotations

import re


ACCEPT_COOKIES_SCRIPT = r"""
(() => {
  const normalise = (value) => (value || "").replace(/\s+/g, " ").trim().toLowerCase();
  const controls = [...document.querySelectorAll('button, [role="button"], input[type="button"], input[type="submit"]')];
  const target = controls.find((element) => {
    const label = normalise(element.innerText || element.value || element.getAttribute("aria-label"));
    const style = getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    if (style.display === "none" || style.visibility === "hidden" || rect.width === 0 || rect.height === 0) return false;
    const container = element.closest('[role="dialog"], [aria-modal="true"], [id*="cookie" i], [class*="cookie" i], [id*="consent" i], [class*="consent" i]');
    const context = normalise(container ? container.innerText : "");
    return /^(accept( all| additional)? cookies|allow all cookies|agree and close)$/.test(label) && (!container || /cookie|consent|privacy/.test(context));
  });
  if (!target) return { clicked: false, reason: "no-clear-cookie-accept-control" };
  target.click();
  return { clicked: true };
})()
""".strip()


_BANNER_MARKERS = re.compile(
    r"\b(cookies? on (this|the) .*website|we use cookies|cookie preferences|cookie settings|privacy preferences|consent preferences|accept (all|additional) cookies|reject (all |additional )?cookies|manage (cookie )?preferences|allow all cookies)",
    re.IGNORECASE,
)


def remove_opening_cookie_banner(markdown: str, *, scan_lines: int = 24) -> tuple[str, bool]:
    """Remove obvious cookie-banner lines near the start of diagnostic Markdown only."""
    kept: list[str] = []
    removed = False
    for index, line in enumerate(markdown.splitlines()):
        if index < scan_lines and _BANNER_MARKERS.search(line):
            removed = True
            continue
        kept.append(line)
    cleaned = re.sub(r"\A\n+", "", "\n".join(kept))
    return re.sub(r"\n{4,}", "\n\n\n", cleaned), removed
