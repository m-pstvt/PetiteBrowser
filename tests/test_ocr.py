from petite_browser.ocr import _text_from_payload


def test_extracts_text_from_common_ocr_response_shapes():
    assert _text_from_payload({"results": [{"text": "First"}, {"text": "Second"}]}) == "First\nSecond"
