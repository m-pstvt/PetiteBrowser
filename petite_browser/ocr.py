"""Client for the local screenshot OCR worker."""

from __future__ import annotations

import asyncio
import json
import os
import urllib.request
from typing import Any

DEFAULT_OCR_URL = "http://192.168.1.135:8765/ocr"


def _text_from_payload(payload: Any) -> str:
    """Extract text from the worker's common JSON response shapes."""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, list):
        return "\n".join(_text_from_payload(item) for item in payload)
    if isinstance(payload, dict):
        for key in ("text", "ocr_text", "result", "results", "data"):
            if key in payload:
                return _text_from_payload(payload[key])
    return ""


def _multipart(image: bytes, boundary: str) -> bytes:
    fields = (("engine", "rapidocr"), ("psm", "6"))
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode()
        for name, value in fields
    ]
    parts.extend(
        (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"viewport.png\"\r\nContent-Type: image/png\r\n\r\n".encode(),
            image,
            f"\r\n--{boundary}--\r\n".encode(),
        )
    )
    return b"".join(parts)


def _request_ocr(image: bytes, endpoint: str) -> str:
    boundary = "----petite-browser-ocr"
    request = urllib.request.Request(
        endpoint,
        data=_multipart(image, boundary),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return _text_from_payload(json.loads(response.read()))


async def ocr_screenshot(image: bytes, *, endpoint: str | None = None) -> str:
    """OCR a PNG screenshot without blocking the Playwright event loop."""
    return await asyncio.to_thread(_request_ocr, image, endpoint or os.getenv("PETITE_OCR_URL", DEFAULT_OCR_URL))
