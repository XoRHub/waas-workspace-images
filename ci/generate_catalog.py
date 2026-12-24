#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pyyaml==6.0.2",
# ]
# ///
"""Emit catalogs/<X.Y>/catalog.yaml — the WaaS picker catalog of the
images this repo publishes, for one release version X.Y.n.

Reuses the core toolkit's manifest discovery (generate_pipeline.py,
located through WAAS_CORE_IMAGES_DIR, default: the sibling checkout) so
the catalog can never drift from the build matrix. Runs after promotion
in release.yml: every entry is `<registry>/<variant>:<version>`, a tag
only — release tags are immutable by construction.

profile/recommended mirror the platform-side doctrine of the core's
HARDENING.md (RECOMMENDATION_STANDARD/RECOMMENDATION_DEV) and are
derived from the variant's `profile:`; recommended.env layers the
manifest's own `env:` hints on top of the smoke:-derived protocol ones.

versions[] lists the current release (the entry's default `image`)
then the same app in earlier minors, HISTORY_MINORS minors in total,
each `waas: ">=<its minor>"`. Earlier minors are read from the published
catalogs (--history-dir, default: <root>/catalogs; release.yml points it
at main's, which the build commit may predate).
"""
from __future__ import annotations

import argparse
import copy
import os
import re
import sys
from pathlib import Path

import yaml

from generate_kasm_catalog import load_previous


def toolkit_dir() -> Path:
    root = Path(os.environ.get("WAAS_CORE_IMAGES_DIR")
                or Path(__file__).resolve().parents[2] / "waas-core-images")
    pipeline = root / ".github" / "actions" / "pipeline"
    if not (pipeline / "generate_pipeline.py").is_file():
        sys.exit(f"core toolkit not found at {pipeline} — clone "
                 "git@github.com:XoRHub/waas-core-images.git next to this repo "
                 "or set WAAS_CORE_IMAGES_DIR")
    return pipeline


sys.path.insert(0, str(toolkit_dir()))
import generate_pipeline as gp  # noqa: E402

API_VERSION = "waas.xorhub.io/catalog/v1"
DEFAULT_REGISTRY = "ghcr.io/" + os.environ.get(
    "GITHUB_REPOSITORY", "XoRHub/waas-workspace-images").lower()
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
MINOR_RE = re.compile(r"^\d+\.\d+$")
# Minors listed in an entry's versions[], the current one included (planned: 3).
HISTORY_MINORS = 2

# variant profile (standard/dev) -> wire Entry.profile.
PROFILE_WIRE_NAME = {"standard": "hardened", "dev": "normal"}

RECOMMENDATION_STANDARD = {
    "podSecurityContext": {
        "runAsNonRoot": True,
        "runAsUser": 1000,
        "fsGroup": 1000,
        "seccompProfile": {"type": "RuntimeDefault"},
    },
    "securityContext": {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
        "readOnlyRootFilesystem": True,
    },
    "volumes": [
        {"name": "tmp", "mountPath": "/tmp"},
    ],
}

# The -dev exceptions: rootfs writable, escalation allowed, and the
# runtime-default capability set kept (an ALL-dropped pod keeps sudo
# dead — a setuid binary regains capabilities only within the bounding set).
RECOMMENDATION_DEV = {
    "podSecurityContext": copy.deepcopy(RECOMMENDATION_STANDARD["podSecurityContext"]),
    "securityContext": {
        "allowPrivilegeEscalation": True,
        "readOnlyRootFilesystem": False,
    },
    "volumes": copy.deepcopy(RECOMMENDATION_STANDARD["volumes"]),
}

# smoke.<protocol> -> EnvHint(s) to surface for it.
_ENV_HINTS_BY_PROTOCOL = {
    "vnc": [
        {
            "name": "WAAS_AUDIO_ENABLED",
            "description": "Enable the unprivileged PulseAudio daemon "
                           "(native protocol on TCP 4713, consumed by "
                           "guacd's VNC client) — boolean '0'/'1'.",
            "protocols": ["vnc"],
            "default": "1",
        },
    ],
}


def env_hints(smoke: dict) -> list[dict]:
    hints: list[dict] = []
    for protocol, protocol_hints in _ENV_HINTS_BY_PROTOCOL.items():
        if smoke.get(protocol):
            hints.extend(copy.deepcopy(protocol_hints))
    return hints


def merge_hints(protocol_hints: list[dict], manifest_hints: list[dict]) -> list[dict]:
    """Manifest hints layered on the protocol ones: a same-name hint
    replaces in place (order kept), a new name is appended."""
    by_name = {h["name"]: h for h in protocol_hints}
    order = [h["name"] for h in protocol_hints]
    for h in manifest_hints:
        if h["name"] not in by_name:
            order.append(h["name"])
        by_name[h["name"]] = copy.deepcopy(h)
    return [by_name[n] for n in order]


