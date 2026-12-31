"""End-to-end and fail-closed tests for the native `loopx domain-pack` CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_loopx(
    *args: str, env_override: dict[str, str] | None = None, cwd: Path = REPO_ROOT
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    if env_override:
        env.update(env_override)
    return subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from loopx.entrypoint import main; raise SystemExit(main(sys.argv[1:]))",
            *args,
        ],
        cwd=cwd,
        env=env,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )


def test_importing_domain_pack_cli_defers_heavy_runtime_modules() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import argparse, json, sys
from loopx.cli_commands.domain_pack import register_domain_pack_commands

parser = argparse.ArgumentParser()
subparsers = parser.add_subparsers(dest="command")
register_domain_pack_commands(
    subparsers,
    lambda sub: sub.add_argument("--format", choices=("markdown", "json"), default="markdown"),
)
parsed = parser.parse_args(["domain-pack", "show", "issue-fix"])
forbidden = [
    "loopx.domain_packs.catalog",
    "loopx.control_plane.domain_pack_manifest",
    "loopx.control_plane.runtime.byoc_zero_egress",
    "loopx.extensions.runtime",
]
print(json.dumps({
    "slug": parsed.slug,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
""",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["slug"] == "issue-fix"
    assert payload["loaded_forbidden"] == []


def test_cli_domain_pack_list_and_show_are_neutral_and_non_escalating() -> None:
    listed = _run_loopx("domain-pack", "list", "--format", "json")
    assert listed.returncode == 0, listed.stderr
    payload = json.loads(listed.stdout)
    assert payload["ok"] is True
    assert payload["pack_count"] == 3
    assert payload["neutral"] is True
    assert payload["grants_goal_authority"] is False
    assert payload["grants_merge_authority"] is False
    assert [item["slug"] for item in payload["packs"]] == [
        "issue-fix",
        "exact-head-pr-review",
        "long-horizon-ablation",
    ]
    assert "lark" not in listed.stdout.lower()

    shown = _run_loopx("domain-pack", "show", "exact-head-pr-review", "--format", "json")
    assert shown.returncode == 0, shown.stderr
    show_payload = json.loads(shown.stdout)
    assert show_payload["ok"] is True
    assert show_payload["pack"]["pack_id"] == "standard.exact_head_pr_review"
    assert len(show_payload["pack"]["manifest_digest"]) == 64

    missing = _run_loopx("domain-pack", "show", "nonexistent-pack", "--format", "json")
    assert missing.returncode == 1
    missing_payload = json.loads(missing.stdout)
    assert missing_payload["ok"] is False
    assert missing_payload["available_slugs"] == [
        "issue-fix",
        "exact-head-pr-review",
        "long-horizon-ablation",
    ]

    md_list = _run_loopx("domain-pack", "list")
    assert md_list.returncode == 0, md_list.stderr
    assert "standard.issue_fix" in md_list.stdout
    assert "standard.exact_head_pr_review" in md_list.stdout
    assert "standard.long_horizon_ablation" in md_list.stdout

    commands_out = _run_loopx("commands", "--format", "json")
    assert commands_out.returncode == 0, commands_out.stderr
    assert "loopx domain-pack" in commands_out.stdout


def test_default_destination_uses_the_resolved_template(tmp_path: Path) -> None:
    args = ("domain-pack", "init", " issue-fix ", "--format", "json")
    target = Path("packages") / "loopx-pack-issue-fix"
    preview = _run_loopx(*args, cwd=tmp_path)
    assert preview.returncode == 0, preview.stderr
    assert Path(json.loads(preview.stdout)["destination"]) == target
    assert not (tmp_path / "packages").exists()

    created = _run_loopx(*args, "--execute", cwd=tmp_path)
    assert created.returncode == 0, created.stderr
    assert (tmp_path / target / "manifest.json").is_file()
    repeat = _run_loopx(
        "domain-pack", "init", "issue-fix", "--execute", "--format", "json", cwd=tmp_path
    )
    assert repeat.returncode == 1
    assert "overwrite" in json.loads(repeat.stdout)["error"]
    assert list((tmp_path / "packages").iterdir()) == [tmp_path / target]


