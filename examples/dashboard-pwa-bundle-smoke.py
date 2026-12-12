#!/usr/bin/env python3
"""Verify dashboard source assets and shipped bundles expose the PWA contract."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from examples.legacy_dashboard_paths import legacy_dashboard_dir  # noqa: E402

ROOT_SOURCE = legacy_dashboard_dir(REPO_ROOT)
ROOT_BUNDLE = ROOT_SOURCE / "dist"
CHAT_BUNDLE = REPO_ROOT / "loopx" / "web" / "chat"


def assert_pwa_contract(
    label: str,
    *,
    index: Path,
    asset_root: Path,
    manifest_href: str,
    favicon_href: str,
) -> None:
    assert index.is_file(), f"{label}: missing {index}"
    index_text = index.read_text(encoding="utf-8")
    assert f'<link rel="manifest" href="{manifest_href}" />' in index_text, (
        f"{label}: index does not reference {manifest_href}"
    )
    assert f'href="{favicon_href}"' in index_text, (
        f"{label}: index does not reference {favicon_href}"
    )

    favicon_path = asset_root / "favicon.svg"
    manifest_path = asset_root / "manifest.webmanifest"
    icon_192 = asset_root / "pwa" / "icon-192.png"
    icon_512 = asset_root / "pwa" / "icon-512.png"
    assert favicon_path.is_file(), f"{label}: missing {favicon_path}"
    assert "<svg" in favicon_path.read_text(encoding="utf-8"), (
        f"{label}: {favicon_path} is not valid SVG"
    )
    assert manifest_path.is_file(), f"{label}: missing {manifest_path}"
    assert icon_192.is_file(), f"{label}: missing {icon_192}"
    assert icon_512.is_file(), f"{label}: missing {icon_512}"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["display"] == "standalone", manifest
    assert manifest["start_url"] == "./", manifest
    assert manifest["scope"] == "./", manifest
    assert [icon["src"] for icon in manifest["icons"]] == [
        "pwa/icon-192.png",
        "pwa/icon-512.png",
    ], manifest


def assert_pwa_bundle(
    label: str, bundle: Path, manifest_href: str, favicon_href: str
) -> None:
    assert_pwa_contract(
        label,
        index=bundle / "index.html",
        asset_root=bundle,
        manifest_href=manifest_href,
        favicon_href=favicon_href,
    )


def assert_bounded_chat_assets() -> None:
    retention = json.loads(
        (CHAT_BUNDLE / "asset-retention.json").read_text(encoding="utf-8")
    )
    assert retention["schema_version"] == "loopx_chat_asset_retention_v1"
    generations = retention["generations"]
    assert 1 <= len(generations) <= 2, generations
    retained = {asset for generation in generations for asset in generation}
    referenced = set(
        re.findall(
            r'(?:src|href)="/chat/(assets/[^"]+)"',
            (CHAT_BUNDLE / "index.html").read_text(encoding="utf-8"),
        )
    )
    assert referenced <= set(generations[0]), (referenced, generations[0])
    assert retained == {
        f"assets/{path.name}" for path in (CHAT_BUNDLE / "assets").iterdir()
    }
    assert all((CHAT_BUNDLE / asset).is_file() for asset in retained)


def main() -> int:
    # The full-public suite builds Chat before running this smoke. The separate
    # frontstage job builds the root site; validate that optional local output
    # when present, and always require the delivered Chat bundle.
    assert_pwa_contract(
        "root dashboard source",
        index=ROOT_SOURCE / "index.html",
        asset_root=ROOT_SOURCE / "public",
        manifest_href="manifest.webmanifest",
        favicon_href="favicon.svg",
    )
    assert_pwa_contract(
        "chat dashboard source",
        index=ROOT_SOURCE / "chat" / "index.html",
        asset_root=ROOT_SOURCE / "public",
        manifest_href="/chat/manifest.webmanifest",
        favicon_href="/chat/favicon.svg",
    )
    if ROOT_BUNDLE.is_dir():
        assert_pwa_bundle(
            "root dashboard bundle",
            ROOT_BUNDLE,
            "manifest.webmanifest",
            "favicon.svg",
        )
    assert_pwa_bundle(
        "chat dashboard",
        CHAT_BUNDLE,
        "/chat/manifest.webmanifest",
        "/chat/favicon.svg",
    )
    assert_bounded_chat_assets()
    print("dashboard-pwa-bundle-smoke ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
