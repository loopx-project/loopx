"""Regression coverage for packaging the vendored agent-lark-ui runtime assets."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
LARK_PACKAGE = ROOT / "packages/loopx-lark"
VENDOR_DIR = LARK_PACKAGE / "src/vendor/agent-lark-ui"
VENDOR_FILES = (
    "LICENSE",
    "hitl-card.mjs",
    "index.d.mts",
    "index.mjs",
    "package.json",
    "table-card.mjs",
)


def test_npm_pack_includes_vendored_agent_lark_ui_and_extracted_card_kit_imports(tmp_path):
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    node = shutil.which("node")
    if not npm or not node:
        pytest.skip("requires npm and node")
    expected = {f"src/vendor/agent-lark-ui/{name}" for name in VENDOR_FILES}

    dry_run = subprocess.run(
        [npm, "pack", "--dry-run", "--json"],
        cwd=LARK_PACKAGE,
        text=True,
        capture_output=True,
        check=True,
        timeout=120,
    )
    dry_files = {entry["path"] for entry in json.loads(dry_run.stdout)[0]["files"]}
    assert expected <= dry_files, f"npm pack omitted vendored assets: {sorted(expected - dry_files)}"

    pack_dir = tmp_path / "pack"
    pack_dir.mkdir()
    packed = subprocess.run(
        [npm, "pack", "--json", "--pack-destination", str(pack_dir)],
        cwd=LARK_PACKAGE,
        text=True,
        capture_output=True,
        check=True,
        timeout=120,
    )
    tarball = pack_dir / json.loads(packed.stdout)[0]["filename"]
    extracted = tmp_path / "extracted"
    extracted.mkdir()
    with tarfile.open(tarball) as archive:
        archive.extractall(extracted, filter="data")
    package_root = extracted / "package"
    for name in VENDOR_FILES:
        asset = package_root / "src/vendor/agent-lark-ui" / name
        assert asset.is_file(), f"extracted tarball omitted {name}"
        assert asset.read_bytes() == (VENDOR_DIR / name).read_bytes()

    env = {key: value for key, value in os.environ.items() if key not in {"NODE_PATH", "PYTHONPATH"}}
    env["CARD_KIT_PATH"] = str(package_root / "src/card-kit.ts")
    probe = (
        "import { pathToFileURL } from 'node:url';\n"
        "const mod = await import(pathToFileURL(process.env.CARD_KIT_PATH).href);\n"
        "const tags = mod.renderMarkdownElements('- Heading\\n  ---\\n\\nAbove\\n\\n---\\n\\nBelow').map(e => e.tag);\n"
        "if (JSON.stringify(tags) !== JSON.stringify(['markdown', 'hr', 'markdown'])) {\n"
        "  throw new Error('unexpected render: ' + tags);\n"
        "}\n"
        "const buttons = mod.adaptiveActionButtons([{ label: 'Allow', value: { a: 'approval', id: 'x', opt: 'yes' }, type: 'primary_filled' }]);\n"
        "if (!Array.isArray(buttons) || buttons.length === 0) throw new Error('adaptive buttons missing');\n"
        "console.log('PACKED_IMPORT_OK');\n"
    )
    imported = subprocess.run(
        [node, "--experimental-strip-types", "--input-type=module", "--eval", probe],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert imported.returncode == 0, imported.stdout + imported.stderr
    assert imported.stdout.strip() == "PACKED_IMPORT_OK"
