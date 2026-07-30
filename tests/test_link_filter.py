from petite_browser.link_filter import unique_navigation_links


def test_drops_homepage_self_links_and_duplicate_destinations():
    links = [
        {"label": "Logo", "href": "https://example.test/"},
        {"label": "Home", "href": "https://example.test/#top"},
        {"label": "News", "href": "https://example.test/news"},
        {"label": "Latest news", "href": "https://example.test/news#latest"},
    ]
    assert unique_navigation_links(links, current_url="https://example.test") == [
        {"label": "News", "href": "https://example.test/news"},
    ]
