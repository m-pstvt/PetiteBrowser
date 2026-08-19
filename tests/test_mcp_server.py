from petite_browser.mcp_server import _PageState


def test_page_state_adds_boundary_once_for_fragments():
    state = _PageState()
    first = state.finish("s1", "## Text\n\nfragment", requested_page="p1")
    assert first.startswith("[page:p1]\n\n")
    assert state.finish("s1", "next fragment", requested_page="p1") == "next fragment"


def test_page_state_preserves_full_render_and_marks_new_page():
    state = _PageState()
    full = "# Home\n\n[session:s1] [page:p1] [revision:1]\n"
    assert state.finish("s1", full, requested_page="p1") == full
    navigation = "# Article\n\n[session:s1] [page:p2] [revision:2]\n"
    assert state.finish("s1", navigation, requested_page="p1") == navigation
    assert state.finish("s1", "article text", requested_page="p2") == "article text"


def test_page_state_marks_stale_page_correction():
    state = _PageState()
    state.finish("s1", "[session:s1] [page:p2] [revision:2]\n", requested_page="p2")
    corrected = state.finish("s1", "## Resolved\n\n- [t1] text", requested_page="p1", corrected_page=True)
    assert corrected.startswith("[page:p2]\n\n")
    assert corrected.endswith("- [t1] text")


def test_page_state_forget_clears_boundary():
    state = _PageState()
    state.finish("s1", "fragment", requested_page="p1")
    state.forget("s1")
    assert state.current("s1", "") == ""
    assert state.finish("s1", "fragment", requested_page="p1").startswith("[page:p1]")
