from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.capabilities.content_ops.item_lifecycle import (
    build_content_ops_item,
    build_content_ops_queue_status_packet,
)
from loopx.capabilities.content_ops.queue_inventory import (
    inspect_content_ops_queue_directory,
    normalize_legacy_content_ops_item,
)

DIGEST = "sha256:" + "b" * 64


def _canonical_item(item_id: str) -> dict[str, object]:
    return build_content_ops_item(
        item_id=item_id,
        item_kind="post",
        channel="x_bilingual",
        content_digest=DIGEST,
        content_ref=f"draft:{item_id}",
        source_refs=["source:public-feed"],
        created_at="2026-12-09T03:00:00+08:00",
    )


def test_normalize_legacy_item_strips_private_paths_and_preserves_sidecar() -> None:
    legacy = {
        "item_id": "ops-20261210-18-acceptancetree-ratchet",
        "priority": "P1",
        "status": "draft_skeleton_ready",
        "draft_only": True,
        "created_at": "2026-12-10T16:02:00+08:00",
        "updated_at": "2026-12-10T17:30:00+08:00",
        "source_request_id": "af4df2f39c0be3c19f4b7b86718421d7c4becc3c681954287eede26068b23df9",
        "source_pr": "https://github.com/loopx-project/loopx/pull/10757",
        "channels": ["x_zh_main", "x_en_project", "xiaohongshu"],
        "draft_path": "/private/local/workspace/drafts/DRAFT_ACCEPTANCE_TREE.md",
        "draft_sha256": "0dc0f57a2fb654d007541a20313a27c72d3db5c85b25aa1429b878f6e8657846",
        "raw_prompt": "keep raw operator notes out of canonical item state",
    }

    packet = normalize_legacy_content_ops_item(legacy)
    assert packet["ok"] is True
    assert packet["migration_status"] == "normalized_legacy"

    item = packet["item"]
    assert item["schema_version"] == "content_ops_item_v0"
    assert item["item_id"] == "ops-20261210-18-acceptancetree-ratchet"
    assert item["item_kind"] == "post"
    assert item["channel"] == "x_zh_main_and_x_en_project_and_xiaohongshu"
    assert item["content_digest"] == "sha256:0dc0f57a2fb654d007541a20313a27c72d3db5c85b25aa1429b878f6e8657846"
    assert item["content_ref"] == "DRAFT_ACCEPTANCE_TREE"
    assert item["updated_at"] == "2026-12-10T17:30:00+08:00"
    assert item["autopublish_allowed"] is False
    assert "github-pr:10757" in item["source_refs"]
    assert any(ref.startswith("request:af4df2f39c0be3c1") for ref in item["source_refs"])

    serialized_item = json.dumps(item)
    assert "/private/" not in serialized_item
    assert "raw_prompt" not in serialized_item

    # Normalized items pass strict build_content_ops_queue_status_packet directly.
    queue_packet = build_content_ops_queue_status_packet(
        items=[item],
        queue_id="normalized-queue",
        generated_at="2026-12-10T18:00:00+08:00",
    )
    assert queue_packet["item_count"] == 1
    assert "draft_path" in packet["preserved_private_fields"]
    assert "raw_prompt" in packet["preserved_private_fields"]


def test_normalize_canonical_item_is_idempotent() -> None:
    canonical = _canonical_item("ops-canonical-01")
    packet = normalize_legacy_content_ops_item(canonical)
    assert packet["migration_status"] == "canonical"
    assert packet["item"] == canonical
    assert packet["preserved_private_fields"] == {}