def test_cli_domain_pack_init_validate_qualify_and_refuse_overwrite(
    tmp_path: Path,
) -> None:
    dest = tmp_path / "my-issue-pack"

    # Dry-run preview writes nothing.
    preview = _run_loopx(
        "domain-pack",
        "init",
        "issue-fix",
        "--destination",
        str(dest),
        "--pack-id",
        "community.issue_fix_demo",
        "--format",
        "json",
    )
    assert preview.returncode == 0, preview.stderr
    preview_payload = json.loads(preview.stdout)
    assert preview_payload["ok"] is True
    assert preview_payload["dry_run"] is True
    assert preview_payload["executed"] is False
    assert not dest.exists()

    # Execute materializes manifest.json and README.md.
    executed = _run_loopx(
        "domain-pack",
        "init",
        "issue-fix",
        "--destination",
        str(dest),
        "--pack-id",
        "community.issue_fix_demo",
        "--execute",
        "--format",
        "json",
    )
    assert executed.returncode == 0, executed.stderr
    exec_payload = json.loads(executed.stdout)
    assert exec_payload["ok"] is True
    assert exec_payload["dry_run"] is False
    assert exec_payload["executed"] is True
    assert sorted(exec_payload["written_files"]) == ["README.md", "manifest.json"]
    manifest_file = dest / "manifest.json"
    assert manifest_file.is_file()
    assert (dest / "README.md").is_file()

    # Second execute fails closed rather than overwriting existing files.
    overwrite = _run_loopx(
        "domain-pack",
        "init",
        "issue-fix",
        "--destination",
        str(dest),
        "--execute",
        "--format",
        "json",
    )
    assert overwrite.returncode == 1
    overwrite_payload = json.loads(overwrite.stdout)
    assert overwrite_payload["ok"] is False
    assert "overwrite" in overwrite_payload["error"].lower()

    # Follow the generated instructions from the pack directory. The caller's
    # project need not define LoopX's test extra or contain a LoopX checkout.
    lines = (dest / "README.md").read_text(encoding="utf-8").splitlines()
    validate = "loopx domain-pack validate --manifest manifest.json --format json"
    qualify = "loopx domain-pack qualify --manifest manifest.json --offline-preview --format json"
    assert validate in lines and qualify in lines
    validated = _run_loopx(*validate.split()[1:], cwd=dest)
    assert validated.returncode == 0, validated.stderr
    val_payload = json.loads(validated.stdout)
    assert val_payload["ok"] is True
    assert val_payload["manifest_digest"] == exec_payload["manifest_digest"]

    preview_qual = _run_loopx(*qualify.split()[1:], cwd=dest)
    assert preview_qual.returncode == 0, preview_qual.stderr
    qual_payload = json.loads(preview_qual.stdout)
    assert qual_payload["ok"] is True
    assert qual_payload["qualified"] is True
    assert qual_payload["manifest_digest"] == val_payload["manifest_digest"]
    assert qual_payload["byoc_observation_mode"] == "synthetic_offline_preview"
    assert qual_payload["grants_goal_authority"] is False
    assert qual_payload["grants_merge_authority"] is False

    # Qualify without --offline-preview and without LOOPX_BYOC_ZERO_EGRESS fails closed honestly.
    live_qual = _run_loopx(
        "domain-pack",
        "qualify",
        "--manifest",
        str(manifest_file),
        "--format",
        "json",
        env_override={"LOOPX_BYOC_ZERO_EGRESS": "0"},
    )
    assert live_qual.returncode == 1
    live_payload = json.loads(live_qual.stdout)
    assert live_payload["ok"] is False
    assert live_payload["qualified"] is False
    assert live_payload["byoc_observation_mode"] == "live_host_probe"