def recommended_for(v: dict) -> dict:
    base = RECOMMENDATION_DEV if v["profile"] == "dev" else RECOMMENDATION_STANDARD
    recommended = copy.deepcopy(base)
    hints = merge_hints(env_hints(v["smoke"]), v.get("env", []))
    if hints:
        recommended["env"] = hints
    return recommended


def humanize(name: str) -> str:
    """Fallback displayName from a variant id ("ubuntu-desktop-noble" ->
    "Ubuntu Desktop Noble"). Branding an id renders badly gets an
    explicit displayName: in its manifest, never a dictionary here."""
    return " ".join(w.capitalize() for w in re.split(r"[-_]+", name) if w)


def output_path(version: str) -> Path:
    return Path("catalogs") / version.rsplit(".", 1)[0] / "catalog.yaml"


def version_item(version: str, image: str, minor: str) -> dict:
    # No upper bound: a later waas' compatibility is unknown, and waas would flag the image incompatible.
    return {"version": version, "image": image, "waas": f">={minor}"}


def previous_versions(history_dir: Path, version: str) -> dict[str, list[dict]]:
    """app -> versions[] items of the minors before `version`'s, newest
    first, at most HISTORY_MINORS - 1 per app, read from the published
    <history_dir>/<M.m>/catalog.yaml (each holds that minor's latest
    patch). Per app, so a gap or an app missing from a minor falls back
    to the next lower minor that has it. A missing or garbled file, or an
    entry without app/image/version, is skipped: history never fails a
    release."""
    current = tuple(int(p) for p in version.split(".")[:2])
    minors = sorted(
        ((tuple(int(p) for p in d.name.split(".")), d)
         for d in (history_dir.iterdir() if history_dir.is_dir() else [])
         if MINOR_RE.match(d.name)),
        reverse=True)
    out: dict[str, list[dict]] = {}
    for minor, d in minors:
        if minor >= current:
            continue
        for app, e in load_previous(d / "catalog.yaml").items():
            image, ver = e.get("image"), e.get("version")
            items = out.setdefault(app, [])
            if isinstance(image, str) and isinstance(ver, str) \
                    and len(items) < HISTORY_MINORS - 1:
                items.append(version_item(ver, image, d.name))
    return out


def catalog(variants: dict[str, dict], registry: str, version: str,
            history_dir: Path | None = None) -> dict:
    if not VERSION_RE.match(version):
        sys.exit(f"version must be X.Y.Z, got {version!r}")
    history = previous_versions(history_dir, version) if history_dir else {}
    minor = version.rsplit(".", 1)[0]
    images = []
    for name, v in sorted(variants.items()):
        entry = {
            "image": f"{registry}/{name}:{version}",
            # Workspace OS family, not the build distro.
            "os": "linux",
            "app": name,
            "version": version,
        }
        if v["icon"]:
            entry["icon"] = v["icon"]
        entry["displayName"] = v["displayName"] or humanize(name)
        if v["description"]:
            entry["description"] = v["description"]
        # From the build matrix: the catalog cannot claim an arch the
        # pipeline does not build. Empty = unknown, field omitted.
        if v["archs"]:
            entry["architectures"] = [a.split("/", 1)[-1] for a in v["archs"]]
        entry["profile"] = PROFILE_WIRE_NAME[v["profile"]]
        entry["recommended"] = recommended_for(v)
        # The current release first: it is the entry's default `image`.
        entry["versions"] = [version_item(version, entry["image"], minor),
                             *history.get(name, [])]
        images.append(entry)
    return {"apiVersion": API_VERSION, "images": images}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True, help="release version X.Y.Z")
    parser.add_argument("--registry", default=DEFAULT_REGISTRY)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, default=None,
                        help="default: catalogs/<X.Y>/catalog.yaml")
    parser.add_argument("--history-dir", type=Path, default=None,
                        help="published catalogs/ to read earlier minors from "
                             "(default: <root>/catalogs)")
    args = parser.parse_args()

    root = args.root.resolve()
    cfg = gp.load_config(root)
    variants = gp.flatten_variants(gp.load_manifests(root, cfg["layers"]), cfg)
    out = catalog(variants, args.registry, args.version,
                  args.history_dir or root / "catalogs")

    out_path = args.output or root / output_path(args.version)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        yaml.safe_dump(out, sort_keys=False, width=120, allow_unicode=True))
    print(f"generated {out_path} with {len(out['images'])} image(s)")


if __name__ == "__main__":
    main()
