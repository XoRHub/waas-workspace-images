"""Drift guard between site/api.html and the vendored schema
(ci/schema/v1.schema.json): the reference tables of the page
(`<table data-schema="<$def>">`, first column the `<code>` field name,
second the type, third yes/no for required) must list exactly the schema's
properties, types and required fields, so a field added to or removed from the
schema fails here until the page says so. Stdlib only."""
import json
import unittest
from html.parser import HTMLParser
from pathlib import Path

from test_site import SITE

SCHEMA = json.loads((SITE.parent / "ci" / "schema" / "v1.schema.json").read_text())
# The root object is documented as the "File" table.
DEFS = {"File": SCHEMA, **SCHEMA["$defs"]}
# $defs deliberately documented in prose or by link to the schema, not field by field.
# Entry fields in the same situation: not in any table, so not in the page at all.
UNDOCUMENTED_FIELDS = {("Entry", "kasmvnc"): "family-specific hint, outside this page's scope"}
# Enum values deliberately not shown in a Type cell.
UNSHOWN_ENUM = {"kasmvnc": "family-specific hint, outside this page's scope"}
UNDOCUMENTED = {
    "KasmVNCInfo": "family-specific hint, outside this page's scope",
    "PodSecurityContext": "Kubernetes-shaped, deep structure: see the schema",
    "SecurityContext": "Kubernetes-shaped, deep structure: see the schema",
    "AppArmorProfile": "Kubernetes-shaped, deep structure: see the schema",
    "Capabilities": "Kubernetes-shaped, deep structure: see the schema",
    "SELinuxOptions": "Kubernetes-shaped, deep structure: see the schema",
    "SeccompProfile": "Kubernetes-shaped, deep structure: see the schema",
    "Sysctl": "Kubernetes-shaped, deep structure: see the schema",
    "WindowsSecurityContextOptions": "Kubernetes-shaped, deep structure: see the schema",
}


class Tables(HTMLParser):
    """{data-schema: {field: required}} from the reference tables."""

    def __init__(self):
        super().__init__()
        self.tables, self._t, self._row, self._cell = {}, None, None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table" and "data-schema" in a:
            self._t = self.tables.setdefault(a["data-schema"], [])
        elif self._t is not None and tag == "tr":
            self._row = []
        elif self._row is not None and (tag == "td" or (tag == "th" and a.get("scope") == "row")):
            self._cell = ""

    def handle_endtag(self, tag):
        if tag == "table":
            self._t = None
        elif tag == "tr" and self._row:
            self._t.append(self._row)
            self._row = None
        elif tag in ("td", "th") and self._cell is not None:
            self._row.append(self._cell.strip())
            self._cell = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell += data


def expected_type(prop):
    """(base, enum values) of a schema property, as a Type cell spells them."""
    if "$ref" in prop:
        return prop["$ref"].rsplit("/", 1)[1], []
    if prop["type"] == "array":
        base, values = expected_type(prop["items"])
        return f"array of {base}", values
    return prop["type"], [v for v in prop.get("enum", []) if v]


class ApiPageMatchesSchema(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        parser = Tables()
        parser.feed((SITE / "api.html").read_text())
        cls.tables = parser.tables

    def test_every_def_is_documented_or_allowed(self):
        for name in DEFS:
            self.assertTrue(name in self.tables or name in UNDOCUMENTED,
                            f"{name}: add a data-schema table to api.html or allow-list it")
        for name in self.tables:
            self.assertIn(name, DEFS, f"table {name} is not in the schema")
        for name in UNDOCUMENTED:
            self.assertIn(name, DEFS, f"{name} allow-listed but gone from the schema")
            self.assertNotIn(name, self.tables, f"{name} is allow-listed yet documented")

    def test_fields_match_schema(self):
        for name, rows in self.tables.items():
            with self.subTest(name):
                documented = [r[0] for r in rows]
                self.assertEqual(len(documented), len(set(documented)), "duplicate row")
                skipped = {f for d, f in UNDOCUMENTED_FIELDS if d == name}
                self.assertEqual(set(documented), set(DEFS[name]["properties"]) - skipped)

    def test_allow_listed_fields_still_exist(self):
        for d, f in UNDOCUMENTED_FIELDS:
            self.assertIn(f, DEFS[d]["properties"], f"{d}.{f} allow-listed but gone")

    def test_types_match_schema(self):
        for name, rows in self.tables.items():
            for field, cell, *_ in rows:
                with self.subTest(f"{name}.{field}"):
                    base, values = expected_type(DEFS[name]["properties"][field])
                    got, _, listed = cell.partition(": ")
                    shown = set(listed.split(", ")) if listed else set()
                    self.assertEqual(got, base)
                    self.assertLessEqual(shown, set(values), "value not in the schema enum")
                    self.assertLessEqual(set(values) - shown, set(UNSHOWN_ENUM), "enum value undocumented")
                    self.assertEqual(bool(values), bool(shown), "enum values missing or invented")

    def test_required_matches_schema(self):
        for name, rows in self.tables.items():
            with self.subTest(name):
                required = {r[0] for r in rows if r[2] == "yes"}
                self.assertTrue(all(r[2] in ("yes", "no") for r in rows))
                self.assertEqual(required, set(DEFS[name].get("required", [])))

    def test_parser_reads_a_table(self):
        p = Tables()
        p.feed('<table data-schema="X"><tr><th>Field</th></tr>'
               '<tr><td><code>a</code></td><td>string</td><td>yes</td><td>m <code>b</code></td></tr></table>')
        self.assertEqual(p.tables, {"X": [["a", "string", "yes", "m b"]]})
        p = Tables()
        p.feed('<table data-schema="Y"><tr><th scope="row"><code>a</code></th><td>string</td></tr></table>')
        self.assertEqual(p.tables, {"Y": [["a", "string"]]})


if __name__ == "__main__":
    unittest.main()
