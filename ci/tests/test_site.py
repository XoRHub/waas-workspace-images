"""Static checks of site/index.html, the registry page of GitHub Pages:
it parses, every local reference resolves to a tracked asset or to a
file `make registry` produces, no inline handlers / dynamic-HTML sinks,
https-only external URLs, and the embedded script is syntactically valid
(node --check, skipped when node is absent). Offline, stdlib only; no
layout testing."""
import re
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

SITE = Path(__file__).resolve().parents[2] / "site"
CANON = "https://xorhub.github.io/waas-workspace-images/"
# Files and directories the `registry` target of the Makefile writes in site/.
BUILT = {"catalog.json", "schema/v1.schema.json", "catalogs"}


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs, self.ids, self.handlers = [], set(), []
        self.meta, self.title, self.html_lang = {}, "", None
        self.script, self._in = "", None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "html":
            self.html_lang = a.get("lang")
        if tag == "meta" and "name" in a:
            self.meta[a["name"]] = a.get("content", "")
        for k in ("src", "href"):
            if k in a:
                self.refs.append(a[k])
        if "id" in a:
            self.ids.add(a["id"])
        self.handlers += [k for k in a if k.startswith("on")]
        self._in = tag if tag in ("script", "title") else self._in

    def handle_endtag(self, tag):
        self._in = None if tag in ("script", "title") else self._in

    def handle_data(self, data):
        if self._in == "script":
            self.script += data
        elif self._in == "title":
            self.title += data


class SitePage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (SITE / "index.html").read_text()
        cls.page = Page()
        cls.page.feed(cls.html)

    def test_document_basics(self):
        self.assertEqual(self.page.html_lang, "en")
        self.assertTrue(self.page.title.strip())
        self.assertIn("width=device-width", self.page.meta["viewport"])
        self.assertTrue(self.page.meta["description"])
        self.assertIn("<noscript>", self.html)

    def test_local_references_resolve(self):
        for ref in self.page.refs:
            if ref.startswith("https://"):
                continue
            self.assertNotRegex(ref, r"^[a-z]+:", ref)  # no http:, javascript:, data:
            if ref.startswith("#"):
                self.assertIn(ref[1:], self.page.ids, ref)
                continue
            # relative to the page, inside site/: Pages serves it under /<repo>/
            self.assertFalse(ref.startswith("/"), ref)
            self.assertNotIn("..", ref.split("/"), ref)
            path = ref.split("#")[0].removeprefix("./")
            if path:
                self.assertTrue((SITE / path).is_file() or path in BUILT, ref)

    def test_fetched_and_linked_registry_files_are_built(self):
        # The page's own data files must be among the Makefile outputs.
        make = (SITE.parent / "Makefile").read_text()
        for built in ("site/catalog.json", "site/schema", "site/catalogs"):
            self.assertIn(built, make)
        for name in ("catalog.json", "schema/v1.schema.json"):
            self.assertIn(name, self.html)
        self.assertIn("fetch('catalog.json')", self.page.script)

    def test_external_urls_are_https_and_noopener(self):
        for url in re.findall(r"""(?:https?|ftp)://[^\s'"<>)]+""", self.html):
            self.assertTrue(url.startswith("https://"), url)
        for m in re.finditer(r'<a [^>]*href="https://[^"]*"[^>]*>', self.html):
            self.assertIn("noopener", m.group(0))

    def test_no_dynamic_html_sinks(self):
        self.assertEqual(self.page.handlers, [])
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML",
                     "document.write", "eval(", "new Function"):
            self.assertNotIn(sink, self.page.script)

    def test_canonical_url_and_snippet_tabs(self):
        self.assertIn(f"var CANON='{CANON}'", self.page.script)
        self.assertIn(f'rel="canonical" href="{CANON}"', self.html)
        for tab in ("WorkspaceImage", "Air-gapped", "curl + jq"):
            self.assertIn(f"t:'{tab}'", self.page.script)

    @unittest.skipUnless(shutil.which("node"), "node not installed: script syntax not checked")
    def test_script_syntax(self):
        with tempfile.TemporaryDirectory() as tmp:
            js = Path(tmp) / "page.js"
            js.write_text(self.page.script)
            run = subprocess.run(["node", "--check", str(js)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)


if __name__ == "__main__":
    unittest.main()
