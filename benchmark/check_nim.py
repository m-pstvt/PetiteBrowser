#!/usr/bin/env python3
"""Check an NVIDIA API key and optionally run a minimal model inference."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def request_json(
    method: str,
    url: str,
    key: str,
    *,
    payload: dict[str, Any] | None = None,
    timeout: int,
) -> tuple[dict[str, Any], float]:
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    started = time.monotonic()
    try:
        with urlopen(Request(url, data=body, headers=headers, method=method), timeout=timeout) as response:
            raw = response.read().decode()
    except HTTPError as error:
        detail = error.read().decode(errors="replace").strip()
        if error.code in {401, 403}:
            reason = "the key was rejected or lacks permission"
        elif error.code == 404:
            reason = "the endpoint or model was not found"
        elif error.code == 429:
            reason = "the API quota or rate limit was reached"
        else:
            reason = "NVIDIA returned an API error"
        raise RuntimeError(f"HTTP {error.code}: {reason}\n{detail[:1000]}") from error
    except (TimeoutError, socket.timeout) as error:
        raise RuntimeError(f"timed out after {timeout}s waiting for NVIDIA") from error
    except URLError as error:
        raise RuntimeError(f"could not reach NVIDIA: {error.reason}") from error
    elapsed = time.monotonic() - started
    try:
        return json.loads(raw), elapsed
    except json.JSONDecodeError as error:
        raise RuntimeError(f"NVIDIA returned non-JSON content: {raw[:500]}") from error


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="mistralai/mistral-medium-3.5-128b")
    parser.add_argument("--base-url", default="https://integrate.api.nvidia.com/v1")
    parser.add_argument("--timeout", type=int, default=300, help="Inference timeout in seconds")
    parser.add_argument("--auth-only", action="store_true", help="Only authenticate and list models")
    parser.add_argument("--list-models", action="store_true", help="Print every returned model ID")
    args = parser.parse_args()

    key = os.environ.get("NVIDIA_API_KEY")
    if not key:
        print("FAIL: NVIDIA_API_KEY is not set in this shell.", file=sys.stderr)
        print("Run: export NVIDIA_API_KEY='your-key'", file=sys.stderr)
        return 2

    base_url = args.base_url.rstrip("/")
    print(f"Key found in environment ({len(key)} characters; value hidden).")
    try:
        models_response, models_elapsed = request_json(
            "GET", f"{base_url}/models", key, timeout=min(args.timeout, 60)
        )
    except RuntimeError as error:
        print(f"FAIL: authentication/model-list check failed: {error}", file=sys.stderr)
        return 2

    model_ids = sorted(
        item.get("id", "") for item in models_response.get("data", []) if isinstance(item, dict)
    )
    print(f"PASS: NVIDIA accepted the key ({len(model_ids)} models returned in {models_elapsed:.2f}s).")
    if args.model in model_ids:
        print(f"PASS: requested model is available: {args.model}")
    else:
        print(f"WARN: requested model was not present in GET /models: {args.model}")
    if args.list_models:
        for model_id in model_ids:
            print(f"  {model_id}")
    if args.auth_only:
        return 0

    print("Testing a minimal chat completion...")
    try:
        response, inference_elapsed = request_json(
            "POST",
            f"{base_url}/chat/completions",
            key,
            payload={
                "model": args.model,
                "messages": [{"role": "user", "content": "Reply with only: OK"}],
                "temperature": 0,
                "max_tokens": 16,
                "stream": False,
            },
            timeout=args.timeout,
        )
    except RuntimeError as error:
        print(f"FAIL: inference check failed: {error}", file=sys.stderr)
        print("The key may still be valid if the model-list check passed.", file=sys.stderr)
        return 3


    choices = response.get("choices") or []
    if not choices:
        print(f"FAIL: inference returned no choices: {json.dumps(response)[:1000]}", file=sys.stderr)
        return 3
    content = choices[0].get("message", {}).get("content", "")
    usage = response.get("usage") or {}
    print(f"PASS: inference completed in {inference_elapsed:.2f}s.")
    print(f"Response: {content!r}")
    print(
        "Usage: "
        f"prompt={usage.get('prompt_tokens', 'unknown')}, "
        f"completion={usage.get('completion_tokens', 'unknown')}, "
        f"total={usage.get('total_tokens', 'unknown')}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
