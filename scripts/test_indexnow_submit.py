#!/usr/bin/env python3
"""Unit tests for IndexNow URL collection. These tests never call IndexNow."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from indexnow_submit import collect_urls, extract_canonical, load_key


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def write(cwd: Path, path: str, contents: str) -> None:
    file_path = cwd / path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(contents, encoding="utf-8")


class IndexNowSubmitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name)
        git(self.repo, "init")
        git(self.repo, "config", "user.email", "indexnow@example.com")
        git(self.repo, "config", "user.name", "IndexNow Test")
        write(
            self.repo,
            "index.html",
            '<link rel="canonical" href="https://khalidparekh.com/" />\n',
        )
        write(
            self.repo,
            "blog/old-post/index.html",
            '<link rel="canonical" href="https://khalidparekh.com/blog/old-post/" />\n',
        )
        write(
            self.repo,
            "product/index.html",
            '<link rel="canonical" href="https://khalidparekh.com/product/" />\n'
            '<meta name="robots" content="noindex, follow" />\n',
        )
        write(
            self.repo,
            "sitemap.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://khalidparekh.com/</loc><lastmod>2026-10-26</lastmod></url>
  <url><loc>https://khalidparekh.com/blog/old-post/</loc><lastmod>2026-10-26</lastmod></url>
</urlset>
""",
        )
        write(self.repo, "css/main.css", "body { color: black; }\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "base")
        self.base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def commit(self, message: str) -> str:
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-m", message)
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()

    def test_extract_canonical(self) -> None:
        html = '<link rel="canonical" href="https://khalidparekh.com/blog/example/" />'
        self.assertEqual(extract_canonical(html), "https://khalidparekh.com/blog/example/")

    def test_css_only_change_submits_nothing(self) -> None:
        write(self.repo, "css/main.css", "body { color: navy; }\n")
        head = self.commit("css")
        self.assertEqual(collect_urls(self.repo, self.base, head), [])

    def test_new_article_and_redirect_use_canonical(self) -> None:
        write(
            self.repo,
            "blog/new-post/index.html",
            '<link rel="canonical" href="https://khalidparekh.com/blog/new-post/" />\n',
        )
        write(
            self.repo,
            "blog/new-post.html",
            '<link rel="canonical" href="https://khalidparekh.com/blog/new-post/" />\n',
        )
        write(
            self.repo,
            "sitemap.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://khalidparekh.com/</loc><lastmod>2026-10-26</lastmod></url>
  <url><loc>https://khalidparekh.com/blog/old-post/</loc><lastmod>2026-10-26</lastmod></url>
  <url><loc>https://khalidparekh.com/blog/new-post/</loc><lastmod>2026-12-18</lastmod></url>
</urlset>
""",
        )
        head = self.commit("article")
        self.assertEqual(
            collect_urls(self.repo, self.base, head),
            ["https://khalidparekh.com/blog/new-post/"],
        )

    def test_deleted_article_is_submitted(self) -> None:
        (self.repo / "blog/old-post/index.html").unlink()
        write(
            self.repo,
            "sitemap.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://khalidparekh.com/</loc><lastmod>2026-10-26</lastmod></url>
</urlset>
""",
        )
        head = self.commit("delete")
        self.assertEqual(
            collect_urls(self.repo, self.base, head),
            ["https://khalidparekh.com/blog/old-post/"],
        )

    def test_noindex_and_content_paths_are_skipped(self) -> None:
        write(
            self.repo,
            "product/index.html",
            '<link rel="canonical" href="https://khalidparekh.com/product/" />\n'
            '<meta name="robots" content="noindex, follow" />\n'
            "<p>updated</p>\n",
        )
        write(self.repo, "content/secret.html", "<p>internal</p>\n")
        head = self.commit("skip")
        self.assertEqual(collect_urls(self.repo, self.base, head), [])

    def test_updated_page_is_submitted_once(self) -> None:
        write(
            self.repo,
            "index.html",
            '<link rel="canonical" href="https://khalidparekh.com/" />\n<p>updated</p>\n',
        )
        write(
            self.repo,
            "sitemap.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://khalidparekh.com/</loc><lastmod>2026-12-18</lastmod></url>
  <url><loc>https://khalidparekh.com/blog/old-post/</loc><lastmod>2026-10-26</lastmod></url>
</urlset>
""",
        )
        head = self.commit("home")
        self.assertEqual(collect_urls(self.repo, self.base, head), ["https://khalidparekh.com/"])

    def test_key_file_must_match_exactly(self) -> None:
        key = "79bb44403bbf41248fb4486368d653dc"
        (self.repo / f"{key}.txt").write_bytes(key.encode("utf-8"))
        self.assertEqual(load_key(self.repo, key), key)
        (self.repo / f"{key}.txt").write_bytes(key.encode("utf-8") + b"\n")
        with self.assertRaises(ValueError):
            load_key(self.repo, key)


if __name__ == "__main__":
    unittest.main()