def test_cli_domain_pack_validate_rejects_symlink_fifo_malformed_and_oversized(
    tmp_path: Path,
) -> None:
    real_file = tmp_path / "real.json"
    real_file.write_text("{}", encoding="utf-8")

    # Symlink rejected fail-closed.
    link = tmp_path / "manifest-link.json"
    link.symlink_to(real_file)
    sym_res = _run_loopx("domain-pack", "validate", "--manifest", str(link), "--format", "json")
    assert sym_res.returncode == 1
    sym_payload = json.loads(sym_res.stdout)
    assert sym_payload["ok"] is False

    # Malformed JSON rejected fail-closed.
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    bad_res = _run_loopx("domain-pack", "validate", "--manifest", str(bad_json), "--format", "json")
    assert bad_res.returncode == 1
    assert json.loads(bad_res.stdout)["ok"] is False

    # Oversized file rejected fail-closed.
    big_file = tmp_path / "oversized.json"
    big_file.write_bytes(b" " * (262_144 + 16))
    big_res = _run_loopx("domain-pack", "validate", "--manifest", str(big_file), "--format", "json")
    assert big_res.returncode == 1
    assert "ceiling" in json.loads(big_res.stdout)["error"].lower()

    # FIFO rejected fail-closed without blocking.
    if hasattr(os, "mkfifo"):
        fifo_path = tmp_path / "manifest.fifo"
        os.mkfifo(fifo_path)
        fifo_res = _run_loopx(
            "domain-pack",
            "validate",
            "--manifest",
            str(fifo_path),
            "--format",
            "json",
        )
        assert fifo_res.returncode == 1
        assert json.loads(fifo_res.stdout)["ok"] is False


@pytest.mark.parametrize("slug", ["issue-fix", "exact-head-pr-review", "long-horizon-ablation"])
def test_cli_domain_pack_init_rejects_symlink_destination(tmp_path: Path, slug: str) -> None:
    real_dir = tmp_path / f"real-{slug}"
    real_dir.mkdir()
    link_dir = tmp_path / f"link-{slug}"
    link_dir.symlink_to(real_dir)

    res = _run_loopx(
        "domain-pack",
        "init",
        slug,
        "--destination",
        str(link_dir),
        "--execute",
        "--format",
        "json",
    )
    assert res.returncode == 1
    payload = json.loads(res.stdout)
    assert payload["ok"] is False
    assert "symlink" in payload["error"].lower()


def test_cli_domain_pack_init_rejects_symlinked_parent_directory(tmp_path: Path) -> None:
    real_parent = tmp_path / "real-parent"
    real_parent.mkdir()
    link_parent = tmp_path / "link-parent"
    link_parent.symlink_to(real_parent)
    nested_dest = link_parent / "nested-pack"

    res = _run_loopx(
        "domain-pack",
        "init",
        "issue-fix",
        "--destination",
        str(nested_dest),
        "--execute",
        "--format",
        "json",
    )
    assert res.returncode == 1
    payload = json.loads(res.stdout)
    assert payload["ok"] is False
    assert "symlink" in payload["error"].lower()
    assert not (real_parent / "nested-pack").exists()


def test_domain_pack_catalog_uses_persistent_effect_runtime_without_cold_subprocesses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.domain_packs import catalog as catalog_adapter
    from loopx.control_plane.domain_pack_manifest import DomainPackManifestTransportError
    from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeRemoteError

    # Warm persistent Effect RPC once, then forbid any new subprocess.run calls.
    warmup = catalog_adapter.list_standard_loop_packs()
    assert warmup["ok"] is True

    def _forbid_subprocess(*args: object, **kwargs: object) -> object:
        raise AssertionError(f"unexpected cold subprocess spawn: {args!r}")

    monkeypatch.setattr(subprocess, "run", _forbid_subprocess)
    listed = catalog_adapter.list_standard_loop_packs()
    assert listed["pack_count"] == 3
    shown = catalog_adapter.show_standard_loop_pack("issue-fix")
    assert shown["ok"] is True
    planned = catalog_adapter.scaffold_standard_loop_pack(template="issue-fix", execute=False)
    assert planned["ok"] is True

    monkeypatch.setattr(
        catalog_adapter,
        "effect_runtime_result",
        lambda method, params: (_ for _ in ()).throw(
            EffectRuntimeRemoteError(
                "synthetic remote error",
                error_kind="internal",
                diagnostic_code="internal_error",
            )
        ),
    )
    with pytest.raises(
        DomainPackManifestTransportError,
        match="domain_pack.standard_packs.list",
    ):
        catalog_adapter.list_standard_loop_packs()


