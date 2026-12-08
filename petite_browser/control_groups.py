"""Discovery and targeting of controls that refine a results collection."""

ACTION_PATTERN = r"[skdpga][a-f0-9]+-\d+-\d+"

# Product cards can mount after the surrounding collection shell settles.
# Compare a bounded list of visible product destinations across Apply.
PRODUCT_DESTINATIONS = r"""() => [...new Set(Array.from(
    document.querySelectorAll('a[href*="/products/"]')
).filter(link => !link.closest('header,nav,footer,[role=navigation]') &&
    link.getBoundingClientRect().width && link.checkVisibility({checkVisibilityCSS:true}))
 .map(link => {
    try { return new URL(link.href).pathname; }
    catch { return (link.getAttribute('href') || '').split(/[?#]/, 1)[0]; }
 }))].slice(0, 12)"""

FILTERS = r"""(request) => {
    const identity = globalThis[Symbol.for('petite.filter-controls')] ??=
        {ids:new WeakMap(), serial:0, epoch:crypto.getRandomValues(new Uint32Array(1))[0].toString(16)};
    const id = el => {
        if (!identity.ids.has(el)) identity.ids.set(el, ++identity.serial);
        return identity.ids.get(el);
    };
    const controls = [];
    const panels = identity.panels ??= new WeakSet();
    const seen = new Set();
    const clean = text => (text || '').replace(/\s+/g, ' ').trim().slice(0, 90);
    const reachableAtCenter = el => {
        const r = el.getBoundingClientRect();
        return r.width && r.height && el.checkVisibility() &&
            el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
    };
    const targets = Array.from(document.querySelectorAll('a[href],button,select,input,label,[role=button],[role=checkbox],[role=combobox]'));
    const sortField = el => /(?:^|[_-])sort(?:$|[_-])/i.test((el.control || el).name || '');
    const priority = el => Number(sortField(el) || /^apply filters?$/i.test(clean(el.textContent)));
    targets.sort((a,b) => priority(b) - priority(a));
    for (const el of targets) {
        const field = el.control || el;
        const toggle = field.matches('input[type=checkbox],input[type=radio],[role=checkbox]');
        if (el.matches('label') && !toggle) continue;
        if (el.matches('input[type=checkbox],input[type=radio]') &&
            Array.from(el.labels || []).some(reachableAtCenter)) continue;
        if (controls.length === 40) break;
        if (el.closest('footer,article,[data-asin]:not([data-asin=""])')) continue;
        const box = el.getBoundingClientRect();
        if (!box.width || !box.height || !el.checkVisibility({checkVisibilityCSS:true}) ||
            el.closest('[aria-hidden=true]')) continue;
        const label = clean(el.getAttribute('aria-label')) ||
            clean(Array.from(el.labels || [], item => clean(item.innerText) || item.textContent).join(' ')) ||
            clean(el.tagName === 'SELECT' ? el.name : el.innerText) ||
            (el.control ? clean(el.textContent) : '');
        if (!label) continue;
        const scope = el.closest('fieldset,aside,[role=complementary],form,section');
        const heading = clean(scope?.getAttribute('aria-label') ||
            scope?.querySelector('legend,h2,h3')?.innerText);
        const explicit = /^(?:filters?(?:\b|:)|sort(?:\b|:)|refine\b|apply the filter\b)/i.test(label);
        const dialog = el.closest('dialog,[role=dialog]');
        if (el.closest('nav,[role=navigation]') && !/^apply the filter\b/i.test(label)) continue;
        const region = (() => {
            for (let node = el.parentElement; node; node = node.parentElement)
                if (panels.has(node)) return node;
            return null;
        })();
        const regional = !!region;
        if (dialog && !regional && !/\b(filters?|refine|facets?)\b/i.test(dialog.getAttribute('aria-label') || '')) continue;
        const facet = regional || /\b(filters?|refine|facets?)\b/i.test(heading);
        const apply = regional && /^apply filters?$/i.test(label) && el.matches('button[type=button]');
        if (!explicit && !apply && !(facet && (toggle || el.matches('select,[role=combobox],a[href]')))) continue;
        const href = el.matches('a[href]') && /^https?:/.test(el.href) &&
            new URL(el.href).origin === location.origin ? el.href : null;
        const selected = el.tagName === 'SELECT'
            ? clean(Array.from(el.selectedOptions, option => option.text).join(', '))
            : field.getAttribute('aria-checked') === 'true' || field.checked ? 'selected' : '';
        const inView = box.top < innerHeight && box.bottom > 0 && box.left < innerWidth && box.right > 0;
        const hit = inView && document.elementFromPoint(
            (Math.max(0, box.left) + Math.min(innerWidth, box.right)) / 2,
            (Math.max(0, box.top) + Math.min(innerHeight, box.bottom)) / 2);
        const group = facet && !explicit ? heading : '';
        const reachable = hit && (el.contains(hit) || Array.from(el.labels || []).some(item => item.contains(hit)));
        const key = JSON.stringify([group, label, href, selected, !!reachable, regional]);
        if (seen.has(key)) continue;
        seen.add(key);
        const disabled = field.matches(':disabled,[aria-disabled=true]');
        const regionalForms = apply ? region.querySelectorAll('form') : [];
        const form = field.form || el.closest('form') || (regionalForms.length === 1 ? regionalForms[0] : null);
        const canAct = reachable && !disabled && (!form || form.method === 'get');
        const options = [];
        if (canAct && apply && form?.method === 'get') {
            const handle = 'a' + identity.epoch + '-' + id(el) + '-0';
            if (handle === request) return el;
            options.push({label:'Apply',handle});
        }
        if (canAct && el.matches('select:not([multiple])')) {
            for (const option of Array.from(el.options).slice(0, 16)) {
                if (option.matches(':disabled') || !option.value || option.selected) continue;
                const handle = 's' + identity.epoch + '-' + id(el) + '-' + id(option);
                if (handle === request) return option;
                options.push({label: clean(option.text), handle});
            }
        }
        if (canAct && toggle && !(field.type === 'radio' && field.checked)) {
            const checked = field.getAttribute('aria-checked') ?? String(!!field.checked);
            if (checked === 'true' || checked === 'false') {
                const handle = 'k' + identity.epoch + '-' + id(el) + '-' + (checked === 'true' ? 1 : 0);
                if (handle === request) return el;
                options.push({label: field.type === 'radio' ? 'Select' : checked === 'true' ? 'Uncheck' : 'Check', handle});
            }
        }
        const popup = document.getElementById(el.getAttribute('aria-controls') || '');
        if (canAct && popup?.matches('[role=listbox]') &&
            el.matches('[role=combobox],button[type=button],button:not([type]):not(form button)')) {
            if (el.getAttribute('aria-expanded') === 'false') {
                const handle = 'd' + identity.epoch + '-' + id(el) + '-' + id(popup);
                if (handle === request) return el;
                options.push({label:'Open choices',handle});
            } else if (el.getAttribute('aria-expanded') === 'true') {
                for (const option of Array.from(popup.querySelectorAll('[role=option]')).slice(0,16)) {
                    if (!reachableAtCenter(option) || option.matches('[aria-disabled=true],[aria-selected=true],a,button') ||
                        option.querySelector('a,button,input')) continue;
                    const handle = 'p' + identity.epoch + '-' + id(el) + '-' + id(option);
                    if (handle === request) return option;
                    options.push({label:clean(option.innerText),handle});
                }
            }
        }
        const expandable = popup && !popup.matches('[role=listbox]') &&
            el.getAttribute('aria-expanded') === 'false';
        if (canAct && (!popup || expandable) && /^(?:filters?|sort by|sort|refine)(?:\s*[:(].*)?$/i.test(label) &&
            el.matches('button[type=button],button:not([type]):not(form button)') &&
            el.getAttribute('aria-expanded') !== 'true') {
            const handle = 'g' + identity.epoch + '-' + id(el) + '-0';
            if (handle === request) return el;
            options.push({label:'Open controls',handle});
        }
        controls.push({group, label, href, selected, reach: !inView ? 'offscreen' :
            reachable ? '' : 'covered', disabled, options});
    }
    return request ? null : controls;
}"""

