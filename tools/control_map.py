"""Capture and classify webpage controls, or replay a saved capture."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re


CAPTURE = r"""() => {
    const ids = new WeakMap();
    const key = el => {
        if (!el) return null;
        if (!ids.has(el)) ids.set(el, 'e' + (++serial));
        return ids.get(el);
    };
    let serial = 0;
    const clean = text => (text || '').trim().replace(/\s+/g, ' ').slice(0, 140);
    const name = el => clean(
        (el.getAttribute('aria-labelledby') || '').split(/\s+/)
            .map(id => document.getElementById(id)?.innerText || '').join(' ').trim()
        || el.getAttribute('aria-label')
        || Array.from(el.labels || [], label => label.innerText).join(' ')
        || el.innerText || el.getAttribute('title') || el.getAttribute('placeholder')
        || el.querySelector('img[alt]')?.alt
    );
    const heading = 'h1,h2,h3,h4,h5,h6,[role=heading]';
    const landmark = 'header,footer,nav,aside,main,section,article,fieldset,form,[role=banner],[role=contentinfo],[role=navigation],[role=main],[role=search],[role=dialog],[role=region]';
    const groups = new Map();
    const selector = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],[role=tab],[role=checkbox],[role=radio],[role=combobox],[role=switch],[contenteditable=true]';
    const signature = el => [el.tagName, el.getAttribute('role'), el.classList[0] || ''].join('|');
    function repeated(el) {
        if (!el.parentElement || !el.querySelector('a[href]')) return false;
        if (!el.matches('article,li,[role=listitem],[data-asin],[data-product-id]') &&
            !el.querySelector(heading)) return false;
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
    const controls = Array.from(document.querySelectorAll(selector)).map(el => {
        const ancestors = [];
        const declared = (el.getAttribute('aria-controls') || '').split(/\s+/)
            .map(id => document.getElementById(id)).filter(Boolean);
        for (let parent = el.parentElement; parent; parent = parent.parentElement) {
            if (parent.matches(landmark)) {
                const kind = {banner:'header', contentinfo:'footer', navigation:'nav'}[parent.getAttribute('role')];
                ancestors.push(group(parent, kind || parent.tagName.toLowerCase()));
            }
            if (!parent.closest('header,footer,nav,[role=navigation]') && repeated(parent)) {
                const id = group(parent, 'card');
                groups.get(id).kind = 'card';
                groups.get(id).collection = group(parent.parentElement, 'collection');
                if (!ancestors.includes(id)) ancestors.push(id);
            }
        }
        const rect = el.getBoundingClientRect();
        const visible = !!rect.width && !!rect.height && el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true});
        return {
            id: key(el), label: name(el), tag: el.tagName.toLowerCase(),
            role: el.getAttribute('role'), type: el.getAttribute('type'),
            href: el.matches('a[href]') ? el.href : null,
            ancestors, form: el.form ? group(el.form, 'form') : null,
            targets: declared.map(target => group(target, 'panel')),
            expanded: el.getAttribute('aria-expanded'), disabled: el.matches(':disabled,[aria-disabled=true]'),
            checked: el.getAttribute('aria-checked') ?? (el.matches('[type=checkbox],[type=radio]') ? el.checked : null),
            selected: el.matches('select') ? Array.from(el.selectedOptions, option => clean(option.text)) : null,
            visible, in_viewport: visible && rect.left < innerWidth && rect.right > 0 && rect.top < innerHeight && rect.bottom > 0,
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
    for control in capture["controls"]:
        chain = [regions[key] for key in control["ancestors"]]
        card = next((region for region in chain if region["kind"] == "card"), None)
        chrome = next((region for region in chain if region["kind"] in {"header", "footer", "nav"}), None)
        owner = card or regions.get(control["form"]) or (chain[0] if chain else None)
        label = control["label"]
        context = " ".join([label] + [region["label"] for region in chain[:3]])
        category = "other"
        if card and control["href"] and re.search(r"\breviews?\b|customerReviews", label + " " + control["href"], re.I):
            category = "reviews"
        elif card and re.search(r"\b(size|colou?r|shape|variant)\b", context, re.I) and not control["href"]:
            category = "variant"
        elif chrome:
            category = "navigation"
        elif not card and re.search(r"\b(filters?|sort|refine|facets?)\b", context, re.I):
            category = "filter-sort"
        elif control["tag"] == "summary" or control["expanded"] is not None:
            category = "disclosure"
        elif control["href"]:
            category = "link"
        target = control["targets"] or None
        evidence = ["nearest semantic ancestor"] if owner else ["no semantic ancestor"]
        if card:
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
        result.append(dict(control, owner=owner["id"] if owner else None, category=category,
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
    parser.add_argument("--labels", type=Path, help="JSON array of independently judged controls")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.url:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1800}, device_scale_factor=1)
            page.goto(args.url, wait_until="domcontentloaded")
            page.screenshot(path=args.out / "viewport.png", animations="disabled")
            capture = page.evaluate(CAPTURE)
    else:
        capture = json.loads(args.replay.read_text(encoding="utf-8"))
    save(args.out / "evidence.json", capture)
    predictions = classify(capture)
    save(args.out / "classifications.json", predictions)
    regions = {region["id"]: region["label"] for region in capture["regions"]}
    for row in sorted(predictions, key=lambda row: (row["owner"] or "", row["id"])):
        if row["in_viewport"]:
            print(f"{row['id']}  {regions.get(row['owner'], 'Page')}  |  {row['label']}  |  {row['category']}  |  {row['target_source']}")
    if args.labels:
        report = score(predictions, json.loads(args.labels.read_text(encoding="utf-8")))
        save(args.out / "score.json", report)
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
