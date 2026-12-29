"""Contract tests for the neutral 5-minute Standard Loop Packs starter."""

from __future__ import annotations

from dataclasses import replace
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType

import pytest

from loopx.control_plane.domain_pack_manifest import (
    qualify_domain_pack_execution,
    validate_domain_pack_manifest,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKS_ROOT = REPO_ROOT / "examples" / "loop-packs"
RUNNER = PACKS_ROOT / "run-standard-packs.py"
EXPECTED_PACKS = ("issue-fix", "exact-head-pr-review", "long-horizon-ablation")


def test_standard_loop_pack_manifests_are_valid_neutral_and_non_escalating() -> None:
    seen_pack_ids: set[str] = set()
    seen_capability_ids: set[str] = set()

    for slug in EXPECTED_PACKS:
        manifest_path = PACKS_ROOT / slug / "manifest.json"
        assert manifest_path.is_file(), f"missing manifest for {slug}"
        raw_text = manifest_path.read_text(encoding="utf-8")
        assert "lark" not in raw_text.lower(), f"standard pack {slug} must stay neutral"
        raw = json.loads(raw_text)

        validated = validate_domain_pack_manifest(raw)
        assert validated["ok"] is True, validated
        manifest = validated["manifest"]
        assert manifest["pack_id"] not in seen_pack_ids
        seen_pack_ids.add(manifest["pack_id"])
        assert manifest["authority_policy"]["grants_goal_authority"] is False
        assert manifest["authority_policy"]["grants_merge_authority"] is False

        cap_ids: list[str] = []
        for cap in manifest["capabilities"]:
            cap_id = cap["capability_id"]
            assert cap_id not in seen_capability_ids
            seen_capability_ids.add(cap_id)
            cap_ids.append(cap_id)
            assert (REPO_ROOT / cap["entrypoint"]).is_file(), cap["entrypoint"]

        receipt = qualify_domain_pack_execution(
            raw,
            env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
            byoc_guard={
                "ready": True,
                "reason": "offline_preview_synthetic",
                "telemetry_suppressed": True,
            },
            mounted_verify_tree_packs=[],
            available_capabilities=cap_ids,
        )
        assert receipt["qualified"] is True, receipt


def test_standard_loop_pack_runner_executes_all_three_packs_and_labels_preview() -> None:
    validated_proc = subprocess.run(
        [sys.executable, str(RUNNER), "--validate-only", "--format", "json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    validated_payload = json.loads(validated_proc.stdout)
    assert validated_payload["ok"] is True
    assert validated_payload["validate_only"] is True
    assert validated_payload["byoc_observation_mode"] == "synthetic_offline_preview"
    assert [item["slug"] for item in validated_payload["packs"]] == list(EXPECTED_PACKS)
    assert all(len(item["manifest_digest"]) == 64 for item in validated_payload["packs"])

    exec_proc = subprocess.run(
        [sys.executable, str(RUNNER), "--pack", "all", "--format", "json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    exec_payload = json.loads(exec_proc.stdout)
    assert exec_payload["ok"] is True
    assert [item["slug"] for item in exec_payload["packs"]] == list(EXPECTED_PACKS)
    for item in exec_payload["packs"]:
        assert item["ok"] is True, item
        assert item["smoke_executed"] is True
        assert item["byoc_observation_mode"] == "synthetic_offline_preview"
        assert item["grants_goal_authority"] is False
        assert item["grants_merge_authority"] is False


def test_standard_loop_pack_runner_custom_manifest_and_fail_closed_io(
    tmp_path: Path,
) -> None:
    valid_manifest = PACKS_ROOT / "issue-fix" / "manifest.json"
    ok_proc = subprocess.run(
        [sys.executable, str(RUNNER), "--manifest", str(valid_manifest), "--format", "json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    ok_payload = json.loads(ok_proc.stdout)
    assert ok_payload["ok"] is True
    assert ok_payload["packs"][0]["pack_id"] == "standard.issue_fix"

    # Symlink rejected fail-closed.
    link_path = tmp_path / "manifest-link.json"
    link_path.symlink_to(valid_manifest)
    sym_proc = subprocess.run(
        [sys.executable, str(RUNNER), "--manifest", str(link_path), "--format", "json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert sym_proc.returncode == 1
    sym_payload = json.loads(sym_proc.stdout)
    assert sym_payload["ok"] is False
    assert sym_payload["packs"][0]["stage"] == "manifest_read"

    # Malformed JSON returns structured error without traceback.
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{invalid", encoding="utf-8")
    bad_proc = subprocess.run(
        [sys.executable, str(RUNNER), "--manifest", str(bad_json), "--format", "json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert bad_proc.returncode == 1
    assert json.loads(bad_proc.stdout)["packs"][0]["stage"] == "manifest_read"

    # Oversized manifest rejected fail-closed.
    big_file = tmp_path / "oversized.json"
    big_file.write_bytes(b" " * (262_144 + 32))
    big_proc = subprocess.run(
        [sys.executable, str(RUNNER), "--manifest", str(big_file), "--format", "json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert big_proc.returncode == 1
    assert "ceiling" in json.loads(big_proc.stdout)["packs"][0]["error"].lower()

    # FIFO rejected without blocking.
    if hasattr(os, "mkfifo"):
        fifo_path = tmp_path / "manifest.fifo"
        os.mkfifo(fifo_path)
        fifo_proc = subprocess.run(
            [sys.executable, str(RUNNER), "--manifest", str(fifo_path), "--format", "json"],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        assert fifo_proc.returncode == 1
        assert json.loads(fifo_proc.stdout)["packs"][0]["stage"] == "manifest_read"


def test_standard_loop_pack_runner_rejects_unknown_pack() -> None:
    rejected = subprocess.run(
        [sys.executable, str(RUNNER), "--pack", "nonexistent-pack"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert rejected.returncode != 0


def test_empty_manifest_does_not_select_the_default_workflows() -> None:
    result = subprocess.run(
        [sys.executable, str(RUNNER), "--manifest", "", "--format", "json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False and payload["validate_only"] is True
    (record,) = payload["packs"]
    assert record["slug"] == "custom" and record["stage"] == "manifest_read"
    assert not record.get("smoke_executed") and "receipt_digest" not in record


@pytest.mark.parametrize("manifest", ["", str(PACKS_ROOT / "issue-fix" / "manifest.json")])
def test_manifest_conflicts_with_explicit_pack(manifest: str) -> None:
    conflict_proc = subprocess.run(
        [sys.executable, str(RUNNER), "--manifest", manifest, "--pack", "issue-fix"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert conflict_proc.returncode == 2
    assert "--manifest cannot be combined with --pack" in conflict_proc.stderr


def test_standard_loop_pack_runner_rejects_authority_escalation(tmp_path: Path) -> None:
    valid_manifest = PACKS_ROOT / "issue-fix" / "manifest.json"
    escalating = json.loads(valid_manifest.read_text(encoding="utf-8"))
    escalating["authority_policy"]["grants_merge_authority"] = True
    escalating_path = tmp_path / "escalating.json"
    escalating_path.write_text(json.dumps(escalating), encoding="utf-8")
    esc_proc = subprocess.run(
        [sys.executable, str(RUNNER), "--manifest", str(escalating_path), "--format", "json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert esc_proc.returncode == 1
    esc_payload = json.loads(esc_proc.stdout)
    assert esc_payload["ok"] is False
    assert esc_payload["packs"][0]["stage"] == "manifest_validation"


def test_standard_loop_pack_runner_live_byoc_fails_closed_without_host_isolation() -> None:
    clean_env = dict(os.environ)
    clean_env.pop("LOOPX_BYOC_ZERO_EGRESS", None)
    live_proc = subprocess.run(
        [
            sys.executable,
            str(RUNNER),
            "--pack",
            "exact-head-pr-review",
            "--validate-only",
            "--live-byoc",
            "--format",
            "json",
        ],
        cwd=REPO_ROOT,
        env=clean_env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert live_proc.returncode == 1
    live_payload = json.loads(live_proc.stdout)
    assert live_payload["ok"] is False
    assert live_payload["byoc_observation_mode"] == "live_host_probe"
    assert live_payload["packs"][0]["byoc_observation_mode"] == "live_host_probe"
    assert live_payload["packs"][0]["stage"] == "qualification"


def test_bilingual_standard_loop_pack_guides_declare_node24_and_stay_neutral() -> None:
    en_guide = (REPO_ROOT / "docs" / "guides" / "standard-loop-packs.md").read_text(
        encoding="utf-8"
    )
    zh_guide = (
        REPO_ROOT / "docs" / "guides" / "standard-loop-packs.zh-CN.md"
    ).read_text(encoding="utf-8")
    assert "24.21.0" in en_guide
    assert "24.21.0" in zh_guide
    assert "Node.js 22" not in en_guide
    assert "synthetic_offline_preview" in en_guide
    assert "synthetic_offline_preview" in zh_guide
    assert "--live-byoc" in en_guide
    assert "--live-byoc" in zh_guide
    assert "live_host_probe" in en_guide
    assert "live_host_probe" in zh_guide


def test_standard_loop_pack_runner_rejects_hard_links_and_symlinked_parents(
    tmp_path: Path,
) -> None:
    valid_manifest = PACKS_ROOT / "issue-fix" / "manifest.json"
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    copied = real_dir / "manifest.json"
    copied.write_text(valid_manifest.read_text(encoding="utf-8"), encoding="utf-8")

    hard_link = tmp_path / "manifest-hardlink.json"
    os.link(copied, hard_link)
    hl_proc = subprocess.run(
        [sys.executable, str(RUNNER), "--manifest", str(hard_link), "--format", "json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert hl_proc.returncode == 1
    hl_payload = json.loads(hl_proc.stdout)
    assert hl_payload["ok"] is False
    assert hl_payload["packs"][0]["stage"] == "manifest_read"
    assert "hard link" in hl_payload["packs"][0]["error"].lower()

    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    fresh_manifest = fresh_dir / "manifest.json"
    fresh_manifest.write_text(valid_manifest.read_text(encoding="utf-8"), encoding="utf-8")
    link_dir = tmp_path / "symlink-parent"
    link_dir.symlink_to(fresh_dir)
    sym_proc = subprocess.run(
        [
            sys.executable,
            str(RUNNER),
            "--manifest",
            str(link_dir / "manifest.json"),
            "--format",
            "json",
        ],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert sym_proc.returncode == 1
    sym_payload = json.loads(sym_proc.stdout)
    assert sym_payload["ok"] is False
    assert sym_payload["packs"][0]["stage"] == "manifest_read"
    assert "symlink" in sym_payload["packs"][0]["error"].lower()


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("run_standard_packs", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def test_standard_pack_rejects_misplaced_manifest_before_qualification_or_smoke(
    runner: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("a mismatched pack must never qualify or launch its smoke")

    monkeypatch.setattr(runner, "qualify_domain_pack_execution", unexpected)
    monkeypatch.setattr(runner, "_isolated_smoke_env", unexpected)
    issue = runner.STANDARD_PACK_BY_SLUG["issue-fix"]
    review = runner.STANDARD_PACK_BY_SLUG["exact-head-pr-review"]
    for selected, misplaced in ((issue, review), (review, issue)):
        swapped = replace(selected, manifest_relpath=misplaced.manifest_relpath)
        result = runner.verify_standard_pack(swapped)
        assert not result["ok"] and result["stage"] == "manifest_validation"
        assert result["slug"] == selected.slug
        assert result["smoke_executed"] is False and "receipt_digest" not in result

    raw = json.loads((REPO_ROOT / issue.manifest_relpath).read_text(encoding="utf-8"))
    by_kind = {cap["kind"]: cap for cap in raw["capabilities"]}
    operator, verifier = by_kind["operator"], by_kind["verifier"]
    other = dict(verifier, entrypoint=review.smoke_relpath)
    path = tmp_path / "manifest.json"
    candidate = replace(issue, manifest_relpath=str(path))
    for invalid in (
        dict(raw, pack_id=review.pack_id),
        dict(raw, capabilities=[dict(operator, entrypoint="loopx/pr_review.py"), verifier]),
        dict(raw, capabilities=[verifier]),
        dict(raw, capabilities=[operator, verifier, dict(operator, capability_id="extra.operator")]),
        dict(raw, capabilities=[operator, other]),
        dict(raw, capabilities=[operator, dict(verifier, kind="adapter")]),
        dict(raw, capabilities=[operator, verifier, dict(other, capability_id="extra.verifier")]),
    ):
        path.write_text(json.dumps(invalid), encoding="utf-8")
        result = runner.verify_standard_pack(candidate, validate_only=True)
        assert not result["ok"] and result["stage"] == "manifest_validation"
        assert result["smoke_executed"] is False and "receipt_digest" not in result


def test_standard_loop_pack_runner_does_not_forward_env_secrets_or_self_certify_capabilities(
    monkeypatch: pytest.MonkeyPatch,
    runner: ModuleType,
) -> None:
    captured: list[dict[str, object]] = []
    original_qualify = runner.qualify_domain_pack_execution

    def _spy_qualify(*args: object, **kwargs: object) -> dict[str, object]:
        captured.append(dict(kwargs))
        receipt = original_qualify(*args, **kwargs)
        assert isinstance(receipt, dict)
        return receipt

    monkeypatch.setattr(runner, "qualify_domain_pack_execution", _spy_qualify)
    monkeypatch.setenv("LOOPX_TEST_SECRET_TOKEN", "do-not-forward")
    monkeypatch.delenv("LOOPX_BYOC_ZERO_EGRESS", raising=False)

    res = runner.verify_manifest_file(
        PACKS_ROOT / "exact-head-pr-review" / "manifest.json",
        standard=runner.STANDARD_PACK_BY_SLUG["exact-head-pr-review"],
        live_byoc=True,
    )
    assert res["ok"] is False
    assert captured
    assert "env" not in captured[-1]
    assert "available_capabilities" not in captured[-1]


def test_standard_loop_pack_runner_forwards_capability_registry_observations_when_supported(
    monkeypatch: pytest.MonkeyPatch,
    runner: ModuleType,
) -> None:
    from loopx.capabilities import catalog as capability_catalog

    observed_kwargs: list[dict[str, object]] = []
    sample_obs = [
        {
            "capability_id": "change-quality-qualification",
            "origin": "builtin",
            "installed": True,
            "enabled": True,
            "ready": True,
            "requires_network": False,
        }
    ]
    monkeypatch.setattr(
        capability_catalog,
        "domain_pack_capability_observations",
        lambda: sample_obs,
        raising=False,
    )

    def _qualify_with_registry(
        manifest: object,
        *,
        env: object = None,
        byoc_guard: object = None,
        mounted_verify_tree_packs: object = None,
        registered_capabilities: object = None,
    ) -> dict[str, object]:
        observed_kwargs.append(
            {
                "env": env,
                "byoc_guard": byoc_guard,
                "mounted_verify_tree_packs": mounted_verify_tree_packs,
                "registered_capabilities": registered_capabilities,
            }
        )
        return {"qualified": True, "receipt_digest": "a" * 64}

    monkeypatch.setattr(runner, "qualify_domain_pack_execution", _qualify_with_registry)
    res = runner.verify_manifest_file(
        PACKS_ROOT / "issue-fix" / "manifest.json",
        standard=runner.STANDARD_PACK_BY_SLUG["issue-fix"],
        live_byoc=False,
    )
    assert res["ok"] is True
    assert observed_kwargs
    assert observed_kwargs[-1]["registered_capabilities"] == sample_obs


def test_starter_checks_survive_parent_environment(
    runner: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Use the actual runner and a deliberately failing check in a disposable pack.
    spec = runner.STANDARD_PACK_BY_SLUG["long-horizon-ablation"]
    manifest = tmp_path / spec.manifest_relpath
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes((REPO_ROOT / spec.manifest_relpath).read_bytes())
    for cap in json.loads(manifest.read_bytes())["capabilities"]:
        path = tmp_path / cap["entrypoint"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (tmp_path / spec.smoke_relpath).write_text(
        "import json, os, pathlib\n"
        "home = pathlib.Path.home()\n"
        "observed = [os.environ.get('LOOPX_BYOC_ZERO_EGRESS'), "
        "os.environ.get('LOOPX_USAGE_PING'), 'GIT_DIR' in os.environ, "
        "'LOOPX_TEST_SECRET_TOKEN' in os.environ, "
        "pathlib.Path(os.environ['LOOPX_RUNTIME_ROOT']) == home / '.loopx']\n"
        "pathlib.Path('observed.json').write_text(json.dumps(observed))\n"
        "assert False, 'negative control'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(runner, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("PYTHONOPTIMIZE", "1")
    monkeypatch.setenv("GIT_DIR", "unrelated-repository")
    monkeypatch.setenv("LOOPX_TEST_SECRET_TOKEN", "synthetic")
    monkeypatch.setenv("LOOPX_BYOC_ZERO_EGRESS", "1")
    monkeypatch.setenv("LOOPX_USAGE_PING", "1")
    result = runner.verify_standard_pack(spec)
    assert result["smoke_executed"] and not result["ok"]
    assert result["stage"] == "smoke_execution" and result["returncode"] == 1
    assert "negative control" in result["stderr_tail"]
    assert json.loads((tmp_path / "observed.json").read_bytes()) == ["1", "0", False, False, True]
