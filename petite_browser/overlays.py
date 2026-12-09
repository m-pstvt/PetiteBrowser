"""Live overlay inspection and narrowly scoped dismissal for V3."""

import re

REACHABLE_SIZES = r"""(includeCovered) => {
    const result = [];
    for (const el of document.querySelectorAll('label,button,[role=radio]')) {
        const scope = el.closest('fieldset,aside,[role=complementary],form,section');
        const scopeLabel = scope?.getAttribute('aria-label') ||
            scope?.querySelector('legend,h2,h3')?.innerText || '';
        if (/\b(filters?|refine|facets?)\b/i.test(scopeLabel) ||
            el.closest('aside,[role=complementary]')) continue;
        const label = (el.getAttribute('aria-label') || el.innerText || '').trim().replace(/\s+/g, ' ');
        const name = label.replace(/^select size /i, '');
        const field = el.control || el;
        const hint = [field.getAttribute('name'), el.closest('fieldset')?.querySelector('legend')?.innerText,
            label, el.className].join(' ');
        const standardSize = /^(?:size )?(?:\d+(?:\.\d+)?|[XSLM]{1,4})(?:\s*\([\d–-]+\))?$/i.test(name);
        const volume = /^(?:(?:mini|regular|large|travel|full)[ -]*)?\(?\d+(?:\.\d+)?\s*(?:ml|cl|l)\)?$/i.test(name);
        if (!/\bsize\b/i.test(hint) || !(standardSize || volume)) continue;
        const r = el.getBoundingClientRect();
        if (!r.width || !r.height || !el.checkVisibility()) continue;
        const inView = r.top < innerHeight && r.bottom > 0 && r.left < innerWidth && r.right > 0;
        const clear = inView && el.contains(document.elementFromPoint(
            (Math.max(0,r.left)+Math.min(innerWidth,r.right))/2,
            (Math.max(0,r.top)+Math.min(innerHeight,r.bottom))/2));
        if (!clear && !includeCovered) continue;
        const flags = [el.className, el.getAttribute('aria-label'), field.className].join(' ');
        const stock = /will-restock|sold[ -]out|out[ -]of[ -]stock/i.test(flags) ? 'out of stock' :
            /\bin stock\b/i.test(flags) ? 'in stock' : 'stock unknown';
        result.push({name, stock, disabled:field.matches(':disabled,[aria-disabled=true]'),
            reach:clear ? '' : inView ? 'covered' : 'offscreen',
            selected: !!field.checked || field.matches('[aria-pressed=true],[aria-checked=true],[aria-selected=true]')});
    }
    return result;
}"""


def size_summary(rows):
    groups = {}
    for row in rows:
        status = ", ".join(filter(None, (row["stock"], row["reach"],
                           "disabled" if row["disabled"] else "",
                           "selected" if row["selected"] else "")))
        groups.setdefault(status, {})[row["name"]] = None
    return "\n".join(f"Sizes ({status}): {', '.join(list(names)[:20])}"
                     for status, names in groups.items())


PANEL_CANDIDATES = r"""
    const panelVisible = el => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && r.right > 0 && r.bottom > 0 &&
            r.left < innerWidth && r.top < innerHeight &&
            el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
    };
    const cookiePanel = el => {
        const text = (el.innerText || '').slice(0,8000);
        return /\bcookies?\b/i.test(text) &&
            /privacy|consent|preferences|settings|personalise|personalize|tracking|essential/i.test(text);
    };
    const panelCandidates = () => {
        const result = new Set([...document.querySelectorAll('dialog[open],[role=dialog],[aria-modal=true]')]
            .filter(panelVisible));
        const hints = new Set(document.querySelectorAll(
            '[id*="cookie" i],[class*="cookie" i],[id*="consent" i],[class*="consent" i],' +
            '[class*="modal" i],[class*="overlay" i],[class*="popup" i],[class*="dialog" i]'
        ));
        for (const heading of [...document.querySelectorAll('h1,h2,h3,[role=heading]')].slice(0,150)) {
            for (let el = heading.parentElement, depth = 0; el && depth < 6 && el !== document.body;
                 el = el.parentElement, depth++) {
                if (getComputedStyle(el).position === 'fixed') { hints.add(el); break; }
            }
        }
        for (const x of [.15,.5,.85]) for (const y of [.2,.3,.5,.7,.8,.95]) {
            for (let el = document.elementFromPoint(innerWidth*x,innerHeight*y);
                 el && el !== document.body; el = el.parentElement) hints.add(el);
        }
        const control = 'button,[role=button],input[type=button],input[type=submit]';
        for (const el of hints) {
            if (el === document.body || el === document.documentElement || !panelVisible(el) ||
                el.matches('nav,header,footer') || !el.querySelector(control)) continue;
            const style = getComputedStyle(el), r = el.getBoundingClientRect();
            const marker = String(el.className) + ' ' + el.id;
            const floats = style.position === 'fixed' ||
                (style.position === 'absolute' && /modal|cookie|consent|popup|overlay|dialog/i.test(marker));
            if (!floats || r.width < 140 || r.height < 36) continue;
            const hit = document.elementFromPoint(
                (Math.max(0,r.left)+Math.min(innerWidth,r.right))/2,
                (Math.max(0,r.top)+Math.min(innerHeight,r.bottom))/2);
            // Covered, non-semantic banners must still block part of the viewport.
            if (!el.contains(hit)) continue;
            if (![...result].some(panel => panel.contains(el) || el.contains(panel))) result.add(el);
        }
        return [...result];
    };
"""


