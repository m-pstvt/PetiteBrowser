from petite_browser.cookie_consent import ACCEPT_COOKIES_SCRIPT, remove_opening_cookie_banner


def test_removes_bbc_style_opening_banner_without_removing_page_content():
    markdown = """## Cookies on the BBC website
[We use cookies](https://example.test/cookies) to improve your experience.
Accept additional cookiesReject additional cookies[Let me choose](https://example.test/choose)
[BBC Homepage](https://example.test)

# BBC Homepage
## News headlines
Important story
"""
    cleaned, removed = remove_opening_cookie_banner(markdown)
    assert removed is True
    assert "Cookies on the BBC website" not in cleaned
    assert "Accept additional cookies" not in cleaned
    assert "# BBC Homepage" in cleaned
    assert "Important story" in cleaned


def test_does_not_strip_cookie_content_outside_opening_banner_window():
    markdown = "\n".join(["ordinary line"] * 24 + ["## Cookie settings explained"])
    cleaned, removed = remove_opening_cookie_banner(markdown)
    assert removed is False
    assert cleaned == markdown


def test_accept_script_is_scoped_to_a_cookie_or_consent_container():
    assert "element.closest" in ACCEPT_COOKIES_SCRIPT
    assert "cookie|consent|privacy" in ACCEPT_COOKIES_SCRIPT
    assert "target.click()" in ACCEPT_COOKIES_SCRIPT