def test_domain_pack_cli_runs_without_registry_when_both_default_registries_exist(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    (fake_home / ".loopx").mkdir(parents=True)
    (fake_home / ".loopx" / "registry.json").write_text("{}", encoding="utf-8")
    (fake_home / ".codex" / "loopx").mkdir(parents=True)
    (fake_home / ".codex" / "loopx" / "registry.json").write_text("{}", encoding="utf-8")

    res = _run_loopx(
        "domain-pack",
        "list",
        "--format",
        "json",
        env_override={"HOME": str(fake_home)},
    )
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
    assert payload["pack_count"] == 3

    cli_res = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "domain-pack", "list", "--format", "json"],
        cwd=str(tmp_path),
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT), "HOME": str(fake_home)},
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    assert cli_res.returncode == 0, cli_res.stderr
    cli_payload = json.loads(cli_res.stdout)
    assert cli_payload["ok"] is True
    assert cli_payload["pack_count"] == 3


def test_domain_pack_manifest_read_rejects_hard_links_and_symlinked_parents(
    tmp_path: Path,
) -> None:
    from loopx.domain_packs import catalog as catalog_adapter

    scaffold = catalog_adapter.scaffold_standard_loop_pack(
        template="issue-fix",
        destination=tmp_path / "pack",
        execute=True,
    )
    assert scaffold["ok"] is True
    manifest = tmp_path / "pack" / "manifest.json"

    # Hard-linked manifest must fail closed.
    hard_link = tmp_path / "manifest-hardlink.json"
    os.link(manifest, hard_link)
    with pytest.raises(ValueError, match="hard link"):
        catalog_adapter.load_domain_pack_manifest_file(hard_link)

    # Symlinked parent directory must fail closed.
    real_dir = tmp_path / "real-dir"
    real_dir.mkdir()
    isolated_manifest = real_dir / "manifest.json"
    isolated_manifest.write_text(manifest.read_text(encoding="utf-8"), encoding="utf-8")
    link_dir = tmp_path / "link-dir"
    link_dir.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlink"):
        catalog_adapter.load_domain_pack_manifest_file(link_dir / "manifest.json")


def test_domain_pack_qualify_does_not_self_certify_manifest_capabilities(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.domain_packs import catalog as catalog_adapter

    catalog_adapter.scaffold_standard_loop_pack(
        template="issue-fix",
        destination=tmp_path / "pack",
        execute=True,
    )
    manifest = tmp_path / "pack" / "manifest.json"

    captured: list[dict[str, object]] = []
    original_qualify = catalog_adapter.qualify_domain_pack_execution

    def _spy_qualify(*args: object, **kwargs: object) -> dict[str, object]:
        captured.append(dict(kwargs))
        return original_qualify(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(catalog_adapter, "qualify_domain_pack_execution", _spy_qualify)

    # Without caller-supplied allow list, available_capabilities must remain None (never self-granted).
    receipt = catalog_adapter.qualify_domain_pack_manifest_file(
        manifest, offline_preview=True
    )
    assert receipt["ok"] is True
    assert captured[-1]["available_capabilities"] is None

    # Explicit caller allow list with missing capability must fail closed.
    denied = catalog_adapter.qualify_domain_pack_manifest_file(
        manifest,
        available_capabilities=["standard.issue_fix.operator.loop"],
        offline_preview=True,
    )
    assert denied["ok"] is False
    assert any(
        v.get("code") == "missing_runtime_capability"
        for v in denied.get("violations", [])
    )


def test_cli_domain_pack_init_rejects_multiline_title_injection(
    tmp_path: Path,
) -> None:
    dest = tmp_path / "injected-pack"
    res = _run_loopx(
        "domain-pack",
        "init",
        "issue-fix",
        "--destination",
        str(dest),
        "--title",
        "Safe Title\n## Injected Section",
        "--execute",
        "--format",
        "json",
    )
    assert res.returncode == 1
    payload = json.loads(res.stdout)
    assert payload["ok"] is False
    assert any(
        v.get("code") == "invalid_scaffold_control_chars" and v.get("field") == "title"
        for v in payload.get("violations", [])
    )
    assert not dest.exists()
