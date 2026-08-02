import importlib.util
from pathlib import Path


_SPEC = importlib.util.spec_from_file_location("browse_tool", Path(__file__).parents[1] / "tools" / "browse.py")
_MODULE = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_MODULE)
_get_complete_text = _MODULE._get_complete_text


def test_complete_text_fetches_all_v2_chunks(monkeypatch):
    chunks = {
        0: ("one two\n\n[text:t1; words:0-1/5]\n", {}),
        2: ("three four\n\n[text:t1; words:2-3/5]\n", {}),
        4: ("five\n\n[text:t1; words:4-4/5]\n", {}),
    }

    def fake_get(url, *, headers=None):
        start = int(url.split("start_word=")[1].split("&")[0])
        return chunks[start]

    monkeypatch.setattr(_MODULE, "_get", fake_get)
    output, _ = _get_complete_text(
        "http://example.test/v2/pages/p1/text/t1",
        "t1",
        "[text:t1; words:5]",
        headers={"X-Session-Id": "s1"},
    )

    assert output == "one two\n\nthree four\n\nfive\n\n[text:t1; words:0-4/5]\n"