def test_normalize_legacy_item_rejects_missing_identity_or_unknown_schema() -> None:
    with pytest.raises(ValueError, match="requires item_id or fallback_stem"):
        normalize_legacy_content_ops_item({"created_at": "2026-12-10T00:00:00+08:00"})

    with pytest.raises(ValueError, match="unsupported content item schema_version"):
        normalize_legacy_content_ops_item(
            {"schema_version": "content_ops_item_v999", "item_id": "bad"}
        )

    with pytest.raises(ValueError, match="ISO-8601 timestamp"):
        normalize_legacy_content_ops_item(
            {"item_id": "ops-missing-ts", "created_at": "not-a-timestamp"}
        )

    with pytest.raises(ValueError, match="content_digest must use"):
        normalize_legacy_content_ops_item(
            {
                "item_id": "ops-bad-digest",
                "created_at": "2026-12-10T00:00:00Z",
                "content_digest": "not-a-sha256",
            }
        )

    with pytest.raises(ValueError, match="item_kind must be one of"):
        normalize_legacy_content_ops_item(
            {
                "item_id": "ops-bad-kind",
                "created_at": "2026-12-10T00:00:00Z",
                "item_kind": "newsletter",
            }
        )

    with pytest.raises(ValueError, match="updated_at must not precede created_at"):
        normalize_legacy_content_ops_item(
            {
                "item_id": "ops-bad-updated",
                "created_at": "2026-12-10T05:00:00Z",
                "updated_at": "2026-12-10T04:00:00Z",
            }
        )

    with pytest.raises(ValueError, match="cannot enable autopublish_allowed"):
        normalize_legacy_content_ops_item(
            {
                "item_id": "ops-autopub",
                "created_at": "2026-12-10T05:00:00Z",
                "autopublish_allowed": True,
            }
        )


def test_bare_content_digest_parity_and_token_boundary_item_kind(tmp_path: Path) -> None:
    # Substring 'particle' must NOT misclassify as 'article'
    particle_res = normalize_legacy_content_ops_item(
        {
            "item_id": "particle",
            "channel": "web",
            "created_at": "2026-12-10T00:00:00Z",
        }
    )
    assert particle_res["item"]["item_kind"] == "post"

    # Paired CLI regression: bare 64-hex content_digest values must preserve distinct digests
    # and match prefixed sha256:<hex> identically.
    one_in = tmp_path / "one.json"
    two_in = tmp_path / "two.json"
    prefixed_in = tmp_path / "prefixed.json"
    base_fields = {
        "item_id": "q1",
        "content_ref": "draft:q1",
        "channel": "web",
        "created_at": "2026-12-10T00:00:00Z",
    }
    one_in.write_text(json.dumps({**base_fields, "content_digest": "a" * 64}), encoding="utf-8")
    two_in.write_text(json.dumps({**base_fields, "content_digest": "b" * 64}), encoding="utf-8")
    prefixed_in.write_text(json.dumps({**base_fields, "content_digest": "sha256:" + "A" * 64}), encoding="utf-8")

    def run_norm(src: Path, name: str) -> dict[str, object]:
        out_item = tmp_path / f"{name}.item.json"
        out_side = tmp_path / f"{name}.side.json"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "loopx.cli",
                "--format",
                "json",
                "content-ops",
                "item-normalize",
                "--input-json",
                str(src),
                "--output-item-json",
                str(out_item),
                "--sidecar-json",
                str(out_side),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        parsed = json.loads(out_item.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict)
        return parsed

    item_one = run_norm(one_in, "one")
    item_two = run_norm(two_in, "two")
    item_prefixed = run_norm(prefixed_in, "prefixed")

    assert item_one["content_digest"] == "sha256:" + "a" * 64
    assert item_two["content_digest"] == "sha256:" + "b" * 64
    assert item_one["content_digest"] != item_two["content_digest"]
    assert item_one == item_prefixed


