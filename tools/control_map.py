"""Capture and classify webpage controls, or replay a saved capture."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re


CAPTURE = r"""() => {
    const identity = globalThis[Symbol.for('petite.control-map.identity')] ??=
        {ids: new WeakMap(), serial: 0};
    const {ids} = identity;
    const key = el => {
        if (!el) return null;
        if (!ids.has(el)) ids.set(el, 'e' + (++identity.serial));
        return ids.get(el);
    };
    const parentOf = el => el.assignedSlot || el.parentElement || el.getRootNode().host || null;
    const contains = (owner, el) => {
        for (; el; el = parentOf(el)) if (el === owner) return true;
        return false;
    };
    function* elements(root) {
        for (const el of root.querySelectorAll('*')) {
            yield el;
            if (el.shadowRoot) yield* elements(el.shadowRoot);
        }
    }
    const clean = text => (text || '').trim().replace(/\s+/g, ' ').slice(0, 140);
    const name = el => clean(
        (el.getAttribute('aria-labelledby') || '').split(/\s+/)
            .map(id => document.getElementById(id)?.innerText || '').join(' ').trim()
        || el.getAttribute('aria-label')
        || Array.from(el.labels || [], label => label.innerText).join(' ')
        || el.innerText || el.getAttribute('title') || el.getAttribute('placeholder')
        || el.querySelector('img[alt]')?.alt
        || Array.from(el.querySelectorAll('slot'), slot =>
            slot.assignedNodes({flatten:true}).map(node => node.textContent).join(' ')).join(' ')
    );
    const heading = 'h1,h2,h3,h4,h5,h6,[role=heading]';
    const landmark = 'header,footer,nav,aside,main,section,article,fieldset,form,[role=banner],[role=contentinfo],[role=navigation],[role=main],[role=search],[role=dialog],[role=region]';
    const groups = new Map();
    function overlayOf(el) {
        for (let node = el; node; node = parentOf(node)) {
            if (node.matches('dialog[open],[role=dialog],[aria-modal=true]')) return node;
            if (getComputedStyle(node).position !== 'fixed') continue;
            if (node.querySelector(heading) && node.querySelector('button,a[href]')) return node;
        }
        return null;
    }
    const selector = 'a[href],button,input:not([type=hidden]),select,textarea,summary,label,[role=button],[role=link],[role=tab],[role=checkbox],[role=radio],[role=combobox],[role=switch],[contenteditable=true]';
    const customTab = el => el.localName.includes('-') && el.localName.endsWith('-tab') &&
        el.shadowRoot && !el.shadowRoot.querySelector(selector);
    const product = '[data-asin]:not([data-asin=""]),[data-product-id],[itemtype$="/Product"]';
    const signature = el => [el.tagName, el.getAttribute('role'), el.classList[0] || ''].join('|');
    function repeated(el) {
        if (!el.parentElement || !el.querySelector('a[href]')) return false;
        if (el.matches(product)) return true;
        if (el.closest(product) || el.closest('aside,[role=complementary]')) return false;
        if (!el.querySelector(heading)) return false;
        return Array.from(el.parentElement.children).filter(peer => signature(peer) === signature(el)).length >= 2;
    }
    function group(el, kind) {
        const id = key(el);
        if (!groups.has(id)) groups.set(id, {
            id, kind, label: clean(el.getAttribute('aria-label') ||
                el.querySelector(heading + ',legend')?.innerText || el.tagName.toLowerCase())
        });
        return id;
    }
    const controls = Array.from(elements(document)).filter(el => el.matches(selector) || customTab(el)).filter(el =>
        el.tagName !== 'LABEL' || el.control?.matches('[type=radio],[type=checkbox]')
    ).map(el => {
        const ancestors = [];
        const overlay = overlayOf(el);
        if (overlay) {
            const id = group(overlay, 'dialog');
            groups.get(id).kind = 'dialog';
            ancestors.push(id);
        }
        const declared = (el.getAttribute('aria-controls') || '').split(/\s+/)
            .map(id => document.getElementById(id)).filter(Boolean);
        for (let parent = parentOf(el); parent; parent = parentOf(parent)) {
            if (parent.matches(landmark)) {
                const kind = {banner:'header', contentinfo:'footer', navigation:'nav'}[parent.getAttribute('role')];
                const id = group(parent, kind || parent.tagName.toLowerCase());
                if (!ancestors.includes(id)) ancestors.push(id);
            }
            if (!parent.closest('header,footer,nav,[role=navigation]') && repeated(parent)) {
                const id = group(parent, 'card');
                groups.get(id).kind = 'card';
                groups.get(id).collection = group(parent.parentElement, 'collection');
                if (!ancestors.includes(id)) ancestors.push(id);
            }
        }
        const rect = el.getBoundingClientRect();
        const backing = el.tagName === 'LABEL' ? el.control : null;
        const visible = !!rect.width && !!rect.height && el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true});
        const left = Math.max(0, rect.left), right = Math.min(innerWidth, rect.right);
        const top = Math.max(0, rect.top), bottom = Math.min(innerHeight, rect.bottom);
        const inViewport = visible && left < right && top < bottom;
        const hits = inViewport ? [[.5,.5],[.2,.5],[.8,.5],[.5,.2],[.5,.8]].map(([fx,fy]) => {
            const x = left + fx * (right-left), y = top + fy * (bottom-top);
            let hit = document.elementFromPoint(x,y);
            while (hit?.shadowRoot) {
                const inner = hit.shadowRoot.elementFromPoint(x,y);
                if (!inner || inner === hit || !contains(hit,inner)) break;
                hit = inner;
            }
            return hit;
        }) : [];
        const reachable = hits.filter(hit => hit && (contains(el,hit) ||
            Array.from(el.labels || []).some(label => label.contains(hit)))).length;
        const blockers = hits.filter(hit => hit && !contains(el,hit))
            .map(overlayOf).filter(panel => panel && !contains(panel,el));
        const blocker = blockers[0];
        return {
            id: key(el), label: name(el), tag: el.tagName.toLowerCase(),
            role: el.getAttribute('role') || (customTab(el) ? 'tab' : null), type: el.getAttribute('type'),
            option_hint: clean([el.className, el.getAttribute('name'),
                el.control?.name, el.closest('fieldset')?.querySelector('legend')?.innerText,
                el.getAttribute('data-option-name')].filter(Boolean).join(' ')),
            href: el.matches('a[href]') ? el.href : null,
            ancestors, form: el.form ? group(el.form, 'form') : null,
            targets: declared.map(target => group(target, 'panel')),
            expanded: el.getAttribute('aria-expanded'),
            disabled: el.matches(':disabled,[aria-disabled=true]') || !!backing?.matches(':disabled,[aria-disabled=true]'),
            backing_id: key(backing),
            checked: el.getAttribute('aria-checked') ?? (backing ? backing.checked :
                el.matches('[type=checkbox],[type=radio]') ? el.checked : null),
            availability_evidence: clean([el.className, el.getAttribute('aria-label'),
                backing?.getAttribute('aria-label')].filter(Boolean).join(' ')).match(
                    /will-restock|sold[ -]out|out[ -]of[ -]stock|\bin stock\b/i)?.[0] || null,
            selected: el.matches('select') ? Array.from(el.selectedOptions, option => clean(option.text)) : null,
            visible, in_viewport: inViewport,
            hit_test: !inViewport ? 'outside' : reachable === 0 ? 'covered' :
                reachable === hits.length ? 'clear' : 'partial',
            blocking_dialog: blocker && !blocker.contains(el) ? group(blocker, 'dialog') : null,
            unidentified_blocker: inViewport && reachable === 0 && !blocker,
            bounds: {x: rect.x, y: rect.y, width: rect.width, height: rect.height}
        };
    });
    return {url: location.href, viewport: {width: innerWidth, height: innerHeight},
            controls, regions: Array.from(groups.values())};
}"""


def classify(capture):
    regions = {region["id"]: region for region in capture["regions"]}
    collections = {region["collection"] for region in regions.values() if region.get("collection")}
    result = []
    represented = {row.get("backing_id") for row in capture["controls"]
                   if row.get("backing_id") and row["visible"]}
    for control in capture["controls"]:
        if control["id"] in represented:
            continue
        chain = [regions[key] for key in control["ancestors"]]
        card = next((region for region in chain if region["kind"] == "card"), None)
        chrome = next((region for region in chain if region["kind"] in {"header", "footer", "nav"}), None)
        dialog = next((region for region in chain if region["kind"] == "dialog"), None)
        owner = dialog or card or regions.get(control["form"]) or (chain[0] if chain else None)
        label = control["label"]
        context = " ".join([label] + [region["label"] for region in chain[:3]])
        category = "other"
        grid_action = re.match(r"^(?:filters?|sort(?: by)?|refine|apply the filter)\b", label, re.I)
        if grid_action and not chrome:
            category = "filter-sort"
            if card and not dialog:
                owner = next((region for region in chain
                              if region["kind"] in {"main", "aside", "section"}), None)
                card = None
        elif card and control["href"] and re.search(r"\breviews?\b|customerReviews", label + " " + control["href"], re.I):
            category = "reviews"
        elif (control["tag"] == "summary" or control["expanded"] is not None
              or (card and re.fullmatch(r"quick add|see options", label, re.I))):
            category = "disclosure"
        elif (not dialog and not control["href"] and not re.search(r"\bsize guide\b", label, re.I) and
              ((card and re.search(r"\b(size|colou?r|shape|variant)\b", label, re.I))
               or re.search(r"\b(swatch|colou?r|variant|size)\b", control.get("option_hint", ""), re.I))):
            category = "variant"
        elif chrome:
            category = "navigation"
        elif control["role"] == "tab":
            category = "tab"
        elif not card and re.search(r"\b(filters?|sort|refine|facets?)\b", context, re.I):
            category = "filter-sort"
        elif control["href"]:
            category = "link"
        target = control["targets"] or None
        evidence = ["nearest semantic ancestor"] if owner else ["no semantic ancestor"]
        if dialog:
            evidence = ["contained in an overlay"]
        elif card:
            evidence = ["contained in a repeated card"]
        elif owner and owner["id"] == control["form"]:
            evidence = ["browser form ownership"]
        target_source = "declared" if target else "unknown"
        if target:
            evidence.append("aria-controls")
        elif control["href"]:
            target, target_source = control["href"], "link"
        elif category == "filter-sort" and len(collections) == 1:
            target, target_source = sorted(collections), "inferred"
            evidence.append("filter or sort wording and a single repeated collection")
        stock_signal = control.get("availability_evidence")
        availability = "unknown"
        if category == "variant" and stock_signal:
            availability = "in_stock" if stock_signal.lower() == "in stock" else "out_of_stock"
        result.append(dict(control, owner=owner["id"] if owner else None, category=category,
                           availability=availability,
                           target=target, target_source=target_source, evidence=evidence))
    return result


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def score(predictions, labels):
    by_id = {row["id"]: row for row in predictions}
    totals = Counter()
    for label in labels:
        predicted = by_id.get(label.get("id"))
        if predicted is None:
            totals["missed_controls"] += 1
            continue
        for field in ("owner", "category", "target"):
            if field in label:
                totals[f"{field}_judged"] += 1
                totals[f"{field}_correct"] += predicted[field] == label[field]
    return {
        "missed_controls": totals["missed_controls"],
        **{field: {"correct": totals[f"{field}_correct"], "judged": totals[f"{field}_judged"],
                   "accuracy": totals[f"{field}_correct"] / totals[f"{field}_judged"] if totals[f"{field}_judged"] else None}
           for field in ("owner", "category", "target")},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--url")
    source.add_argument("--replay", type=Path, help="Path to a saved evidence.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--manual", action="store_true",
                        help="Open Chromium visibly and wait for you to clear overlays before capture")
    parser.add_argument("--labels", type=Path, help="JSON array of independently judged controls")
    args = parser.parse_args()
    if args.manual and not args.url:
        parser.error("--manual requires --url")
    args.out.mkdir(parents=True, exist_ok=True)
    if args.url:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=not args.manual)
            page = browser.new_page(viewport={"width": 1440, "height": 1800}, device_scale_factor=1)
            page.goto(args.url, wait_until="domcontentloaded")
            if args.manual:
                input("Prepare the page in Chromium, then press Enter to capture: ")
            for _ in range(3):
                before = page.evaluate(CAPTURE)
                screenshot = page.screenshot(animations="disabled")
                capture = page.evaluate(CAPTURE)
                if before == capture:
                    break
            capture["screenshot_alignment"] = "matched" if before == capture else "unstable"
            (args.out / "viewport.png").write_bytes(screenshot)
    else:
        capture = json.loads(args.replay.read_text(encoding="utf-8"))
    save(args.out / "evidence.json", capture)
    predictions = classify(capture)
    save(args.out / "classifications.json", predictions)
    regions = {region["id"]: region["label"] for region in capture["regions"]}
    overlays = {region["id"] for region in capture["regions"] if region["kind"] == "dialog"}
    for row in sorted(predictions, key=lambda row: (row["owner"] not in overlays, row["owner"] or "", row["id"])):
        if row["in_viewport"]:
            state = row.get("hit_test", "unchecked")
            if row.get("blocking_dialog"):
                state += f" by {regions[row['blocking_dialog']]}"
            elif row.get("unidentified_blocker"):
                state += " (blocker unidentified)"
            print(f"{row['id']}  {regions.get(row['owner'], 'Page')}  |  {row['label']}  |  {row['category']}  |  {row['target_source']}  |  {state}")
    if args.labels:
        report = score(predictions, json.loads(args.labels.read_text(encoding="utf-8")))
        save(args.out / "score.json", report)
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
