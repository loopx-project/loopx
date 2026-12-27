from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.capabilities.content_ops.item_lifecycle import (
    apply_content_ops_item_event,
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
    with_slash = normalize_legacy_content_ops_item({**legacy, "source_pr": legacy["source_pr"] + "/"})
    assert with_slash["item"]["source_refs"] == item["source_refs"]
    for suffix in ("//", "/files", "?view=1"):
        with pytest.raises(ValueError, match="source_pr"):
            normalize_legacy_content_ops_item({**legacy, "source_pr": legacy["source_pr"] + suffix})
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
                "content_digest": DIGEST,
                "item_kind": "newsletter",
            }
        )

    with pytest.raises(ValueError, match="updated_at must not precede created_at"):
        normalize_legacy_content_ops_item(
            {
                "item_id": "ops-bad-updated",
                "created_at": "2026-12-10T05:00:00Z",
                "updated_at": "2026-12-10T04:00:00Z",
                "content_digest": DIGEST,
            }
        )

    with pytest.raises(ValueError, match="cannot enable autopublish_allowed"):
        normalize_legacy_content_ops_item(
            {
                "item_id": "ops-autopub",
                "created_at": "2026-12-10T05:00:00Z",
                "content_digest": DIGEST,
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
            "content_digest": DIGEST,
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
                "draft_sha256": "d" * 64,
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
                "draft_sha256": "c" * 64,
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


def test_source_refs_preserve_distinct_valid_tokens_and_reversible_sidecar(
    tmp_path: Path,
) -> None:
    raw_dir = tmp_path / "raw"
    out_dir = tmp_path / "out"
    raw_dir.mkdir()
    out_dir.mkdir()

    counterexample_path = raw_dir / "particle.json"
    counterexample_path.write_text(
        json.dumps(
            {
                "item_id": "particle",
                "created_at": "2026-12-10T00:00:00Z",
                "channel": "web",
                "content_ref": "draft:q1",
                "content_digest": "a" * 64,
                "source_refs": ["post-", "post", "post:", "post."],
                "extra": "sample",
            }
        ),
        encoding="utf-8",
    )
    out_item = out_dir / "particle.item.json"
    out_sidecar = out_dir / "particle.sidecar.json"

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
            str(counterexample_path),
            "--output-item-json",
            str(out_item),
            "--sidecar-json",
            str(out_sidecar),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    packet = json.loads(proc.stdout)
    assert packet["ok"] is True
    assert packet["item"]["item_id"] == "particle"
    assert packet["item"]["item_kind"] == "post"
    assert packet["item"]["source_refs"] == ["post-", "post", "post:", "post."]
    assert packet["item"]["content_digest"] == "sha256:" + "a" * 64

    written_item = json.loads(out_item.read_text(encoding="utf-8"))
    written_sidecar = json.loads(out_sidecar.read_text(encoding="utf-8"))
    assert written_item["source_refs"] == ["post-", "post", "post:", "post."]
    assert written_sidecar["item_id"] == "particle"
    assert written_sidecar["migration_status"] == "normalized_legacy"
    assert written_sidecar["preserved_private_fields"] == {
        "content_digest": "a" * 64,
        "extra": "sample",
    }
    if os.name != "nt":
        assert (out_item.stat().st_mode & 0o777) == 0o600
        assert (out_sidecar.stat().st_mode & 0o777) == 0o600

    # Distinct legacy items whose item_id values differ only in valid trailing punctuation
    # must also coexist in queue-inventory --allow-legacy-compat without false collision.
    sibling_dir = tmp_path / "siblings"
    sibling_dir.mkdir()
    for idx, tok in enumerate(("post-", "post"), start=1):
        (sibling_dir / f"0{idx}.json").write_text(
            json.dumps(
                {
                    "item_id": tok,
                    "created_at": "2026-12-10T00:00:00Z",
                    "channel": "web",
                    "content_ref": f"ref:{tok}",
                    "content_digest": DIGEST,
                    "source_refs": ["post-", "post"],
                }
            ),
            encoding="utf-8",
        )
    inv = inspect_content_ops_queue_directory(
        items_dir=sibling_dir,
        queue_id="trailing-token-queue",
        generated_at="2026-12-10T01:00:00Z",
        allow_legacy_compat=True,
    )
    assert inv["ok"] is True
    assert inv["invalid_item_count"] == 0
    assert inv["projection"]["item_count"] == 2
    assert [entry["item_id"] for entry in inv["projection"]["items"]] == ["post-", "post"]

    # Non-colliding legacy references that require character/length normalization retain
    # their exact pre-normalization values in preserved_private_fields for reversible audit.
    long_prefix = "ref-" + ("x" * 130)
    transformed = normalize_legacy_content_ops_item(
        {
            "item_id": "legacy space id",
            "created_at": "2026-12-10T00:00:00Z",
            "channel": "x zh",
            "content_digest": DIGEST,
            "source_refs": ["post 1", "post 2", f"{long_prefix}-alpha", f"{long_prefix}-beta"],
        }
    )
    assert transformed["item"]["item_id"] == "legacy-space-id"
    assert transformed["item"]["channel"] == "x-zh"
    assert transformed["item"]["source_refs"][:2] == ["post-1", "post-2"]
    assert len(set(transformed["item"]["source_refs"])) == 4
    assert transformed["preserved_private_fields"]["item_id"] == "legacy space id"
    assert transformed["preserved_private_fields"]["channel"] == "x zh"
    assert transformed["preserved_private_fields"]["source_refs"] == [
        "post 1",
        "post 2",
        f"{long_prefix}-alpha",
        f"{long_prefix}-beta",
    ]


@pytest.mark.parametrize(
    "bad_refs",
    [
        ["post", "post"],
        ["post", "post "],
        ["post?", "post!"],
        ["post-", "post?"],
        ["post 1", "post-1"],
        ["post / 1", "post  1"],
        ["---"],
        [""],
    ],
)
def test_source_refs_collisions_and_invalid_tokens_fail_closed(
    tmp_path: Path,
    bad_refs: list[str],
) -> None:
    payload = {
        "item_id": "collision-probe",
        "created_at": "2026-12-10T00:00:00Z",
        "channel": "web",
        "content_digest": DIGEST,
        "source_refs": bad_refs,
    }
    with pytest.raises(ValueError):
        normalize_legacy_content_ops_item(payload)

    in_file = tmp_path / "bad.json"
    out_item = tmp_path / "out.item.json"
    in_file.write_text(json.dumps(payload), encoding="utf-8")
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
            str(in_file),
            "--output-item-json",
            str(out_item),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert not out_item.exists()

    audit = inspect_content_ops_queue_directory(
        items_dir=tmp_path,
        queue_id="collision-audit",
        generated_at="2026-12-10T01:00:00Z",
        allow_legacy_compat=True,
    )
    assert audit["ok"] is False
    assert audit["invalid_item_count"] == 1
    assert audit["projection"] is None


def test_overwrite_refusal_is_atomic_and_rejects_aliased_paths(tmp_path: Path) -> None:
    src = tmp_path / "input.json"
    src.write_text(
        json.dumps(
            {
                "item_id": "atomic-item",
                "created_at": "2026-12-10T00:00:00Z",
                "channel": "web",
                "content_digest": DIGEST,
                "raw_note": "keep private",
            }
        ),
        encoding="utf-8",
    )
    same_target = tmp_path / "same.json"
    same_proc = subprocess.run(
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
            str(same_target),
            "--sidecar-json",
            str(same_target),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert same_proc.returncode == 1
    assert not same_target.exists()

    existing_sidecar = tmp_path / "existing.sidecar.json"
    existing_sidecar.write_text('{"sentinel": true}\n', encoding="utf-8")
    fresh_item = tmp_path / "fresh.item.json"
    partial_proc = subprocess.run(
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
            str(fresh_item),
            "--sidecar-json",
            str(existing_sidecar),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert partial_proc.returncode == 1
    assert existing_sidecar.read_text(encoding="utf-8") == '{"sentinel": true}\n'
    assert not fresh_item.exists()


@pytest.mark.parametrize(
    ("field_name", "field_value"),
    [
        ("source_refs", ["/" + "Users/synthetic_alice/private/note.md"]),
        ("source_refs", ["~/synthetic_alice/secret.md"]),
        ("source_refs", ["../synthetic_alice/secret.md"]),
        ("source_refs", ["file:///" + "Users/synthetic_alice/secret.md"]),
        ("source_refs", [r"C:\Users\synthetic_alice\secret.md"]),
        ("content_ref", "/" + "Users/synthetic_alice/private/draft.md"),
        ("item_id", "/" + "Users/synthetic_alice/item"),
        ("channel", "/" + "private/synthetic_alice/channel"),
        ("source_request_id", "/" + "Users/synthetic_alice/request"),
    ],
)
def test_privacy_negative_cases_reject_local_paths_without_leaking_text(
    tmp_path: Path,
    field_name: str,
    field_value: object,
) -> None:
    payload: dict[str, object] = {
        "item_id": "privacy-probe",
        "created_at": "2026-12-10T00:00:00Z",
        "channel": "web",
        "content_digest": DIGEST,
        field_name: field_value,
    }
    in_file = tmp_path / "probe.json"
    out_item = tmp_path / "out.json"
    out_sidecar = tmp_path / "side.json"
    in_file.write_text(json.dumps(payload), encoding="utf-8")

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
            str(in_file),
            "--output-item-json",
            str(out_item),
            "--sidecar-json",
            str(out_sidecar),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert not out_item.exists()
    assert not out_sidecar.exists()
    assert "synthetic_alice" not in proc.stdout
    assert "synthetic_alice" not in proc.stderr

    audit = inspect_content_ops_queue_directory(
        items_dir=tmp_path,
        queue_id="privacy-audit",
        generated_at="2026-12-10T01:00:00Z",
        allow_legacy_compat=True,
    )
    assert audit["ok"] is False
    assert audit["invalid_item_count"] == 1
    assert audit["projection"] is None
    assert "synthetic_alice" not in json.dumps(audit)


def test_windows_draft_path_extracts_clean_basename_without_directory_leak() -> None:
    packet = normalize_legacy_content_ops_item(
        {
            "item_id": "win-draft-probe",
            "created_at": "2026-12-10T00:00:00Z",
            "channel": "web",
            "draft_path": r"C:\Users\synthetic_alice\drafts\CLEAN_TOPIC_STEM.md",
            "draft_sha256": "e" * 64,
        }
    )
    assert packet["item"]["content_ref"] == "CLEAN_TOPIC_STEM"
    assert "synthetic_alice" not in json.dumps(packet["item"])


def test_unversioned_skipped_lifecycle_item_preserves_terminal_state_vs_fresh_intake(
    tmp_path: Path,
) -> None:
    created = build_content_ops_item(
        item_id="ops-skip-parity",
        item_kind="post",
        channel="x_bilingual",
        content_digest=DIGEST,
        content_ref="draft:ops-skip-parity",
        source_refs=["post-", "post"],
        created_at="2026-12-10T00:00:00Z",
    )
    skipped = apply_content_ops_item_event(
        item=created,
        event={
            "event_id": "evt-skip-01",
            "action": "skip",
            "expected_state": "captured",
            "expected_revision": 1,
            "occurred_at": "2026-12-10T01:00:00Z",
            "payload": {"reason": "duplicate"},
        },
    )["item"]
    assert skipped["state"] == "skipped"

    versioned_dir = tmp_path / "versioned_queue"
    unversioned_dir = tmp_path / "unversioned_queue"
    fresh_dir = tmp_path / "fresh_queue"
    out_dir = tmp_path / "normalized_out"
    versioned_dir.mkdir()
    unversioned_dir.mkdir()
    fresh_dir.mkdir()
    out_dir.mkdir()

    (versioned_dir / "skipped.json").write_text(
        json.dumps(skipped), encoding="utf-8"
    )
    unversioned_skipped = dict(skipped)
    del unversioned_skipped["schema_version"]
    unversioned_file = unversioned_dir / "skipped.json"
    unversioned_file.write_text(json.dumps(unversioned_skipped), encoding="utf-8")

    fresh_file = fresh_dir / "fresh.json"
    fresh_file.write_text(
        json.dumps(
            {
                "item_id": "ops-fresh-intake",
                "created_at": "2026-12-10T02:00:00Z",
                "channels": ["x_zh"],
                "draft_markdown": "# Fresh intake\n\nSynthetic body for fresh intake.",
                "raw_prompt": "brand new intake note",
            }
        ),
        encoding="utf-8",
    )

    def run_cli(*cli_args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "loopx.cli", "--format", "json", "content-ops", *cli_args],
            capture_output=True,
            text=True,
            check=False,
        )

    ver_inv_proc = run_cli(
        "queue-inventory",
        "--items-dir",
        str(versioned_dir),
        "--allow-legacy-compat",
        "--generated-at",
        "2026-12-10T03:00:00Z",
    )
    unver_inv_proc = run_cli(
        "queue-inventory",
        "--items-dir",
        str(unversioned_dir),
        "--allow-legacy-compat",
        "--generated-at",
        "2026-12-10T03:00:00Z",
    )
    assert ver_inv_proc.returncode == 0, (ver_inv_proc.stdout, ver_inv_proc.stderr)
    assert unver_inv_proc.returncode == 0, (unver_inv_proc.stdout, unver_inv_proc.stderr)
    ver_inv = json.loads(ver_inv_proc.stdout)
    unver_inv = json.loads(unver_inv_proc.stdout)

    assert ver_inv["projection"]["terminal_count"] == 1
    assert unver_inv["projection"]["terminal_count"] == 1
    assert unver_inv["projection"]["items"][0]["state"] == "skipped"
    assert unver_inv["projection"]["items"][0]["terminal"] is True
    assert unver_inv["projection"]["items"][0]["next_actions"] == []
    assert unver_inv["projection"] == ver_inv["projection"]

    skipped_out_item = out_dir / "skipped.item.json"
    skipped_out_side = out_dir / "skipped.sidecar.json"
    norm_skip_proc = run_cli(
        "item-normalize",
        "--input-json",
        str(unversioned_file),
        "--output-item-json",
        str(skipped_out_item),
        "--sidecar-json",
        str(skipped_out_side),
    )
    assert norm_skip_proc.returncode == 0, (norm_skip_proc.stdout, norm_skip_proc.stderr)
    norm_skip_payload = json.loads(norm_skip_proc.stdout)
    assert norm_skip_payload["item"] == skipped
    assert norm_skip_payload["projection"]["state"] == "skipped"
    assert norm_skip_payload["projection"]["terminal"] is True
    assert norm_skip_payload["projection"]["next_actions"] == []
    assert json.loads(skipped_out_item.read_text(encoding="utf-8")) == skipped
    assert json.loads(skipped_out_side.read_text(encoding="utf-8"))["preserved_private_fields"] == {}
    assert json.loads(unversioned_file.read_text(encoding="utf-8")) == unversioned_skipped

    # Contrast: a brand-new legacy intake without prior lifecycle state still migrates as captured.
    fresh_out_item = out_dir / "fresh.item.json"
    fresh_out_side = out_dir / "fresh.sidecar.json"
    norm_fresh_proc = run_cli(
        "item-normalize",
        "--input-json",
        str(fresh_file),
        "--output-item-json",
        str(fresh_out_item),
        "--sidecar-json",
        str(fresh_out_side),
    )
    assert norm_fresh_proc.returncode == 0, (norm_fresh_proc.stdout, norm_fresh_proc.stderr)
    norm_fresh_payload = json.loads(norm_fresh_proc.stdout)
    assert norm_fresh_payload["item"]["state"] == "captured"
    assert norm_fresh_payload["projection"]["terminal"] is False
    assert "submit_review" in norm_fresh_payload["projection"]["next_actions"]


@pytest.mark.parametrize(
    "ambiguous_record",
    [
        {
            "item_id": "ambig-skip-missing-reason",
            "created_at": "2026-12-10T00:00:00Z",
            "channel": "web",
            "state": "skipped",
        },
        {
            "item_id": "ambig-terminal-reason-only",
            "created_at": "2026-12-10T00:00:00Z",
            "channel": "web",
            "terminal_reason": "duplicate",
        },
        {
            "item_id": "ambig-status-skipped",
            "created_at": "2026-12-10T00:00:00Z",
            "channel": "web",
            "status": "skipped",
        },
        {
            "item_id": "ambig-approved-without-proof",
            "item_kind": "post",
            "channel": "web",
            "state": "approved",
            "revision": 2,
            "content_digest": DIGEST,
            "content_ref": "draft:ambig",
            "source_refs": ["post"],
            "created_at": "2026-12-10T00:00:00Z",
            "updated_at": "2026-12-10T01:00:00Z",
        },
        {
            "item_id": "ambig-published-url",
            "created_at": "2026-12-10T00:00:00Z",
            "channel": "web",
            "published_url": "https://example.com/posts/1",
        },
    ],
)
def test_ambiguous_lifecycle_or_delivery_records_fail_closed(
    tmp_path: Path,
    ambiguous_record: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        normalize_legacy_content_ops_item(ambiguous_record)

    src = tmp_path / "ambiguous.json"
    out_item = tmp_path / "ambiguous.out.json"
    src.write_text(json.dumps(ambiguous_record), encoding="utf-8")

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
            str(src),
            "--output-item-json",
            str(out_item),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert norm_proc.returncode == 1
    assert not out_item.exists()

    audit = inspect_content_ops_queue_directory(
        items_dir=tmp_path,
        queue_id="ambiguous-lifecycle-audit",
        generated_at="2026-12-10T02:00:00Z",
        allow_legacy_compat=True,
    )
    assert audit["ok"] is False
    assert audit["invalid_item_count"] == 1
    assert audit["projection_ready"] is False
    assert audit["projection"] is None


@pytest.mark.parametrize(
    ("raw_status", "should_accept"),
    [
        ("draft_skeleton_ready", True),
        ("captured", True),
        ("draft", True),
        ("published", False),
        ("已发布", False),
        ("已跳过", False),
        ("readbackVerified", False),
        ("deliveryReady", False),
        ("unknown_custom_phase", False),
        ("---", False),
    ],
)
def test_explicit_legacy_status_uses_closed_intake_allowlist_across_cli_commands(
    tmp_path: Path,
    raw_status: str,
    should_accept: bool,
) -> None:
    queue_dir = tmp_path / "queue"
    out_dir = tmp_path / "out"
    queue_dir.mkdir()
    out_dir.mkdir()

    src_file = queue_dir / "one.json"
    src_file.write_text(
        json.dumps(
            {
                "item_id": "sample",
                "channel": "web",
                "created_at": "2026-12-10T00:00:00Z",
                "content_digest": DIGEST,
                "status": raw_status,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    out_item = out_dir / "sample.item.json"
    out_sidecar = out_dir / "sample.sidecar.json"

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
            str(queue_dir),
            "--allow-legacy-compat",
            "--generated-at",
            "2026-12-10T01:00:00Z",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    inv_payload = json.loads(inv_proc.stdout)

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
            str(src_file),
            "--output-item-json",
            str(out_item),
            "--sidecar-json",
            str(out_sidecar),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    if should_accept:
        assert inv_proc.returncode == 0, (inv_proc.stdout, inv_proc.stderr)
        assert inv_payload["ok"] is True
        assert inv_payload["invalid_item_count"] == 0
        assert inv_payload["projection"]["items"][0]["state"] == "captured"
        assert norm_proc.returncode == 0, (norm_proc.stdout, norm_proc.stderr)
        assert out_item.exists() and out_sidecar.exists()

        qs_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "loopx.cli",
                "--format",
                "json",
                "content-ops",
                "queue-status",
                "--item-json",
                str(out_item),
                "--generated-at",
                "2026-12-10T01:00:00Z",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert qs_proc.returncode == 0, (qs_proc.stdout, qs_proc.stderr)
        assert json.loads(qs_proc.stdout)["projection"]["items"][0]["state"] == "captured"
    else:
        assert inv_proc.returncode == 1
        assert inv_payload["ok"] is False
        assert inv_payload["invalid_item_count"] == 1
        assert inv_payload["projection_ready"] is False
        assert inv_payload["projection"] is None
        assert norm_proc.returncode == 1
        assert not out_item.exists()
        assert not out_sidecar.exists()


def test_legacy_channels_preserves_fourth_and_later_entries_and_rejects_overflow(
    tmp_path: Path,
) -> None:
    three_dir = tmp_path / "three"
    four_dir = tmp_path / "four"
    overflow_dir = tmp_path / "overflow"
    three_dir.mkdir()
    four_dir.mkdir()
    overflow_dir.mkdir()

    base = {
        "item_id": "sample",
        "created_at": "2026-12-10T00:00:00Z",
        "content_digest": DIGEST,
        "status": "draft",
    }
    three_file = three_dir / "one.json"
    four_file = four_dir / "one.json"
    overflow_file = overflow_dir / "one.json"
    three_file.write_text(
        json.dumps({**base, "channels": ["web", "blog", "feed"]}),
        encoding="utf-8",
    )
    four_file.write_text(
        json.dumps({**base, "channels": ["web", "blog", "feed", "print"]}),
        encoding="utf-8",
    )
    overflow_file.write_text(
        json.dumps({**base, "channels": [f"channel_segment_{idx:02d}" for idx in range(10)]}),
        encoding="utf-8",
    )

    def run_cli(*cli_args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "loopx.cli", "--format", "json", "content-ops", *cli_args],
            capture_output=True,
            text=True,
            check=False,
        )

    norm_three = run_cli("item-normalize", "--input-json", str(three_file))
    norm_four = run_cli("item-normalize", "--input-json", str(four_file))
    assert norm_three.returncode == 0, (norm_three.stdout, norm_three.stderr)
    assert norm_four.returncode == 0, (norm_four.stdout, norm_four.stderr)
    item_three = json.loads(norm_three.stdout)["item"]
    item_four = json.loads(norm_four.stdout)["item"]
    assert item_three["channel"] == "web_and_blog_and_feed"
    assert item_four["channel"] == "web_and_blog_and_feed_and_print"
    assert item_three["channel"] != item_four["channel"]

    inv_three = run_cli("queue-inventory", "--items-dir", str(three_dir), "--allow-legacy-compat")
    inv_four = run_cli("queue-inventory", "--items-dir", str(four_dir), "--allow-legacy-compat")
    assert inv_three.returncode == 0 and inv_four.returncode == 0
    proj_three = json.loads(inv_three.stdout)["projection"]
    proj_four = json.loads(inv_four.stdout)["projection"]
    assert proj_three["items"][0]["channel"] == "web_and_blog_and_feed"
    assert proj_four["items"][0]["channel"] == "web_and_blog_and_feed_and_print"
    assert proj_three != proj_four

    # Over-128-char combined channels and duplicate channels fail closed in both commands.
    norm_overflow = run_cli("item-normalize", "--input-json", str(overflow_file))
    inv_overflow = run_cli("queue-inventory", "--items-dir", str(overflow_dir), "--allow-legacy-compat")
    assert norm_overflow.returncode == 1
    assert inv_overflow.returncode == 1
    assert json.loads(inv_overflow.stdout)["projection"] is None

    with pytest.raises(ValueError, match="duplicate or colliding channel"):
        normalize_legacy_content_ops_item({**base, "channels": ["web", "web"]})
    with pytest.raises(ValueError, match="both channel and channels"):
        normalize_legacy_content_ops_item({**base, "channel": "web", "channels": ["web"]})


@pytest.mark.skipif(os.name == "nt", reason="POSIX RLIMIT_FSIZE write-interruption test")
def test_interrupted_item_or_sidecar_write_cleans_up_partial_files_and_allows_retry(
    tmp_path: Path,
) -> None:
    sentinel = tmp_path / "preexisting_sentinel.json"
    sentinel.write_text('{"keep": true}\n', encoding="utf-8")

    # Case 1: canonical item < 1024 bytes, sidecar > 1024 bytes (4096-byte note) -> fails mid-sidecar write.
    sidecar_heavy_in = tmp_path / "sidecar_heavy.json"
    sidecar_heavy_in.write_text(
        json.dumps(
            {
                "item_id": "sample",
                "created_at": "2026-12-10T00:00:00Z",
                "content_digest": DIGEST,
                "status": "draft",
                "channels": ["web", "blog", "feed"],
                "note": "n" * 4096,
            }
        ),
        encoding="utf-8",
    )
    out_item_1 = tmp_path / "case1.item.json"
    out_side_1 = tmp_path / "case1.sidecar.json"

    # Case 2: canonical item > 1024 bytes (18 distinct long source_refs) -> fails mid-item write.
    item_heavy_in = tmp_path / "item_heavy.json"
    item_heavy_in.write_text(
        json.dumps(
            {
                "item_id": "sample-heavy",
                "created_at": "2026-12-10T00:00:00Z",
                "content_digest": DIGEST,
                "status": "draft",
                "channels": ["web", "blog", "feed"],
                "source_refs": [f"source:long-identifier-segment-{idx:02d}-" + ("x" * 40) for idx in range(18)],
            }
        ),
        encoding="utf-8",
    )
    out_item_2 = tmp_path / "case2.item.json"
    out_side_2 = tmp_path / "case2.sidecar.json"

    limited_runner = (
        "import resource, runpy, signal, sys; "
        "signal.signal(signal.SIGXFSZ, signal.SIG_IGN); "
        "_, hard = resource.getrlimit(resource.RLIMIT_FSIZE); "
        "resource.setrlimit(resource.RLIMIT_FSIZE, (1024, hard)); "
        "sys.argv = ['loopx', *sys.argv[1:]]; "
        "runpy.run_module('loopx.cli', run_name='__main__')"
    )

    for src, out_item, out_side in (
        (sidecar_heavy_in, out_item_1, out_side_1),
        (item_heavy_in, out_item_2, out_side_2),
    ):
        failed_proc = subprocess.run(
            [
                sys.executable,
                "-c",
                limited_runner,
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
        assert failed_proc.returncode == 1, (failed_proc.stdout, failed_proc.stderr)
        assert not out_item.exists()
        assert not out_side.exists()
        assert sentinel.read_text(encoding="utf-8") == '{"keep": true}\n'

        retry_proc = subprocess.run(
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
        assert retry_proc.returncode == 0, (retry_proc.stdout, retry_proc.stderr)
        assert out_item.exists() and out_side.exists()
        assert json.loads(out_item.read_text(encoding="utf-8"))["schema_version"] == "content_ops_item_v0"
        assert "preserved_private_fields" in json.loads(out_side.read_text(encoding="utf-8"))
        assert sentinel.read_text(encoding="utf-8") == '{"keep": true}\n'


def test_inline_draft_markdown_never_leaks_into_canonical_content_ref(
    tmp_path: Path,
) -> None:
    inline_body = "# Spring launch\n\nSample newsletter body for next Monday"
    single_line_prose = "Spring launch teaser. Sample confidential body.md"

    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    out_dir.mkdir()

    in_file = in_dir / "in.json"
    in_file.write_text(
        json.dumps(
            {
                "item_id": "spring",
                "channel": "blog",
                "created_at": "2026-12-14T01:35:00Z",
                "draft_markdown": inline_body,
            }
        ),
        encoding="utf-8",
    )
    out_item = out_dir / "item.json"
    out_private = out_dir / "private.json"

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
            str(in_file),
            "--output-item-json",
            str(out_item),
            "--sidecar-json",
            str(out_private),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert norm_proc.returncode == 0, (norm_proc.stdout, norm_proc.stderr)
    stdout_packet = json.loads(norm_proc.stdout)
    saved_item = json.loads(out_item.read_text(encoding="utf-8"))
    saved_private = json.loads(out_private.read_text(encoding="utf-8"))

    assert stdout_packet["item"]["content_ref"] == "legacy-intake:spring"
    assert saved_item["content_ref"] == "legacy-intake:spring"
    assert "Sample" not in norm_proc.stdout
    assert "newsletter" not in norm_proc.stdout
    assert "Sample" not in out_item.read_text(encoding="utf-8")
    assert saved_private["preserved_private_fields"]["draft_markdown"] == inline_body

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
            str(in_dir),
            "--allow-legacy-compat",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert inv_proc.returncode == 0, (inv_proc.stdout, inv_proc.stderr)
    assert "Sample" not in inv_proc.stdout
    assert "newsletter" not in inv_proc.stdout

    # Single-line prose masquerading with a trailing '.md' and path compatibility contrast:
    single_line_res = normalize_legacy_content_ops_item(
        {
            "item_id": "spring",
            "channel": "blog",
            "created_at": "2026-12-14T01:35:00Z",
            "draft_markdown": single_line_prose,
        }
    )
    assert single_line_res["item"]["content_ref"] == "legacy-intake:spring"
    assert "confidential" not in json.dumps(single_line_res["item"])

    path_compat_res = normalize_legacy_content_ops_item(
        {
            "item_id": "spring",
            "channel": "blog",
            "created_at": "2026-12-14T01:35:00Z",
            "draft_path": "drafts/spring.md",
            "draft_markdown": inline_body,
        }
    )
    assert path_compat_res["item"]["content_ref"] == "spring"

    md_path_compat_res = normalize_legacy_content_ops_item(
        {
            "item_id": "spring",
            "channel": "blog",
            "created_at": "2026-12-14T01:35:00Z",
            "draft_markdown": "notes/spring_note.md",
            "draft_sha256": "a" * 64,
        }
    )
    assert md_path_compat_res["item"]["content_ref"] == "spring_note"


def test_inline_draft_digest_binds_approval_and_rejects_stale_or_missing_content_digest(
    tmp_path: Path,
) -> None:
    monday_body = "# Spring\n\nThe event starts on Monday."
    friday_body = "# Spring\n\nThe event starts on Friday."
    friday_hex = hashlib.sha256(friday_body.encode("utf-8")).hexdigest()

    monday_in = tmp_path / "monday.in.json"
    friday_in = tmp_path / "friday.in.json"
    friday_explicit_in = tmp_path / "friday_explicit.in.json"
    base_meta = {
        "item_id": "spring",
        "channel": "blog",
        "created_at": "2026-12-16T01:00:00Z",
    }
    monday_in.write_text(json.dumps({**base_meta, "draft_markdown": monday_body}), encoding="utf-8")
    friday_in.write_text(json.dumps({**base_meta, "draft_markdown": friday_body}), encoding="utf-8")
    friday_explicit_in.write_text(
        json.dumps({**base_meta, "draft_markdown": friday_body, "draft_sha256": friday_hex}),
        encoding="utf-8",
    )

    def run_cli(*cli_args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "loopx.cli", "--format", "json", "content-ops", *cli_args],
            capture_output=True,
            text=True,
            check=False,
        )

    mon_item_path = tmp_path / "monday.item.json"
    mon_side_path = tmp_path / "monday.side.json"
    fri_item_path = tmp_path / "friday.item.json"
    fri_side_path = tmp_path / "friday.side.json"
    fri_exp_item_path = tmp_path / "friday_exp.item.json"
    fri_exp_side_path = tmp_path / "friday_exp.side.json"

    mon_norm = run_cli(
        "item-normalize",
        "--input-json",
        str(monday_in),
        "--output-item-json",
        str(mon_item_path),
        "--sidecar-json",
        str(mon_side_path),
    )
    fri_norm = run_cli(
        "item-normalize",
        "--input-json",
        str(friday_in),
        "--output-item-json",
        str(fri_item_path),
        "--sidecar-json",
        str(fri_side_path),
    )
    fri_exp_norm = run_cli(
        "item-normalize",
        "--input-json",
        str(friday_explicit_in),
        "--output-item-json",
        str(fri_exp_item_path),
        "--sidecar-json",
        str(fri_exp_side_path),
    )
    assert mon_norm.returncode == 0 and fri_norm.returncode == 0 and fri_exp_norm.returncode == 0

    mon_item = json.loads(mon_item_path.read_text(encoding="utf-8"))
    fri_item = json.loads(fri_item_path.read_text(encoding="utf-8"))
    fri_exp_item = json.loads(fri_exp_item_path.read_text(encoding="utf-8"))

    assert mon_item["content_ref"] == "legacy-intake:spring"
    assert fri_item["content_ref"] == "legacy-intake:spring"
    assert mon_item["content_digest"] != fri_item["content_digest"]
    assert fri_item == fri_exp_item
    assert "Monday" not in mon_norm.stdout and "Monday" not in json.dumps(mon_item)
    assert "Friday" not in fri_norm.stdout and "Friday" not in json.dumps(fri_item)
    assert json.loads(mon_side_path.read_text(encoding="utf-8"))["preserved_private_fields"]["draft_markdown"] == monday_body
    assert json.loads(fri_side_path.read_text(encoding="utf-8"))["preserved_private_fields"]["draft_markdown"] == friday_body
    if os.name != "nt":
        assert (mon_side_path.stat().st_mode & 0o777) == 0o600
        assert (fri_side_path.stat().st_mode & 0o777) == 0o600

    # Transition Friday to review_ready via CLI, then verify Monday's digest is rejected on approve
    # while Friday's digest succeeds.
    submit_event = tmp_path / "submit.event.json"
    submit_event.write_text(
        json.dumps(
            {
                "event_id": "evt-submit-fri",
                "action": "submit_review",
                "expected_state": "captured",
                "expected_revision": 1,
                "occurred_at": "2026-12-16T01:05:00Z",
            }
        ),
        encoding="utf-8",
    )
    submit_proc = run_cli(
        "item-transition",
        "--item-json",
        str(fri_item_path),
        "--event-json",
        str(submit_event),
    )
    assert submit_proc.returncode == 0, (submit_proc.stdout, submit_proc.stderr)
    fri_review_ready = tmp_path / "friday.review_ready.json"
    fri_review_ready.write_text(
        json.dumps(json.loads(submit_proc.stdout)["item"]),
        encoding="utf-8",
    )

    stale_approve_event = tmp_path / "approve_monday_digest.event.json"
    stale_approve_event.write_text(
        json.dumps(
            {
                "event_id": "evt-approve-stale",
                "action": "approve",
                "expected_state": "review_ready",
                "expected_revision": 1,
                "occurred_at": "2026-12-16T01:10:00Z",
                "payload": {
                    "approval_ref": "approval-monday",
                    "revision": 1,
                    "content_digest": mon_item["content_digest"],
                    "effect_kind": "publish",
                },
            }
        ),
        encoding="utf-8",
    )
    stale_proc = run_cli(
        "item-transition",
        "--item-json",
        str(fri_review_ready),
        "--event-json",
        str(stale_approve_event),
    )
    assert stale_proc.returncode == 1

    valid_approve_event = tmp_path / "approve_friday_digest.event.json"
    valid_approve_event.write_text(
        json.dumps(
            {
                "event_id": "evt-approve-friday",
                "action": "approve",
                "expected_state": "review_ready",
                "expected_revision": 1,
                "occurred_at": "2026-12-16T01:10:00Z",
                "payload": {
                    "approval_ref": "approval-friday",
                    "revision": 1,
                    "content_digest": fri_item["content_digest"],
                    "effect_kind": "publish",
                },
            }
        ),
        encoding="utf-8",
    )
    valid_proc = run_cli(
        "item-transition",
        "--item-json",
        str(fri_review_ready),
        "--event-json",
        str(valid_approve_event),
    )
    assert valid_proc.returncode == 0, (valid_proc.stdout, valid_proc.stderr)
    assert json.loads(valid_proc.stdout)["item"]["state"] == "approved"

    # Metadata-only, unread path-only, source_sha256-only, or mismatched explicit digest fail closed.
    for unanchored in (
        base_meta,
        {**base_meta, "draft_path": "drafts/spring.md"},
        {**base_meta, "draft_markdown": "notes/spring_note.md"},
        {**base_meta, "source_sha256": "c" * 64},
        {**base_meta, "draft_markdown": friday_body, "draft_sha256": "0" * 64},
        {**base_meta, "content_digest": "a" * 64, "draft_sha256": "b" * 64},
    ):
        with pytest.raises(ValueError):
            normalize_legacy_content_ops_item(unanchored)


def test_unversioned_approved_recovery_rejects_conflicting_draft_or_digest_across_cli(
    tmp_path: Path,
) -> None:
    monday_text = "Launch on Monday."
    friday_text = "Launch on Friday."
    friday_hex = hashlib.sha256(friday_text.encode("utf-8")).hexdigest()

    def run_cli(*cli_args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "loopx.cli", "--format", "json", "content-ops", *cli_args],
            capture_output=True,
            text=True,
            check=False,
        )

    monday_in = tmp_path / "monday.intake.json"
    monday_in.write_text(
        json.dumps(
            {
                "item_id": "launch-item",
                "channel": "blog",
                "created_at": "2026-12-16T01:00:00Z",
                "draft_markdown": monday_text,
            }
        ),
        encoding="utf-8",
    )
    monday_norm = run_cli("item-normalize", "--input-json", str(monday_in))
    assert monday_norm.returncode == 0, (monday_norm.stdout, monday_norm.stderr)
    monday_item = json.loads(monday_norm.stdout)["item"]
    monday_item_file = tmp_path / "monday.canonical.json"
    monday_item_file.write_text(json.dumps(monday_item), encoding="utf-8")

    submit_ev = tmp_path / "submit.ev.json"
    submit_ev.write_text(
        json.dumps(
            {
                "event_id": "ev-sub-1",
                "action": "submit_review",
                "expected_state": "captured",
                "expected_revision": 1,
                "occurred_at": "2026-12-16T01:05:00Z",
            }
        ),
        encoding="utf-8",
    )
    sub_res = run_cli("item-transition", "--item-json", str(monday_item_file), "--event-json", str(submit_ev))
    assert sub_res.returncode == 0
    review_item_file = tmp_path / "monday.review_ready.json"
    review_item_file.write_text(json.dumps(json.loads(sub_res.stdout)["item"]), encoding="utf-8")

    approve_ev = tmp_path / "approve.ev.json"
    approve_ev.write_text(
        json.dumps(
            {
                "event_id": "ev-apr-1",
                "action": "approve",
                "expected_state": "review_ready",
                "expected_revision": 1,
                "occurred_at": "2026-12-16T01:10:00Z",
                "payload": {
                    "approval_ref": "apr-monday-1",
                    "revision": 1,
                    "content_digest": monday_item["content_digest"],
                    "effect_kind": "publish",
                },
            }
        ),
        encoding="utf-8",
    )
    apr_res = run_cli("item-transition", "--item-json", str(review_item_file), "--event-json", str(approve_ev))
    assert apr_res.returncode == 0
    approved_item = json.loads(apr_res.stdout)["item"]
    assert approved_item["state"] == "approved"

    unversioned_base = dict(approved_item)
    del unversioned_base["schema_version"]

    # Same-body recovery succeeds and keeps approved state in both commands.
    same_dir = tmp_path / "same_body"
    same_dir.mkdir()
    same_in = same_dir / "item.json"
    same_in.write_text(json.dumps({**unversioned_base, "draft_markdown": monday_text}), encoding="utf-8")
    same_out = tmp_path / "same.out.json"
    same_side = tmp_path / "same.side.json"
    same_norm = run_cli(
        "item-normalize",
        "--input-json",
        str(same_in),
        "--output-item-json",
        str(same_out),
        "--sidecar-json",
        str(same_side),
    )
    assert same_norm.returncode == 0, (same_norm.stdout, same_norm.stderr)
    assert json.loads(same_out.read_text(encoding="utf-8"))["state"] == "approved"
    same_inv = run_cli("queue-inventory", "--items-dir", str(same_dir), "--allow-legacy-compat")
    assert same_inv.returncode == 0
    assert json.loads(same_inv.stdout)["projection"]["items"][0]["state"] == "approved"

    # Conflicting body or conflicting draft_sha256 fails closed without creating outputs or delivery projection.
    for idx, conflict_extra in enumerate(
        (
            {"draft_markdown": friday_text},
            {"draft_sha256": friday_hex},
        ),
        start=1,
    ):
        c_dir = tmp_path / f"conflict_{idx}"
        c_dir.mkdir()
        c_in = c_dir / "item.json"
        c_in.write_text(json.dumps({**unversioned_base, **conflict_extra}), encoding="utf-8")
        c_out = tmp_path / f"conflict_{idx}.out.json"
        c_side = tmp_path / f"conflict_{idx}.side.json"

        c_norm = run_cli(
            "item-normalize",
            "--input-json",
            str(c_in),
            "--output-item-json",
            str(c_out),
            "--sidecar-json",
            str(c_side),
        )
        assert c_norm.returncode == 1
        assert not c_out.exists()
        assert not c_side.exists()

        c_inv = run_cli("queue-inventory", "--items-dir", str(c_dir), "--allow-legacy-compat")
        assert c_inv.returncode == 1
        c_inv_payload = json.loads(c_inv.stdout)
        assert c_inv_payload["ok"] is False
        assert c_inv_payload["projection"] is None


@pytest.mark.parametrize(
    ("rel_doc_path", "expected_ref"),
    [
        ("notes/team note.md", "team-note"),
        ("notes/活动.md", "legacy-intake:path-item"),
    ],
)
def test_doc_paths_with_spaces_or_non_ascii_require_explicit_digest_and_never_hash_path_string(
    tmp_path: Path,
    rel_doc_path: str,
    expected_ref: str,
) -> None:
    # Create the actual file on disk and mutate it from Monday to Friday to verify:
    # (1) path-only without digest is rejected (never hashes path text, never reads external file),
    # (2) supplying each draft's explicit draft_sha256 produces distinct digests while keeping safe content_ref.
    disk_doc = tmp_path / rel_doc_path
    disk_doc.parent.mkdir(parents=True, exist_ok=True)
    monday_bytes = b"Launch on Monday."
    friday_bytes = b"Launch on Friday."

    def run_cli(*cli_args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "loopx.cli", "--format", "json", "content-ops", *cli_args],
            capture_output=True,
            text=True,
            check=False,
        )

    for idx, raw_bytes in enumerate((monday_bytes, friday_bytes), start=1):
        disk_doc.write_bytes(raw_bytes)
        no_digest_dir = tmp_path / f"missing_digest_{idx}"
        no_digest_dir.mkdir()
        no_digest_in = no_digest_dir / "in.json"
        no_digest_in.write_text(
            json.dumps(
                {
                    "item_id": "path-item",
                    "channel": "blog",
                    "created_at": "2026-12-16T01:00:00Z",
                    "draft_markdown": rel_doc_path,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        missing_norm = run_cli("item-normalize", "--input-json", str(no_digest_in))
        missing_inv = run_cli("queue-inventory", "--items-dir", str(no_digest_dir), "--allow-legacy-compat")
        assert missing_norm.returncode == 1
        assert missing_inv.returncode == 1

    mon_with_digest = normalize_legacy_content_ops_item(
        {
            "item_id": "path-item",
            "channel": "blog",
            "created_at": "2026-12-16T01:00:00Z",
            "draft_markdown": rel_doc_path,
            "draft_sha256": hashlib.sha256(monday_bytes).hexdigest(),
        }
    )
    fri_with_digest = normalize_legacy_content_ops_item(
        {
            "item_id": "path-item",
            "channel": "blog",
            "created_at": "2026-12-16T01:00:00Z",
            "draft_markdown": rel_doc_path,
            "draft_sha256": hashlib.sha256(friday_bytes).hexdigest(),
        }
    )
    assert mon_with_digest["item"]["content_ref"] == expected_ref
    assert fri_with_digest["item"]["content_ref"] == expected_ref
    assert mon_with_digest["item"]["content_digest"] != fri_with_digest["item"]["content_digest"]

    # Contrast: single-line inline prose without path structure continues to compute UTF-8 digest.
    inline_single = normalize_legacy_content_ops_item(
        {
            "item_id": "path-item",
            "channel": "blog",
            "created_at": "2026-12-16T01:00:00Z",
            "draft_markdown": "Launch on Monday.",
        }
    )
    assert inline_single["item"]["content_digest"] == "sha256:" + hashlib.sha256(monday_bytes).hexdigest()
