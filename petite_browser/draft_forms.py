"""Inspect and edit supported native fields without invoking submission."""

import re


FORM_ID = re.compile(r"f[0-9a-f]{12}-\d+")
BUTTON_ID = re.compile(r"j[0-9a-f]{12}-\d+")

FORMS = r"""({formId, values, verify, buttonId, approval, actionId} = {}) => {
    const key = Symbol.for('petite.draft-forms');
    const state = globalThis[key] ??= {
        ids: new WeakMap(), serial: 0,
        epoch: Array.from(crypto.getRandomValues(new Uint8Array(6)), x => x.toString(16).padStart(2, '0')).join('')
    };
    const id = (el, prefix) => {
        if (!state.ids.has(el)) state.ids.set(el, ++state.serial);
        return prefix + state.epoch + '-' + state.ids.get(el);
    };
    const clean = text => (text || '').replace(/\s+/g, ' ').trim().slice(0, 120);
    const labelled = el => clean((el.getAttribute('aria-labelledby') || '').split(/\s+/)
        .map(key => key && document.getElementById(key)?.innerText).filter(Boolean).join(' '));
    const visible = el => el.isConnected && el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})
        && !el.closest('[inert],[aria-hidden=true]') && !!el.getClientRects().length;
    const allowed = new Set(['text','email','tel','url','number','date','textarea','select-one','checkbox','radio']);
    const type = el => el.tagName === 'TEXTAREA' ? 'textarea' : el.type;
    const fields = form => Array.from(form.elements).filter(el =>
        /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName) && allowed.has(type(el)) &&
        !el.matches(':disabled,[readonly],[aria-disabled=true]') && visible(el) &&
        !/^(?:.*\s)?(?:current-password|new-password|one-time-code|cc-\S+|webauthn)(?:\s|$)/i.test(el.autocomplete || ''));
    const forms = Array.from(document.forms).filter(form => !form.closest('[role=search]') &&
        !form.querySelector('input[type=search],input[type=password]') && fields(form).length);
    const buttonSelector = 'button,input[type=button],input[type=submit],input[type=reset],input[type=image]';
    const usable = el => visible(el) && !el.matches(':disabled,[aria-disabled=true]');
    const uncovered = el => {
        const r = el.getBoundingClientRect();
        if (r.bottom <= 0 || r.top >= innerHeight || r.right <= 0 || r.left >= innerWidth) return false;
        return el.contains(document.elementFromPoint(
            (Math.max(0,r.left)+Math.min(innerWidth,r.right))/2,
            (Math.max(0,r.top)+Math.min(innerHeight,r.bottom))/2));
    };
    if (actionId) {
        for (const form of forms) for (const el of Array.from(form.elements)) {
            if (!el.matches(buttonSelector) || !usable(el) || !uncovered(el) ||
                !state.ids.has(el) || id(el, 'j') !== actionId) continue;
            state.ids.delete(el);
            return el;
        }
        return null;
    }
    const formLabel = form => labelled(form) || clean(form.getAttribute('aria-label') ||
        form.querySelector('legend,h1,h2,h3')?.innerText) || 'Form';
    const fieldLabel = el => labelled(el) || clean(el.getAttribute('aria-label') ||
        Array.from(el.labels || [], label => {
            const copy = label.cloneNode(true);
            copy.querySelectorAll('input,select,textarea,button').forEach(child => child.remove());
            return copy.textContent;
        }).join(' ') || el.placeholder || el.name) || 'Unlabelled field';
    if (!formId) return forms.slice(0, 10).map(form => ({id:id(form, 'f'), label:formLabel(form)}));
    const form = forms.find(form => id(form, 'f') === formId);
    if (!form) return null;
    const active = el => {
        const modals = [...document.querySelectorAll(':modal')];
        return !modals.length || modals.at(-1).contains(el);
    };
    const buttons = Array.from(form.elements).filter(el => el.matches(buttonSelector) &&
        visible(el)).slice(0, 30).map(el => {
        const label = labelled(el) || clean(el.getAttribute('aria-label') || el.innerText || el.value) || 'Unlabelled button';
        const allowed = el.type === 'button' && !el.matches(':disabled,[aria-disabled=true],[formaction],[formmethod]') &&
            !/\b(?:submit|send|pay|purchase|order|delete|confirm|finish|publish|save|reset)\b/i.test(label);
        return {el, label, allowed, reachable:usable(el) && uncovered(el), id:id(el, 'j')};
    });
    if (buttonId) {
        const target = buttons.find(button => button.id === buttonId);
        if (!target?.allowed || !active(target.el)) return null;
        const detail = {label:target.label, url:location.href};
        if (!approval) return detail;
        if (approval.label !== detail.label || approval.url !== detail.url) return null;
        const rect = target.el.getBoundingClientRect();
        const hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
        if (!target.el.contains(hit)) return null;
        state.ids.delete(target.el); // Do not replay the reviewed handle.
        HTMLElement.prototype.click.call(target.el);
        return detail;
    }
    const listed = fields(form).slice(0, 80);
    if (!values) return {label:formLabel(form), buttons:buttons.map(({id,label,reachable}) => ({id,label,reachable})), fields:listed.map(el => ({
        id:id(el, 'e'), type:type(el), required:el.required,
        label:fieldLabel(el),
        options:type(el) === 'select-one' ? Array.from(el.options).filter(option => !option.matches(':disabled'))
            .slice(0, 40).map(option => ({id:id(option, 'o'), label:clean(option.label)})) : []
    }))};
    const matches = new Map(listed.map(el => [id(el, 'e'), el]));
    const requested = Object.entries(values).map(([handle, value]) => {
        const el = matches.get(handle);
        if (!el) return {handle, error:'unavailable'};
        const kind = type(el);
        if (kind === 'checkbox' || kind === 'radio') {
            if (typeof value !== 'boolean' || (kind === 'radio' && !value)) return {handle, error:'invalid choice'};
            return {handle, el, property:'checked', expected:value};
        }
        if (kind === 'select-one') {
            const option = Array.from(el.options).filter(o => !o.matches(':disabled')).slice(0, 40)
                .find(o => id(o, 'o') === value);
            return option ? {handle, el, property:'selectedIndex', expected:option.index, option} : {handle, error:'invalid choice'};
        }
        if (typeof value !== 'string') return {handle, error:'expected text'};
        const probe = el.cloneNode(false);
        probe.value = value;
        if (probe.value !== value) return {handle, error:'invalid format'};
        return {handle, el, property:'value', expected:value};
    });
    if (!verify && requested.some(item => item.error)) return requested.map(({handle,error}) =>
        ({handle, status:error || 'not changed (batch rejected)'}));
    const status = item => {
        if (item.error) return item.error;
        const {el, property, expected, option} = item;
        if (!fields(form).includes(el)) return 'unavailable';
        if (option ? el.selectedOptions[0] !== option : el[property] !== expected) return 'not retained';
        // Never call checkValidity(), which dispatches an event, or return a
        // custom validation message (which may include private input).
        return el.validity.valid ? 'retained' : 'retained; invalid';
    };
    return requested.map(item => {
        const {handle, el, property, expected, option} = item;
        if (verify) return {handle, status:status(item)};
        if (!fields(form).includes(el) || !active(el)) return {handle, status:'unavailable'};
        const changed = option ? el.selectedOptions[0] !== option : el[property] !== expected;
        if (changed) {
            if (option && (option.closest('select') !== el || option.matches(':disabled')))
                return {handle, status:'unavailable'};
            // Native setters let frameworks observe the edit. No click, key,
            // submit, requestSubmit or file chooser is triggered here.
            Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), property).set
                .call(el, option ? option.index : expected);
            el.dispatchEvent(new Event('input', {bubbles:true, composed:true}));
            el.dispatchEvent(new Event('change', {bubbles:true}));
        }
        return {handle, status:changed ? 'edited' : 'unchanged'};
    });
}"""


def label(text: str) -> str:
    return text.replace("[", "&#91;").replace("]", "&#93;")


def describe(form_id, form):
    lines = [f"## {label(form['label'])} [{form_id}]"]
    for field in form["fields"]:
        required = ", required" if field["required"] else ""
        lines.append(f"- {label(field['label'])} [{field['id']}] ({field['type']}{required})")
        if field["options"]:
            lines.append("  " + " · ".join(f"{label(o['label'])} [{o['id']}]" for o in field["options"]))
    if form["buttons"]:
        lines.append("Buttons (browser_action; may send data):")
        for button in form["buttons"]:
            suffix = f" [{button['id']}]" if button["reachable"] else " (unavailable or offscreen)"
            lines.append(f"- {label(button['label'])}{suffix}")
    return "\n".join(lines) + "\n"