OVERLAY_ACTION_PATTERN = r"o\d+-[a-f0-9]+-\d+"

SCAN = r"""(request) => {
    const state = globalThis[Symbol.for('petite.overlays')] ??=
        { ids: new WeakMap(), serial: 0,
          epoch: Array.from(crypto.getRandomValues(new Uint32Array(2)), n => n.toString(16)).join('') };
    const id = el => {
        if (!state.ids.has(el)) state.ids.set(el, ++state.serial);
        return state.ids.get(el);
    };
    const clean = text => (text || '').replace(/\s+/g, ' ').trim().slice(0, 100);
    const label = el => clean(el.getAttribute('aria-label') || el.innerText || el.title);
    const visible = el => el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) &&
        el.getBoundingClientRect().width > 0 && el.getBoundingClientRect().height > 0;
""" + PANEL_CANDIDATES + r"""
    const panels = panelCandidates();
    const rows = [];
    for (const panel of panels) {
        if (!visible(panel)) continue;
        const title = clean(panel.getAttribute('aria-label') ||
            (panel.getAttribute('aria-labelledby') || '').split(/\s+/)
                .map(key => document.getElementById(key)?.innerText || '').join(' ').trim() ||
            panel.querySelector('h1,h2,h3,[role=heading]')?.innerText) || 'Overlay';
        const controls = [];
        for (const el of panel.querySelectorAll('button,[role=button],a[href]')) {
            if (!visible(el)) continue;
            const name = label(el);
            if (!name) continue;
            const rect = el.getBoundingClientRect();
            const clear = el.contains(document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2));
            const close = el.matches('button:not([type=submit]),[role=button]:not(a)') &&
                !el.form && /^(close( (dialog|popup|modal))?|dismiss|[×✕])$/i.test(name);
            const actionable = clear && close && !el.matches(':disabled,[aria-disabled=true]');
            const clickable = clear && !el.matches(':disabled,[aria-disabled=true],[inert]') &&
                !el.closest('[inert],[aria-hidden=true]');
            const wasListed = state.ids.has(el);
            const handle = 'o' + id(panel) + '-' + state.epoch + '-' + id(el);
            if (request === handle && actionable) return el;
            if (request?.click === handle && wasListed && clickable) {
                state.ids.delete(el);
                return el;
            }
            controls.push({label:name, handle, clear, actionable, clickable});
        }
        rows.push({id:'o'+id(panel), title, controls, cookie:cookiePanel(panel)});
    }
    if (request) return null;
    return rows;
}"""


def summary(rows, *, detail=False):
    lines = []
    for row in rows:
        title = re.sub(r"[\[\]`]", "", row["title"])
        suffix = " · cookie consent unresolved" if row.get("cookie") else ""
        lines.append(f"- {title} [{row['id']}]{suffix}")
        if detail:
            for control in row["controls"][:20]:
                name = re.sub(r"[\[\]`]", "", control["label"])
                status = (f"close:{control['handle']}" if control["actionable"]
                          else (f"click:{control['handle']}" if control.get("clickable") else
                                "visible" if control["clear"] else "covered"))
                lines.append(f"  - {name} [{status}]")
    return "\n".join(lines) or "No visible overlays."