def test_queue_inventory_distinguishes_canonical_legacy_and_invalid_items(
    tmp_path: Path,
) -> None:
    (tmp_path / "01-canonical.json").write_text(
        json.dumps(_canonical_item("ops-01-canonical")), encoding="utf-8"
    )
    (tmp_path / "02-legacy.json").write_text(
        json.dumps(
            {
                "item_id": "ops-02-legacy-essay",
                "created_at": "2026-12-11T10:00:00+08:00",
                "channels": ["longform_essay"],
                "archived_source_markdown": "notes/deep_essay_20261211.md",
            }
        ),
        encoding="utf-8",
    )

    strict_audit = inspect_content_ops_queue_directory(
        items_dir=tmp_path,
        queue_id="mixed-ops-queue",
        generated_at="2026-12-11T12:00:00+08:00",
        allow_legacy_compat=False,
    )
    assert strict_audit["ok"] is False
    assert strict_audit["total_file_count"] == 2
    assert strict_audit["canonical_item_count"] == 1
    assert strict_audit["legacy_compatible_count"] == 1
    assert strict_audit["invalid_item_count"] == 0
    assert strict_audit["projection_ready"] is False
    assert strict_audit["projection"] is None

    compat_audit = inspect_content_ops_queue_directory(
        items_dir=tmp_path,
        queue_id="mixed-ops-queue",
        generated_at="2026-12-11T12:00:00+08:00",
        allow_legacy_compat=True,
    )
    assert compat_audit["ok"] is True
    assert compat_audit["legacy_compat_applied"] is True
    assert compat_audit["projection_ready"] is True
    assert compat_audit["projection"]["item_count"] == 2
    assert compat_audit["projection"]["items"][1]["item_kind"] == "article"

    # Adding a malformed record fails closed even under allow_legacy_compat.
    (tmp_path / "03-bad.json").write_text("{not-json", encoding="utf-8")
    broken_audit = inspect_content_ops_queue_directory(
        items_dir=tmp_path,
        queue_id="mixed-ops-queue",
        generated_at="2026-12-11T12:00:00+08:00",
        allow_legacy_compat=True,
    )
    assert broken_audit["ok"] is False
    assert broken_audit["invalid_item_count"] == 1
    assert broken_audit["projection"] is None


def test_cli_item_normalize_and_queue_inventory_end_to_end(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    out_dir = tmp_path / "normalized"
    sidecar_dir = tmp_path / "sidecars"
    raw_dir.mkdir()
    out_dir.mkdir()
    sidecar_dir.mkdir()

    legacy_file = raw_dir / "16-hot-take.json"
    legacy_file.write_text(
        json.dumps(
            {
                "item_id": "ops-16-hot-take",
                "created_at": "2026-12-10T00:13:00+08:00",
                "channels": ["x_zh", "xiaohongshu"],
                "raw_prompt": "workflow is not general rsi",
                "source_sha256": "c" * 64,
            }
        ),
        encoding="utf-8",
    )
    out_item = out_dir / "16-hot-take.json"
    out_sidecar = sidecar_dir / "16-hot-take.sidecar.json"

    norm_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "content-ops",
            "item-normalize",
            "--input-json",
            str(legacy_file),
            "--output-item-json",
            str(out_item),
            "--sidecar-json",
            str(out_sidecar),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert norm_proc.returncode == 0, (norm_proc.stdout, norm_proc.stderr)
    norm_payload = json.loads(norm_proc.stdout)
    assert norm_payload["ok"] is True
    assert norm_payload["store_write_performed"] is True
    assert out_item.exists() and out_sidecar.exists()
    if os.name != "nt":
        assert (out_item.stat().st_mode & 0o777) == 0o600
        assert (out_sidecar.stat().st_mode & 0o777) == 0o600

    # Refuses overwriting an existing canonical item file.
    overwrite_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "content-ops",
            "item-normalize",
            "--input-json",
            str(legacy_file),
            "--output-item-json",
            str(out_item),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert overwrite_proc.returncode == 1
    assert "already exists" in json.loads(overwrite_proc.stdout)["error"]

    inv_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "content-ops",
            "queue-inventory",
            "--items-dir",
            str(out_dir),
            "--queue-id",
            "clean-ops-queue",
            "--generated-at",
            "2026-12-10T01:00:00+08:00",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert inv_proc.returncode == 0, (inv_proc.stdout, inv_proc.stderr)
    inv_payload = json.loads(inv_proc.stdout)
    assert inv_payload["ok"] is True
    assert inv_payload["canonical_item_count"] == 1
    assert inv_payload["legacy_compatible_count"] == 0
    assert inv_payload["projection"]["item_count"] == 1
