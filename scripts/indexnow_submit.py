#!/usr/bin/env python3
"""Submit changed canonical URLs to IndexNow after a production deploy.

The live site is https://khalidparekh.com. Canonical URLs come from each
page's <link rel="canonical"> tag. Redirect stubs therefore notify the
canonical page, not the alias.

This script never submits the whole sitemap unless every sitemap URL
actually changed. Deleted pages are included. Dry-run prints the URL
list and does not call IndexNow.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Iterable
from xml.etree import ElementTree

HOST = "khalidparekh.com"
SITE = f"https://{HOST}"
DEFAULT_KEY = "79bb44403bbf41248fb4486368d653dc"
INDEXNOW_ENDPOINT = "https://api.indexnow.org/indexnow"
USER_AGENT = "kplive-indexnow/1.0 (+https://khalidparekh.com/)"
MAX_URLS_PER_POST = 10000
SUCCESS_CODES = {200, 202}
RETRY_CODES = {403, 429, 500, 502, 503, 504}

CANONICAL_RE = re.compile(
    r"""<link\b[^>]*\brel\s*=\s*["']canonical["'][^>]*\bhref\s*=\s*["']([^"']+)["']"""
    r"""|"""
    r"""<link\b[^>]*\bhref\s*=\s*["']([^"']+)["'][^>]*\brel\s*=\s*["']canonical["']""",
    re.IGNORECASE,
)
NOINDEX_RE = re.compile(
    r"""<meta\b[^>]*\bname\s*=\s*["']robots["'][^>]*\bcontent\s*=\s*["'][^"']*noindex"""
    r"""|"""
    r"""<meta\b[^>]*\bcontent\s*=\s*["'][^"']*noindex[^"']*["'][^>]*\bname\s*=\s*["']robots["']""",
    re.IGNORECASE,
)
SKIP_PREFIXES = (
    ".git/",
    ".github/",
    "scripts/",
    "content/",
    "assets/",
    "css/",
    "js/",
)
SKIP_NAMES = {
    "CNAME",
    "README.md",
    "robots.txt",
}


def run_git(args: list[str], cwd: Path) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def git_show(cwd: Path, rev: str, path: str) -> str | None:
    result = subprocess.run(
        ["git", "show", f"{rev}:{path}"],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout


def changed_paths(cwd: Path, base: str, head: str) -> list[tuple[str, str]]:
    output = run_git(["diff", "--name-status", "--find-renames", base, head], cwd)
    rows: list[tuple[str, str]] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0]
        if status.startswith("R") or status.startswith("C"):
            old_path, new_path = parts[1], parts[2]
            rows.append(("D", old_path))
            rows.append(("A", new_path))
        else:
            rows.append((status[0], parts[1]))
    return rows


def extract_canonical(html: str) -> str | None:
    match = CANONICAL_RE.search(html)
    if not match:
        return None
    return (match.group(1) or match.group(2) or "").strip() or None


def is_noindex(html: str) -> bool:
    return bool(NOINDEX_RE.search(html))


def path_to_fallback_url(path: str) -> str | None:
    if path == "index.html":
        return f"{SITE}/"
    if path.endswith("/index.html"):
        return f"{SITE}/{path[: -len('index.html')]}"
    if path.endswith(".html"):
        return f"{SITE}/{path}"
    return None


def normalize_url(url: str) -> str | None:
    url = url.strip()
    if not url.startswith(f"{SITE}/") and url != f"{SITE}/" and url != SITE:
        return None
    if url == SITE:
        return f"{SITE}/"
    if "SLUG" in url:
        return None
    return url


def should_skip_path(path: str) -> bool:
    if path in SKIP_NAMES or path.endswith(".txt"):
        return True
    return path.startswith(SKIP_PREFIXES)


def sitemap_urls(xml_text: str | None) -> dict[str, str]:
    if not xml_text:
        return {}
    urls: dict[str, str] = {}
    root = ElementTree.fromstring(xml_text)
    ns = ""
    if root.tag.startswith("{"):
        ns = root.tag.split("}")[0] + "}"
    for url_el in root.findall(f"{ns}url"):
        loc = (url_el.findtext(f"{ns}loc") or "").strip()
        lastmod = (url_el.findtext(f"{ns}lastmod") or "").strip()
        normalized = normalize_url(loc)
        if normalized:
            urls[normalized] = lastmod
    return urls


def html_for(cwd: Path, rev: str, path: str, head: str) -> str | None:
    if rev == head:
        file_path = cwd / path
        if file_path.is_file():
            return file_path.read_text(encoding="utf-8", errors="replace")
    return git_show(cwd, rev, path)


def collect_urls(cwd: Path, base: str, head: str) -> list[str]:
    urls: set[str] = set()
    sitemap_changed = False

    for status, path in changed_paths(cwd, base, head):
        if path == "sitemap.xml":
            sitemap_changed = True
            continue
        if should_skip_path(path):
            continue
        if not path.endswith(".html"):
            continue

        current_html = html_for(cwd, head, path, head) if status != "D" else None
        previous_html = html_for(cwd, base, path, head) if status != "A" else None
        html = current_html if current_html is not None else previous_html
        if html is None:
            continue
        if is_noindex(html):
            continue

        canonical = extract_canonical(html)
        candidate = normalize_url(canonical) if canonical else None
        if candidate is None:
            fallback = path_to_fallback_url(path)
            candidate = normalize_url(fallback) if fallback else None
        if candidate:
            urls.add(candidate)

    if sitemap_changed:
        before = sitemap_urls(git_show(cwd, base, "sitemap.xml"))
        after = sitemap_urls(html_for(cwd, head, "sitemap.xml", head))
        for loc, lastmod in after.items():
            if loc not in before or before[loc] != lastmod:
                urls.add(loc)
        for loc in before:
            if loc not in after:
                urls.add(loc)

    return sorted(urls)


def load_key(cwd: Path, key: str) -> str:
    key_path = cwd / f"{key}.txt"
    if not key_path.is_file():
        raise FileNotFoundError(f"IndexNow key file missing: {key_path}")
    contents = key_path.read_bytes()
    if contents != key.encode("utf-8"):
        raise ValueError("IndexNow key file contents do not match the expected key")
    return key


def local_html_for_url(cwd: Path, url: str) -> Path | None:
    for path in cwd.rglob("*.html"):
        if ".git" in path.parts:
            continue
        html = path.read_text(encoding="utf-8", errors="replace")
        canonical = extract_canonical(html)
        if canonical and normalize_url(canonical) == url and not is_noindex(html):
            # Prefer the canonical page itself over a redirect stub.
            if 'http-equiv="refresh"' not in html and "http-equiv='refresh'" not in html:
                return path
    for path in cwd.rglob("*.html"):
        if ".git" in path.parts:
            continue
        html = path.read_text(encoding="utf-8", errors="replace")
        canonical = extract_canonical(html)
        if canonical and normalize_url(canonical) == url:
            return path
    return None


def http_request(
    url: str,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    method: str = "GET",
    timeout: int = 30,
) -> tuple[int, bytes, dict[str, str]]:
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("User-Agent", USER_AGENT)
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(), dict(response.headers.items())
    except urllib.error.HTTPError as error:
        return error.code, error.read(), dict(error.headers.items()) if error.headers else {}


def wait_for_live_key(key: str, attempts: int = 18, delay: float = 10.0) -> None:
    key_url = f"{SITE}/{key}.txt"
    last_error = "key file not checked"
    for attempt in range(1, attempts + 1):
        try:
            status, body, _headers = http_request(key_url)
            if status == 200 and body == key.encode("utf-8"):
                print(f"Live key file verified at {key_url}")
                return
            last_error = f"HTTP {status}, body={body!r}"
        except Exception as error:  # noqa: BLE001 - wait loop reports the last failure
            last_error = str(error)
        print(f"Waiting for live key file ({attempt}/{attempts}): {last_error}")
        time.sleep(delay)
    raise RuntimeError(f"IndexNow key file is not live at {key_url}: {last_error}")


def wait_for_live_urls(cwd: Path, urls: list[str], attempts: int = 18, delay: float = 10.0) -> None:
    pending = list(urls)
    last_error = "pages not checked"
    for attempt in range(1, attempts + 1):
        still_pending: list[str] = []
        for url in pending:
            local_path = local_html_for_url(cwd, url)
            try:
                status, body, _headers = http_request(url)
            except Exception as error:  # noqa: BLE001 - wait loop reports the last failure
                last_error = f"{url}: {error}"
                still_pending.append(url)
                continue
            if local_path is None:
                if status == 404:
                    continue
                last_error = f"{url}: expected deletion to be live, HTTP {status}"
                still_pending.append(url)
                continue
            expected = local_path.read_bytes()
            if status == 200 and body == expected:
                continue
            last_error = f"{url}: live page does not yet match {local_path.relative_to(cwd)}"
            still_pending.append(url)
        if not still_pending:
            print("Live site matches the deployed canonical pages")
            return
        pending = still_pending
        print(f"Waiting for live pages ({attempt}/{attempts}): {last_error}")
        time.sleep(delay)
    raise RuntimeError(f"Deployed pages are not live yet: {last_error}")


def post_indexnow(key: str, urls: list[str]) -> int:
    payload = {
        "host": HOST,
        "key": key,
        "keyLocation": f"{SITE}/{key}.txt",
        "urlList": urls,
    }
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    status, response_body, response_headers = http_request(
        INDEXNOW_ENDPOINT,
        data=body,
        headers=headers,
        method="POST",
    )
    print(f"IndexNow HTTP {status}: {response_body.decode('utf-8', errors='replace')}")
    if status == 429:
        retry_after = response_headers.get("Retry-After") or response_headers.get("retry-after")
        print(f"Retry-After: {retry_after}")
    return status


def submit_with_retries(key: str, urls: list[str], attempts: int = 4) -> None:
    delay = 5.0
    last_status = 0
    for attempt in range(1, attempts + 1):
        try:
            last_status = post_indexnow(key, urls)
        except Exception as error:  # noqa: BLE001 - network failures are retried
            print(f"IndexNow request failed ({attempt}/{attempts}): {error}")
            last_status = 0
        if last_status in SUCCESS_CODES:
            print(f"Submitted {len(urls)} URL(s) to IndexNow")
            return
        if last_status and last_status not in RETRY_CODES:
            raise RuntimeError(f"IndexNow rejected the submission with HTTP {last_status}")
        if attempt < attempts:
            print(f"Retrying IndexNow in {delay:.0f}s")
            time.sleep(delay)
            delay *= 2
    raise RuntimeError(f"IndexNow submission failed after retries (last status {last_status})")


def chunked(urls: list[str], size: int = MAX_URLS_PER_POST) -> Iterable[list[str]]:
    for index in range(0, len(urls), size):
        yield urls[index : index + size]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Previous production git SHA")
    parser.add_argument("--head", required=True, help="Deployed git SHA")
    parser.add_argument("--repo", default=".", help="Repository root")
    parser.add_argument("--key", default=os.environ.get("INDEXNOW_KEY", DEFAULT_KEY))
    parser.add_argument("--dry-run", action="store_true", help="Print URLs and skip IndexNow")
    parser.add_argument(
        "--wait-for-live",
        action="store_true",
        help="Wait until the key file is served unchanged from the live site",
    )
    parser.add_argument(
        "--skip-submit",
        action="store_true",
        help="Collect URLs and optionally wait for the live key, but do not POST",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cwd = Path(args.repo).resolve()
    key = load_key(cwd, args.key)
    urls = collect_urls(cwd, args.base, args.head)

    print(f"Comparing {args.base}..{args.head}")
    if urls:
        print(f"{len(urls)} URL(s):")
        for url in urls:
            print(f"  {url}")
    else:
        print("No added, updated, or deleted canonical URLs to submit")

    if args.dry_run or args.skip_submit:
        print("Dry run: IndexNow was not called")
        return 0

    if args.wait_for_live:
        wait_for_live_key(key)
        if urls:
            wait_for_live_urls(cwd, urls)

    if not urls:
        return 0

    for batch in chunked(urls):
        submit_with_retries(key, batch)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:  # noqa: BLE001 - CLI surfaces a single failure line
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)
