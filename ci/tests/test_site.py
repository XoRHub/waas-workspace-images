"""Static checks of the GitHub Pages site (site/index.html, site/api.html and
their shared site.css / theme.js / site.js): each page parses, every local
reference resolves to a tracked asset or to a file `make registry` produces,
no inline handlers / dynamic-HTML sinks, https-only external URLs, and every
script is syntactically valid (node --check, skipped when node is absent).
Offline, stdlib only; no layout testing. The API page's drift guard against
the schema is test_api_page.py."""
import re
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

SITE = Path(__file__).resolve().parents[2] / "site"
CANON = "https://xorhub.github.io/waas-workspace-images/"
PAGES = {"index.html": CANON, "api.html": CANON + "api.html"}
ASSETS = ("site.css", "theme.js", "site.js")
# Files and directories the `registry` target of the Makefile writes in site/.
BUILT = {"catalog.json", "schema/v1.schema.json", "catalogs"}


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs, self.ids, self.handlers = [], set(), []
        self.meta, self.title, self.html_lang = {}, "", None
        self.script, self._in = "", None
        self.current, self.hrefs, self.canonical = [], set(), None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "html":
            self.html_lang = a.get("lang")
        if tag == "meta" and "name" in a:
            self.meta[a["name"]] = a.get("content", "")
        if tag == "link" and a.get("rel") == "canonical":
            self.canonical = a.get("href")
        if tag == "a" and "href" in a:
            self.hrefs.add(a["href"])
            if a.get("aria-current") == "page":
                self.current.append(a["href"])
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


def parse(name):
    html = (SITE / name).read_text()
    page = Page()
    page.feed(html)
    return html, page


class SitePages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = {name: parse(name) for name in PAGES}
        cls.assets = {name: (SITE / name).read_text() for name in ASSETS}

    def test_document_basics(self):
        for name, (_, page) in self.pages.items():
            with self.subTest(name):
                self.assertEqual(page.html_lang, "en")
                self.assertTrue(page.title.strip())
                self.assertIn("width=device-width", page.meta["viewport"])
                self.assertTrue(page.meta["description"])
                self.assertEqual(page.canonical, PAGES[name])
        self.assertIn("<noscript>", self.pages["index.html"][0])

    def test_local_references_resolve(self):
        refs = [(name, ref, page.ids) for name, (_, page) in self.pages.items() for ref in page.refs]
        urls = re.findall(r"""url\(\s*['"]?([^'")\s]+)""", self.assets["site.css"])
        refs += [("site.css", url, set()) for url in urls if not url.startswith(("data:", "#"))]
        for name, ref, ids in refs:
            with self.subTest(name, ref=ref):
                if ref.startswith("https://"):
                    continue
                self.assertNotRegex(ref, r"^[a-z]+:", ref)  # no http:, javascript:, data:
                if ref.startswith("#"):
                    self.assertIn(ref[1:], ids, ref)
                    continue
                # relative to the page, inside site/: Pages serves it under /<repo>/
                self.assertFalse(ref.startswith("/"), ref)
                self.assertNotIn("..", ref.split("/"), ref)
                path = ref.split("#")[0].removeprefix("./")
                if path:
                    self.assertTrue((SITE / path).is_file() or path in BUILT, ref)

    def test_shared_assets_and_navbar(self):
        for name, (html, page) in self.pages.items():
            with self.subTest(name):
                for asset in ASSETS:
                    self.assertIn(asset, page.refs)
                # the pre-paint theme script is a synchronous script of <head>
                head = html.split("</head>")[0]
                self.assertIn('<script src="theme.js"></script>', head)
                self.assertIn('id="theme"', html)
                # both pages link each other, and the current one is marked
                self.assertTrue({"api.html", "./"} <= page.hrefs)
                self.assertEqual(page.current, ["./" if name == "index.html" else name])

    def test_external_urls_are_https_and_noopener(self):
        texts = [html for html, _ in self.pages.values()] + list(self.assets.values())
        for text in texts:
            for url in re.findall(r"""(?:https?|ftp)://[^\s'"<>)]+""", text):
                self.assertTrue(url.startswith("https://"), url)
        for html, _ in self.pages.values():
            for m in re.finditer(r'<a [^>]*href="https://[^"]*"[^>]*>', html):
                self.assertIn("noopener", m.group(0))

    def test_no_dynamic_html_sinks(self):
        for name, (_, page) in self.pages.items():
            self.assertEqual(page.handlers, [], name)
        scripts = [p.script for _, p in self.pages.values()]
        scripts += [self.assets["theme.js"], self.assets["site.js"]]
        for script in scripts:
            for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML",
                         "document.write", "eval(", "new Function"):
                self.assertNotIn(sink, script)

    def test_index_fetches_built_registry_files(self):
        # The page's own data files must be among the Makefile outputs.
        html, page = self.pages["index.html"]
        make = (SITE.parent / "Makefile").read_text()
        for built in ("site/catalog.json", "site/schema", "site/catalogs"):
            self.assertIn(built, make)
        for name in ("catalog.json", "schema/v1.schema.json"):
            self.assertIn(name, html)
        self.assertIn("fetch('catalog.json')", page.script)

    def test_index_canonical_url_and_snippet_tabs(self):
        _, page = self.pages["index.html"]
        self.assertIn(f"var CANON='{CANON}'", page.script)
        for tab in ("WorkspaceImage", "Air-gapped", "curl + jq"):
            self.assertIn(f"t:'{tab}'", page.script)

    @unittest.skipUnless(shutil.which("node"), "node not installed: script syntax not checked")
    def test_script_syntax(self):
        scripts = {"index.js": self.pages["index.html"][1].script,
                   "theme.js": self.assets["theme.js"], "site.js": self.assets["site.js"]}
        with tempfile.TemporaryDirectory() as tmp:
            for name, code in scripts.items():
                js = Path(tmp) / name
                js.write_text(code)
                run = subprocess.run(["node", "--check", str(js)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, f"{name}: {run.stderr}")


if __name__ == "__main__":
    unittest.main()
