"""Identify Cloudflare interstitials without interacting with them."""

DETECT_CLOUDFLARE = r"""() => {
    const title = (document.title || '').trim();
    const text = (document.body?.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 6000);
    const interstitial = /^(?:just a moment[.!… ]*|attention required[! ]*\s*(?:\|.*)?|checking your browser[.!… ]*)$/i.test(title);
    const platform = !!document.querySelector(
        '#challenge-form, #challenge-running, #cf-challenge-running, ' +
        'script[src*="/cdn-cgi/challenge-platform/"], iframe[src*="challenges.cloudflare.com/"]'
    );
    const branded = /\b(?:cloudflare ray id|performance (?:and|&) security by cloudflare|cloudflare)\b/i.test(text);
    const verification = /verify (?:that )?you are human|checking your browser|verifying you are human|needs to review the security of your connection/i.test(text);
    if (interstitial && (platform || (branded && verification))) return 'human-verification';
    const denied = /sorry, you have been blocked|access denied|you are unable to access/i.test(text);
    if (denied && /cloudflare ray id|performance (?:and|&) security by cloudflare/i.test(text)
        && (interstitial || !!document.querySelector('#cf-error-details, .cf-error-details'))) return 'access-denied';
    return null;
}"""

BLOCK_MESSAGES = {
    "human-verification": "Cloudflare human verification required.",
    "access-denied": "Cloudflare denied access.",
}