# Compare visible control regions across a user-requested click. The drawer
# need not declare a site-specific target attribute.
REGIONS = r"""(mark) => {
    const key = Symbol.for('petite.filter-controls');
    const state = globalThis[key];
    if (!state) return 0;
    const visible = el => {
        const r = el.getBoundingClientRect();
        return r.width && r.height && r.bottom > 0 && r.top < innerHeight &&
            r.right > 0 && r.left < innerWidth && el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) &&
            el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
    };
    const candidates = new Set();
    for (const dialog of document.querySelectorAll('dialog[open]')) {
        const box = dialog.getBoundingClientRect();
        if (box.width && box.height && box.right > 0 && box.left < innerWidth &&
            box.bottom > 0 && box.top < innerHeight && dialog.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) &&
            dialog.querySelector('input[type=radio],input[type=checkbox],select,[role=option]'))
            candidates.add(dialog);
    }
    for (const field of document.querySelectorAll('input[type=radio],input[type=checkbox],select,[role=option]')) {
        if (!visible(field) && !Array.from(field.labels || []).some(visible)) continue;
        for (let el = field.parentElement; el && el !== document.body; el = el.parentElement) {
            if (el.matches('dialog,[role=dialog],aside,[role=complementary]') ||
                getComputedStyle(el).position === 'fixed') {
                candidates.add(el);
                break;
            }
        }
    }
    if (!mark) {
        state.previousRegions = candidates;
        return 0;
    }
    const added = [...candidates].filter(el => !state.previousRegions?.has(el));
    if (added.length === 1) state.panels.add(added[0]);
    return added.length === 1 ? 1 : 0;
}"""


async def filter_controls(session):
    page = getattr(session.browser, "page", None)
    return await page.evaluate(FILTERS) if page is not None else []


def filter_summary(rows, link_handle):
    lines = ["Filters & sort"]
    for row in rows:
        label = row["label"].replace("[", "").replace("]", "")
        group = row["group"].replace("[", "").replace("]", "")
        state = ", ".join(filter(None, (row["selected"].replace("[", "").replace("]", ""), row["reach"],
                                       "disabled" if row["disabled"] else "")))
        handle = f" [{link_handle(row['href'], label)}]" if row["href"] and not row["disabled"] else ""
        lines.append(f"- {group + ': ' if group else ''}{label}{handle}" + (f" · {state}" if state else ""))
        if row["options"]:
            lines.append("  " + " · ".join(f"{option['label'].replace('[', '').replace(']', '')} [{option['handle']}]"
                                         for option in row["options"]))
    return "\n".join(lines) + "\n" if rows else "No filters or sort controls detected.\n"
