"""Cookie-consent handling for rendered browser sessions."""

from __future__ import annotations

import re

from .overlays import PANEL_CANDIDATES


REJECT_COOKIE_CONTROL = r"""(step) => {
""" + PANEL_CANDIDATES + r"""
    const clean = text => (text || '').replace(/\s+/g, ' ').trim();
    const label = el => clean(el.getAttribute('aria-label') || el.innerText || el.value);
    const reachable = el => {
        if (!panelVisible(el) || el.matches(':disabled,[aria-disabled=true]')) return false;
        const r = el.getBoundingClientRect();
        return el.contains(document.elementFromPoint(
            (Math.max(0,r.left)+Math.min(innerWidth,r.right))/2,
            (Math.max(0,r.top)+Math.min(innerHeight,r.bottom))/2));
    };
    const panels = panelCandidates().filter(cookiePanel);
    if (step === 'present') return panels.length > 0;
    for (const panel of panels) {
        const controls = [...panel.querySelectorAll('button,[role=button],input[type=button],input[type=submit]')].filter(reachable);
        const reject = controls.find(el => /^(?:(?:reject|decline|refuse)(?: all| optional| non-essential| additional)?(?: cookies)?|(?:only )?(?:allow |accept |use )?(?:essential|necessary|strictly necessary) cookies only|(?:accept|allow|use) only (?:essential|necessary|strictly necessary)(?: cookies)?|(?:essential|necessary)(?: cookies)? only)$/i.test(label(el)));
        if (step === 'reject') {
            if (reject) return reject;
            continue;
        }
        const switches = [...panel.querySelectorAll('input[type=checkbox],[role=switch]')].filter(panelVisible);
        if (step === 'manage' && !switches.length) {
            const manage = controls.find(el => /^(?:(?:manage|customise|customize|change|adjust)\b.{0,45}(?:settings|preferences|cookies)|cookie settings|cookie preferences|privacy settings)$/i.test(label(el)));
            if (manage) return manage;
        }
        if (!switches.length) continue;
        const optional = [], unknownOn = [];
        for (const el of switches) {
            const description = clean([
                label(el), el.name, el.id, ...Array.from(el.labels || [], node => node.innerText),
                el.closest('tr')?.querySelector('td')?.innerText
            ].join(' '));
            const checked = el.getAttribute('aria-checked') === 'true' || el.checked === true;
            if (/\b(?:strictly necessary|always on|essential|required)\b/i.test(description) &&
                !/non[- ]essential/i.test(description)) continue;
            if (/perf(?:ormance)?|analytics|targeting|advertis|marketing|personalisation|personalization|functional|optional|non[- ]essential/i.test(description)) {
                optional.push({el, checked});
            } else if (checked) unknownOn.push(el);
        }
        if (unknownOn.length) continue;
        const checked = optional.filter(row => row.checked);
        if (step === 'toggle') {
            const target = checked.find(row => reachable(row.el));
            if (target) return target.el;
        }
        if (step === 'save' && optional.length && !checked.length) {
            const save = controls.find(el => /^(?:save(?: (?:my )?(?:cookie )?(?:settings|preferences|choices))?(?: and continue)?|confirm (?:my )?(?:choices|selection|preferences))$/i.test(label(el)));
            if (save) return save;
        }
    }
    return null;
}"""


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
