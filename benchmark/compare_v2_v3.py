#!/usr/bin/env python3
"""Compare pre-V3 and graph-backed Petite Browser Markdown output.

Run two API servers first: the committed pre-V3 code as the baseline and the
current working tree as the candidate. The script captures the same URLs,
normalizes volatile IDs, and writes raw outputs, diffs, JSON, and Markdown.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import difflib
import json
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_URLS = [
    "https://en.wikipedia.org/wiki/Stonehenge",
    "https://www.dunelm.com/search?q=coffee+table",
    "https://www.bbc.co.uk",
    "https://www.justice.gov/eoir",
    "https://www.deviantart.com",
]


def request(server: str, method: str, path: str, *, payload: dict | None = None, timeout: int = 180) -> tuple[str, dict[str, str]]:
    headers = {"Accept": "text/markdown"}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    try:
        with urlopen(Request(server.rstrip("/") + path, data=body, headers=headers, method=method), timeout=timeout) as response:
            return response.read().decode("utf-8", errors="replace"), {
                key.casefold(): value for key, value in response.headers.items()
            }
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"HTTP {error.code}: {detail[:500]}") from error
    except URLError as error:
        raise RuntimeError(f"connection failed: {error.reason}") from error


def capture(server: str, page_url: str, *, api_version: str, width: int, height: int, timeout: int) -> dict:
    started = time.monotonic()
    output, headers = request(
        server, "POST", f"/{api_version}/sessions",
        payload={"url": page_url, "viewport": {"width": width, "height": height}},
        timeout=timeout,
    )
    session_id = headers.get("x-session-id", "")
    page_id = headers.get("x-page-id", "")
    if not session_id or not page_id:
        raise RuntimeError("session response did not include X-Session-Id/X-Page-Id")
    try:
        return {"url": page_url, "server": server.rstrip("/"), "session_id": session_id,
                "page_id": page_id, "output": output,
                "elapsed_seconds": round(time.monotonic() - started, 3), "headers": headers}
    finally:
        try:
            request(server, "DELETE", f"/v2/sessions/{session_id}", timeout=min(timeout, 30))
        except Exception:
            pass


def slug(page_url: str, index: int) -> str:
    parsed = urlparse(page_url)
    value = (parsed.netloc + parsed.path).strip("/").replace("/", "_")
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-._")
    return (value or f"page-{index}").lower()[:100]


def normalize(value: str) -> str:
    """Remove volatile IDs while retaining handle types and content."""
    value = re.sub(r"\[session:[^]]+\]", "[session:#]", value)
    value = re.sub(r"\[page:p\d+\]", "[page:p#]", value)
    value = re.sub(r"\[revision:\d+\]", "[revision:#]", value)
    value = re.sub(r"\[expires:[^]]+\]", "[expires:#]", value)
    return re.sub(r"\[(l|t|b|m|n|q|x|i|f)\d+(?=[;\]])", r"[\1#", value)


def metrics(value: str) -> dict[str, int]:
    handles = re.findall(r"\[(?:l|t|b|m|n|q|x|i|f)\d+(?:;[^]]+)?\]", value)
    return {
        "characters": len(value),
        "words": len(re.findall(r"\S+", value)),
        "nonempty_lines": sum(bool(line.strip()) for line in value.splitlines()),
        "handles": len(handles),
        "links": len(re.findall(r"\[l\d+", value)),
        "text_handles": len(re.findall(r"\[t\d+", value)),
        "repeating_blocks": len(re.findall(r"Repeated (?:items|links)", value, re.I)),
        "deferred_sections": len(re.findall(r"Below viewport|\[BV\]|more items|Continue \[scroll\]", value, re.I)),
    }


def compare_page(baseline: dict, candidate: dict) -> dict:
    left, right = normalize(baseline["output"]), normalize(candidate["output"])
    ratio = difflib.SequenceMatcher(None, left, right).ratio()
    diff = "".join(difflib.unified_diff(
        left.splitlines(keepends=True), right.splitlines(keepends=True),
        fromfile="v2-baseline", tofile="v3-candidate",
    ))
    return {
        "url": baseline["url"],
        "baseline": {"elapsed_seconds": baseline["elapsed_seconds"], "metrics": metrics(baseline["output"])},
        "candidate": {"elapsed_seconds": candidate["elapsed_seconds"], "metrics": metrics(candidate["output"])},
        "similarity": round(ratio, 4),
        "diff": diff,
    }


def read_urls(args: argparse.Namespace) -> list[str]:
    urls = list(args.urls or [])
    if args.url_file:
        urls.extend(line.strip() for line in args.url_file.read_text().splitlines()
                    if line.strip() and not line.lstrip().startswith("#"))
    if not urls:
        urls = DEFAULT_URLS
    seen: set[str] = set()
    result = []
    for url in urls:
        if url not in seen:
            result.append(url)
            seen.add(url)
    return result


def render_markdown(report: dict) -> str:
    rows = [
        "# V2 vs V3 projection comparison", "",
        f"Generated: `{report['generated_at']}`",
        f"Baseline: `{report['baseline_server']}`",
        f"Candidate: `{report['candidate_server']}`", "",
        "| Page | Similarity | V2 words | V3 words | V2 repeats | V3 repeats | V2 time | V3 time |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for item in report["pages"]:
        if "error" in item:
            rows.append(f"| `{item['url']}` | error | — | — | — | — | — | — |")
            continue
        b, c = item["baseline"], item["candidate"]
        rows.append(
            f"| `{item['url']}` | {item['similarity']:.1%} | {b['metrics']['words']:,} | {c['metrics']['words']:,} | "
            f"{b['metrics']['repeating_blocks']} | {c['metrics']['repeating_blocks']} | "
            f"{b['elapsed_seconds']:.1f}s | {c['elapsed_seconds']:.1f}s |"
        )
    rows.extend(["", "Raw captures and per-page diffs:", ""])
    for item in report["pages"]:
        name = item["slug"]
        rows.append(f"- `{name}`: {item.get('error') or f'{name}-v2.md, {name}-v3.md, {name}.diff' }")
    return "\n".join(rows) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("urls", nargs="*", help="URLs to compare; defaults to five canary pages")
    parser.add_argument("--url-file", type=Path, help="Additional file containing one URL per line")
    parser.add_argument("--baseline-server", default="http://127.0.0.1:8000")
    parser.add_argument("--candidate-server", default="http://127.0.0.1:8000")
    parser.add_argument("--baseline-api-version", choices=("v2", "v3"), default="v2")
    parser.add_argument("--candidate-api-version", choices=("v2", "v3"), default="v3")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "benchmark" / "projection-comparisons")
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=1800)
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()
    if args.width < 320 or args.height < 240:
        parser.error("viewport must be at least 320x240")
    urls = read_urls(args)
    output_dir = args.output_dir / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_dir.mkdir(parents=True, exist_ok=True)
    report = {"generated_at": datetime.now(timezone.utc).isoformat(),
              "baseline_server": args.baseline_server.rstrip("/"),
              "candidate_server": args.candidate_server.rstrip("/"),
              "baseline_api_version": args.baseline_api_version,
              "candidate_api_version": args.candidate_api_version,
              "viewport": {"width": args.width, "height": args.height}, "pages": []}
    for index, page_url in enumerate(urls, 1):
        name = slug(page_url, index)
        print(f"[{index}/{len(urls)}] {page_url}", flush=True)
        try:
            baseline = capture(args.baseline_server, page_url, api_version=args.baseline_api_version, width=args.width, height=args.height, timeout=args.timeout)
            candidate = capture(args.candidate_server, page_url, api_version=args.candidate_api_version, width=args.width, height=args.height, timeout=args.timeout)
            (output_dir / f"{name}-v2.md").write_text(baseline["output"], encoding="utf-8")
            (output_dir / f"{name}-v3.md").write_text(candidate["output"], encoding="utf-8")
            item = compare_page(baseline, candidate)
            item["slug"] = name
            (output_dir / f"{name}.diff").write_text(item["diff"], encoding="utf-8")
            print(f"  similarity={item['similarity']:.1%}; v2={item['baseline']['metrics']['words']} words; v3={item['candidate']['metrics']['words']}", flush=True)
        except Exception as error:
            item = {"slug": name, "url": page_url, "error": f"{type(error).__name__}: {error}"}
            print(f"  error: {item['error']}", file=sys.stderr, flush=True)
        report["pages"].append(item)
    (output_dir / "comparison.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (output_dir / "comparison.md").write_text(render_markdown(report), encoding="utf-8")
    print(f"\nSaved comparison: {output_dir / 'comparison.md'}", flush=True)
    print(f"Saved machine-readable report: {output_dir / 'comparison.json'}", flush=True)
    return 0 if all("error" not in item for item in report["pages"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
