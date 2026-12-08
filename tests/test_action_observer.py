import pytest

from petite_browser.action_observer import incomplete_reason


@pytest.mark.parametrize(
    ("before_links", "after_links", "text", "busy", "warn"),
    [
        (80, 12, "Showing 48 of 886 Items", False, True),
        (80, 80, "Showing 48 of 886 Items", False, False),
        (80, 3, "Showing 0 of 886 Items", False, False),
        (80, 3, "No results", False, False),
        (3, 3, "Showing 48 of 886 Items", False, False),
        (3, 3, "", True, True),
    ],
)
def test_warn_only_on_load_evidence(before_links, after_links, text, busy, warn):
    assert bool(incomplete_reason(
        {"links": before_links}, {"links": after_links, "busy": busy, "text": text}
    )) is warn
