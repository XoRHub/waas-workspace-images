#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pyyaml==6.0.2",
# ]
# ///
"""Emit site/catalog.json — the unified registry of the latest patch of
every published minor of every image this repo builds (each minor's
catalog.yaml keeps only that minor's latest patch), served by GitHub Pages at
https://xorhub.github.io/waas-workspace-images/catalog.json (pages.yml).

Derived only, never a source: it merges the committed per-minor
<root>/catalogs/<M.m>/catalog.yaml files, which stay generated one per
minor by release.yml (generate_catalog.py) and stay the contract of
already-deployed waas charts on raw.githubusercontent.com.
catalog-kasmweb.yaml is a different catalog and is not merged.

Merged by `app`: the entry-level fields come from the newest minor that
has the app (so `image` is the newest stable default); versions[] is the
union of every minor's own versions[] and that minor's current release
(`waas: ">=<minor>"`, as generate_catalog.py writes it), deduplicated by
(version, image) — a duplicate keeps the fields its newest source has
and borrows only the missing ones — newest first by (semver, image).
An app absent from the newest minor that has a catalog.yaml stays listed
so existing templates keep resolving, flagged `deprecated: true` on every
version item.
A missing/garbled file or an entry without app/image/version is skipped
with a warning (load_previous' doctrine); that is parsing only: version
items are copied verbatim, so one that violates the vendored schema fails
the build at the validation step (fail closed). An empty registry fails
too. Output is deterministic (sorted keys) given --updated.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from generate_kasm_catalog import load_previous

API_VERSION = "waas.xorhub.io/catalog/v1"
HOMEPAGE = "https://xorhub.github.io/waas-workspace-images/"
MINOR_RE = re.compile(r"^\d+\.\d+$")


def semver(version: str) -> tuple[int, ...]:
    # A non-numeric part sorts as 0 rather than failing the build.
    # shortcut: pre-release tags (X.Y.Z-rc1) are not ordered, unreachable
    # today (generate_catalog enforces X.Y.Z); upgrade if catalogs ever
    # carry pre-releases.
    return tuple(int(p) if p.isdigit() else 0 for p in version.split("."))


def minors(catalogs_dir: Path) -> list[Path]:
    """The <M.m> directories, newest first."""
    dirs = [d for d in (catalogs_dir.iterdir() if catalogs_dir.is_dir() else [])
            if d.is_dir() and MINOR_RE.match(d.name)]
    return sorted(dirs, key=lambda d: semver(d.name), reverse=True)


def registry(catalogs_dir: Path, updated: str) -> dict:
    entries: dict[str, dict] = {}
    versions: dict[str, dict[tuple[str, str], dict]] = {}
    latest = None  # the newest minor with a readable catalog.yaml
    current: set[str] = set()  # its apps; any other app is deprecated
    for d in minors(catalogs_dir):
        path = d / "catalog.yaml"
        previous = load_previous(path)
        if not previous:
            print(f"warning: {path}: missing, garbled or empty, skipped",
                  file=sys.stderr)
        elif latest is None:
            latest = d.name
        for app, e in previous.items():
            image, ver = e.get("image"), e.get("version")
            if not (isinstance(image, str) and isinstance(ver, str)):
                print(f"warning: {path}: {app}: no image/version, skipped",
                      file=sys.stderr)
                continue
            entries.setdefault(app, e)
            if d.name == latest:
                current.add(app)
            items = versions.setdefault(app, {})
            own = e.get("versions") if isinstance(e.get("versions"), list) else []
            # The minor's own items first: they may carry digest/releasedAt.
            # The release item inlines generate_catalog.version_item: keep in sync.
            for v in [*own, {"version": ver, "image": image, "waas": f">={d.name}"}]:
                if isinstance(v, dict) and isinstance(v.get("version"), str) \
                        and isinstance(v.get("image"), str):
                    key = (v["version"], v["image"])
                    items[key] = {**v, **items.get(key, {})}
    images = []
    for app in sorted(entries):
        ordered = sorted(versions[app].items(),
                         key=lambda kv: (semver(kv[0][0]), kv[0][1]), reverse=True)
        items = [v if app in current else {**v, "deprecated": True}
                 for _, v in ordered]
        images.append({**entries[app], "versions": items})
    return {"apiVersion": API_VERSION, "name": "WaaS workspace images",
            "homepage": HOMEPAGE, "updated": updated, "images": images}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, default=Path("site/catalog.json"),
                        help="relative to --root (default: site/catalog.json)")
    parser.add_argument("--updated", default=None,
                        help="header timestamp (default: now, UTC)")
    args = parser.parse_args()

    updated = args.updated or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = registry(args.root / "catalogs", updated)
    if not out["images"]:
        sys.exit(f"error: no image under {args.root / 'catalogs'}: "
                 "refusing to publish an empty registry")
    out_path = args.root / args.output
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2, sort_keys=True,
                                   ensure_ascii=False) + "\n", encoding="utf-8")
    count = sum(len(e["versions"]) for e in out["images"])
    print(f"generated {out_path} with {len(out['images'])} app(s), {count} version(s)")


if __name__ == "__main__":
    main()
