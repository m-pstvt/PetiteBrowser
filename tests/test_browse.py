import importlib.util
from pathlib import Path


_SPEC = importlib.util.spec_from_file_location("browse_tool", Path(__file__).parents[1] / "tools" / "browse.py")
_MODULE = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_MODULE)
_get_complete_text = _MODULE._get_complete_text


def test_complete_text_fetches_all_v2_chunks(monkeypatch):
    chunks = {
        0: ("one two\n\n[t1;w:0-1/5]\n", {}),
        2: ("three four\n\n[t1;w:2-3/5]\n", {}),
        4: ("five\n\n[t1;w:4-4/5]\n", {}),
    }

    def fake_get(url, *, headers=None):
        start = int(url.split("start_word=")[1].split("&")[0])
        return chunks[start]

    monkeypatch.setattr(_MODULE, "_get", fake_get)
    output, _ = _get_complete_text(
        "http://example.test/v2/pages/p1/text/t1",
        "t1",
        "[t1;w:5]",
        headers={"X-Session-Id": "s1"},
    )

    assert output == "one two\n\nthree four\n\nfive\n\n[t1;w:0-4/5]\n"


def test_full_diagnostic_fetches_source_and_closes_session(monkeypatch, capsys):
    deleted = []

    monkeypatch.setattr(_MODULE, "_post", lambda *args, **kwargs: (
        "compact page", {"x-session-id": "s1", "x-page-id": "p1"}
    ))

    def fake_get(url, *, headers=None):
        assert url.endswith("/v2/pages/p1/source?format=html")
        assert headers == {"X-Session-Id": "s1"}
        return "<html>full</html>", {}

    monkeypatch.setattr(_MODULE, "_get", fake_get)
    monkeypatch.setattr(_MODULE, "_delete", lambda url, *, headers=None: deleted.append((url, headers)) or ("", {}))

    import asyncio
    asyncio.run(_MODULE.browse("https://example.test", "http://127.0.0.1:8000", 2, "html"))

    assert "<html>full</html>" in capsys.readouterr().out
    assert deleted == [("http://127.0.0.1:8000/v2/sessions/s1", {"X-Session-Id": "s1"})]


def test_interactive_full_diagnostics_reuse_current_page(monkeypatch, capsys):
    requested = []
    selections = iter(("fm", "fh", "q"))

    monkeypatch.setattr(_MODULE, "_post", lambda *args, **kwargs: (
        "compact page", {"x-session-id": "s1", "x-page-id": "p1"}
    ))

    def fake_get(url, *, headers=None):
        requested.append((url, headers))
        return ("# full markdown" if url.endswith("format=md") else "<html>full</html>"), {}

    async def fake_prompt():
        return next(selections)

    monkeypatch.setattr(_MODULE, "_get", fake_get)
    monkeypatch.setattr(_MODULE, "_prompt", fake_prompt)
    monkeypatch.setattr(_MODULE, "_delete", lambda *args, **kwargs: ("", {}))

    import asyncio
    asyncio.run(_MODULE.browse("https://example.test", "http://127.0.0.1:8000"))

    output = capsys.readouterr().out
    assert "# full markdown" in output
    assert "<html>full</html>" in output
    assert requested == [
        ("http://127.0.0.1:8000/v2/pages/p1/source?format=md", {"X-Session-Id": "s1"}),
        ("http://127.0.0.1:8000/v2/pages/p1/source?format=html", {"X-Session-Id": "s1"}),
    ]


def test_interactive_navigation_reuses_current_page(monkeypatch, capsys):
    requested = []
    selections = iter(("n1", "q"))
    monkeypatch.setattr(_MODULE, "_post", lambda *args, **kwargs: (
        "compact page", {"x-session-id": "s1", "x-page-id": "p1"}
    ))

    def fake_get(url, *, headers=None):
        requested.append((url, headers))
        return "## Navigation [n1]\n\n- TV [l2]\n", {}

    async def fake_prompt():
        return next(selections)

    monkeypatch.setattr(_MODULE, "_get", fake_get)
    monkeypatch.setattr(_MODULE, "_prompt", fake_prompt)
    monkeypatch.setattr(_MODULE, "_delete", lambda *args, **kwargs: ("", {}))

    import asyncio
    asyncio.run(_MODULE.browse("https://example.test", "http://127.0.0.1:8000"))

    assert "TV [l2]" in capsys.readouterr().out
    assert requested == [("http://127.0.0.1:8000/v2/pages/p1/navigation/n1", {"X-Session-Id": "s1"})]


def test_interactive_scroll_uses_new_page_id_for_later_requests(monkeypatch):
    requested = []
    selections = iter(("scroll", "fm", "q"))

    def fake_post(url, payload=None, *, headers=None):
        if url.endswith("/v2/sessions"):
            return "compact page", {"x-session-id": "s1", "x-page-id": "p1"}
        assert url.endswith("/v2/pages/p1/resolve")
        assert payload == {"ids": ["scroll"]}
        return "next viewport", {"x-page-id": "p2"}

    def fake_get(url, *, headers=None):
        requested.append(url)
        return "# full markdown", {}

    async def fake_prompt():
        return next(selections)

    monkeypatch.setattr(_MODULE, "_post", fake_post)
    monkeypatch.setattr(_MODULE, "_get", fake_get)
    monkeypatch.setattr(_MODULE, "_prompt", fake_prompt)
    monkeypatch.setattr(_MODULE, "_delete", lambda *args, **kwargs: ("", {}))

    import asyncio
    asyncio.run(_MODULE.browse("https://example.test", "http://127.0.0.1:8000"))

    assert requested == ["http://127.0.0.1:8000/v2/pages/p2/source?format=md"]


def test_interactive_site_search_preserves_query_and_uses_new_page_id(monkeypatch):
    requested = []
    selections = iter(("q1 Coffee Table", "fm", "q"))

    def fake_post(url, payload=None, *, headers=None):
        if url.endswith("/v2/sessions"):
            return "compact page", {"x-session-id": "s1", "x-page-id": "p1"}
        assert url.endswith("/v2/pages/p1/search/q1")
        assert payload == {"query": "Coffee Table"}
        return "search results", {"x-page-id": "p2"}

    def fake_get(url, *, headers=None):
        requested.append(url)
        return "# full markdown", {}

    async def fake_prompt():
        return next(selections)

    monkeypatch.setattr(_MODULE, "_post", fake_post)
    monkeypatch.setattr(_MODULE, "_get", fake_get)
    monkeypatch.setattr(_MODULE, "_prompt", fake_prompt)
    monkeypatch.setattr(_MODULE, "_delete", lambda *args, **kwargs: ("", {}))

    import asyncio
    asyncio.run(_MODULE.browse("https://example.test", "http://127.0.0.1:8000"))

    assert requested == ["http://127.0.0.1:8000/v2/pages/p2/source?format=md"]
