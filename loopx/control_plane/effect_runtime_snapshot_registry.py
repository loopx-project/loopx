"""Shared local snapshot transport manifest discovery for Python effect runtime clients."""
from __future__ import annotations

import json
from pathlib import Path

ROOT_SNAPSHOT_MANIFEST = "effect_runtime_snapshot_methods.json"
DOMAIN_SNAPSHOT_MANIFEST = "effect_snapshot_methods.json"


def load_local_snapshot_methods(root: Path | None = None) -> frozenset[str]:
    """Load root and domain-owned snapshot method declarations, failing closed on duplicates."""
    base = Path(__file__).resolve().parent if root is None else Path(root).resolve()
    manifests: list[tuple[str, Path]] = []
    root_manifest = base / ROOT_SNAPSHOT_MANIFEST
    if root_manifest.is_file():
        manifests.append((ROOT_SNAPSHOT_MANIFEST, root_manifest))
    for child in sorted(base.iterdir(), key=lambda entry: entry.name):
        if child.name in {"__pycache__", "node_modules"} or not child.is_dir():
            continue
        candidate = child / DOMAIN_SNAPSHOT_MANIFEST
        if candidate.is_file():
            manifests.append((f"{child.name}/{DOMAIN_SNAPSHOT_MANIFEST}", candidate))
    declared: set[str] = set()
    for label, manifest_path in manifests:
        parsed = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(parsed, list):
            raise ValueError(f"{label} must be a JSON array of method names")
        for item in parsed:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"{label} entries must be non-empty strings")
            if item in declared:
                raise ValueError(f"duplicate local snapshot method declaration: {item} ({label})")
            declared.add(item)
    return frozenset(declared)
