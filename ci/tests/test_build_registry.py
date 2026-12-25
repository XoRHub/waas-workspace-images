"""Tests for ci/build_registry.py over temporary catalogs/ trees: the
merge by app across minors, versions[] union/dedupe/order, best-effort
skipping, determinism, and schema validity of the output (through
ci/validate_catalog.py). Also a sanity run on the repo's real catalogs.
stdlib unittest only."""
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

import yaml

CI = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CI))
import build_registry as br  # noqa: E402
import validate_catalog as vc  # noqa: E402

SCHEMA = json.loads(vc.SCHEMA_PATH.read_text())
REG = "ghcr.io/xorhub/waas-workspace-images"
UPDATED = "2026-01-01T00:00:00Z"


def entry(app, version, **extra):
    return {"image": f"{REG}/{app}:{version}", "os": "linux", "app": app,
            "version": version, "displayName": f"{app} {version}", **extra}


class BuildRegistry(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, minor, content, name="catalog.yaml"):
        path = self.root / "catalogs" / minor / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else yaml.safe_dump(
            {"apiVersion": br.API_VERSION, "images": content}))

    def build(self):
        with redirect_stderr(io.StringIO()) as err:
            out = br.registry(self.root / "catalogs", UPDATED)
        self.stderr = err.getvalue()
        self.assertEqual(vc.validate(out, SCHEMA), [])
        return out

    def by_app(self, out):
        return {e["app"]: e for e in out["images"]}

    def test_merge_newest_wins_and_versions_union(self):
        self.write("0.9", [entry("firefox", "0.9.1", icon="new")])
        self.write("0.10", [entry("firefox", "0.10.0", icon="newest", versions=[
            {"version": "0.10.0", "image": f"{REG}/firefox:0.10.0", "waas": ">=0.10"},
            {"version": "0.9.1", "image": f"{REG}/firefox:0.9.1", "waas": ">=0.9"}])])
        self.write("0.8", [entry("firefox", "0.8.3", icon="old")])
        out = self.build()
        self.assertEqual(out["apiVersion"], br.API_VERSION)
        self.assertEqual(out["updated"], UPDATED)
        self.assertEqual(out["homepage"], br.HOMEPAGE)
        ff = self.by_app(out)["firefox"]
        # 0.10 > 0.9 numerically, not lexically.
        self.assertEqual(ff["icon"], "newest")
        self.assertEqual(ff["image"], f"{REG}/firefox:0.10.0")
        self.assertEqual(ff["versions"], [
            {"version": "0.10.0", "image": f"{REG}/firefox:0.10.0", "waas": ">=0.10"},
            {"version": "0.9.1", "image": f"{REG}/firefox:0.9.1", "waas": ">=0.9"},
            {"version": "0.8.3", "image": f"{REG}/firefox:0.8.3", "waas": ">=0.8"}])

    def test_app_missing_from_a_minor_and_only_in_an_old_minor(self):
        self.write("0.4", [entry("firefox", "0.4.2"), entry("legacy", "0.4.2")])
        self.write("0.5", [entry("chrome", "0.5.0")])
        self.write("0.6", [entry("firefox", "0.6.1")])
        apps = self.by_app(self.build())
        self.assertEqual(sorted(apps), ["chrome", "firefox", "legacy"])
        self.assertEqual([v["version"] for v in apps["firefox"]["versions"]],
                         ["0.6.1", "0.4.2"])
        self.assertEqual(apps["legacy"]["image"], f"{REG}/legacy:0.4.2")
        for e in apps.values():
            self.assertIn(e["image"], {v["image"] for v in e["versions"]})

    def test_same_version_different_images_both_kept_ordered_by_image(self):
        self.write("0.4", [entry("firefox", "0.4.0", versions=[
            {"version": "0.4.0", "image": "docker.io/a/firefox:0.4.0"}])])
        versions = self.by_app(self.build())["firefox"]["versions"]
        self.assertEqual([v["image"] for v in versions],
                         [f"{REG}/firefox:0.4.0", "docker.io/a/firefox:0.4.0"])

    def test_item_fields_preserved_and_completed_on_dedupe(self):
        # The newest source of an item wins; an older one only fills gaps.
        self.write("0.5", [entry("firefox", "0.5.0", versions=[
            {"version": "0.5.0", "image": f"{REG}/firefox:0.5.0", "waas": ">=0.5",
             "digest": "sha256:" + "b" * 64, "channel": "stable",
             "releasedAt": "2026-02-01T00:00:00Z", "architectures": ["amd64"]},
            {"version": "0.4.0", "image": f"{REG}/firefox:0.4.0", "waas": ">=0.4",
             "channel": "edge"}])])
        self.write("0.4", [entry("firefox", "0.4.0", versions=[
            {"version": "0.4.0", "image": f"{REG}/firefox:0.4.0", "waas": ">=0.4",
             "channel": "stable", "deprecated": True}])])
        v5, v4 = self.by_app(self.build())["firefox"]["versions"]
        self.assertEqual(v5["digest"], "sha256:" + "b" * 64)
        self.assertEqual((v5["channel"], v5["releasedAt"], v5["architectures"]),
                         ("stable", "2026-02-01T00:00:00Z", ["amd64"]))
        self.assertEqual((v4["channel"], v4["deprecated"]), ("edge", True))

    def test_bad_files_and_entries_skipped_with_warning(self):
        self.write("0.4", "images: [unclosed")
        self.write("0.5", "- just\n- a list\n")
        (self.root / "catalogs" / "0.6").mkdir(parents=True)  # no catalog.yaml
        self.write("0.7", [entry("firefox", "0.7.0"), {"app": "noimage"},
                           "not-a-mapping", {"image": f"{REG}/noapp:0.7.0"}])
        out = self.build()
        self.assertEqual([e["app"] for e in out["images"]], ["firefox"])
        for minor in ("0.4", "0.5", "0.6"):
            self.assertIn(f"{minor}/catalog.yaml", self.stderr)
        self.assertIn("noimage", self.stderr)

    def test_kasm_catalog_and_non_minor_dirs_ignored(self):
        self.write("0.4", [entry("firefox", "0.4.0")])
        self.write("0.4", [entry("terminal", "1.19.0")], name="catalog-kasmweb.yaml")
        self.write("schema", [entry("bogus", "9.9.9")])
        self.write("0.4.1", [entry("bogus", "9.9.9")])
        (self.root / "catalogs" / "README").write_text("not a dir")
        out = self.build()
        self.assertEqual([e["app"] for e in out["images"]], ["firefox"])

    def test_no_catalogs_dir_is_an_empty_valid_registry(self):
        self.assertEqual(self.build()["images"], [])

    def test_app_absent_from_newest_minor_is_deprecated(self):
        self.write("0.4", [entry("firefox", "0.4.2"), entry("legacy", "0.4.2",
                    versions=[{"version": "0.3.1", "image": f"{REG}/legacy:0.3.1",
                               "waas": ">=0.3", "channel": "stable"}])])
        self.write("0.5", [entry("firefox", "0.5.0")])
        # Only a kasm catalog: 0.6 is not the newest minor.
        self.write("0.6", [entry("terminal", "1.19.0")], name="catalog-kasmweb.yaml")
        apps = self.by_app(self.build())
        self.assertEqual(apps["legacy"]["versions"], [
            {"version": "0.4.2", "image": f"{REG}/legacy:0.4.2", "waas": ">=0.4",
             "deprecated": True},
            {"version": "0.3.1", "image": f"{REG}/legacy:0.3.1", "waas": ">=0.3",
             "channel": "stable", "deprecated": True}])
        self.assertEqual(apps["legacy"]["image"], f"{REG}/legacy:0.4.2")
        self.assertTrue(all("deprecated" not in v for v in apps["firefox"]["versions"]))

    def test_overlapping_history_keeps_both_default_from_newest(self):
        self.write("0.7", [entry("firefox", "0.7.2")])
        self.write("0.8", [entry("firefox", "0.8.0", versions=[
            {"version": "0.8.0", "image": f"{REG}/firefox:0.8.0", "waas": ">=0.8"},
            {"version": "0.7.1", "image": f"{REG}/firefox:0.7.1", "waas": ">=0.7"}])])
        ff = self.by_app(self.build())["firefox"]
        self.assertEqual(ff["image"], f"{REG}/firefox:0.8.0")
        self.assertEqual([v["version"] for v in ff["versions"]],
                         ["0.8.0", "0.7.2", "0.7.1"])

    def cli(self):
        return subprocess.run([sys.executable, str(CI / "build_registry.py"),
                               "--root", str(self.root), "--updated", UPDATED],
                              capture_output=True, text=True)

    def test_cli_empty_registry_fails_without_writing(self):
        out = self.root / "site" / "catalog.json"
        run = self.cli()  # no catalogs/ at all
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("empty registry", run.stderr)
        self.assertFalse(out.exists())
        out.parent.mkdir()
        out.write_text("previous")
        self.write("0.4", [entry("terminal", "1.19.0")], name="catalog-kasmweb.yaml")
        self.assertNotEqual(self.cli().returncode, 0)
        self.assertEqual(out.read_text(), "previous")

    def test_cli_deterministic_bytes(self):
        self.write("0.4", [entry("zeta", "0.4.0"), entry("alpha", "0.4.0")])
        self.write("0.5", [entry("alpha", "0.5.0")])
        first = self.cli()
        self.assertEqual(first.returncode, 0, first.stderr)
        a = (self.root / "site" / "catalog.json").read_bytes()
        self.assertEqual(self.cli().returncode, 0)
        self.assertEqual(a, (self.root / "site" / "catalog.json").read_bytes())
        self.assertTrue(a.endswith(b"}\n"))
        self.assertIn("2 app(s), 3 version(s)", first.stdout)
        out = json.loads(a)
        self.assertEqual([e["app"] for e in out["images"]], ["alpha", "zeta"])
        self.assertEqual(vc.validate(out, SCHEMA), [])

    def test_real_catalogs(self):
        catalogs = CI.parent / "catalogs"
        if not (catalogs / "0.8" / "catalog.yaml").is_file():
            self.skipTest("repo catalogs not present")
        out = br.registry(catalogs, UPDATED)
        self.assertEqual(vc.validate(out, SCHEMA), [])
        apps = self.by_app(out)
        # Frozen 0.4: every app of 0.4 must survive the merge.
        self.assertLessEqual(set(br.load_previous(catalogs / "0.4" / "catalog.yaml")),
                             set(apps))
        self.assertIn(f"{REG}/firefox:0.4.2",
                      {v["image"] for v in apps["firefox"]["versions"]})
        newest = br.load_previous(br.minors(catalogs)[0] / "catalog.yaml")
        for app, e in apps.items():
            if app in newest:
                self.assertEqual(e["version"], newest[app]["version"], app)
            # Dropped from the newest minor: deprecated, all items.
            self.assertEqual({v.get("deprecated", False) for v in e["versions"]},
                             {app not in newest}, app)


if __name__ == "__main__":
    unittest.main()
