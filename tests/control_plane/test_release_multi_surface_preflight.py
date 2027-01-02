from __future__ import annotations

import json
import runpy
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "release_multi_surface_preflight.py"
DSH_TARBALL = (
    "https://github.com/loopx-project/loopx/releases/download/dsh-loopx-plugin-v0.1.1-beta.7/"
    "dsh-loopx-plugin-0.1.1-beta.7.tgz"
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def _create_fixture_repo(tmp_path: Path, *, core_version: str = "2.4.0", dsh_version: str = "0.1.1-beta.7") -> Path:
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", str(remote))

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Fixture User")
    _git(repo, "config", "user.email", "fixture@example.com")

    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "loopx"\nversion = "{core_version}"\n',
        encoding="utf-8",
    )
    (repo / "loopx" / "control_plane" / "testing").mkdir(parents=True)
    (repo / "loopx" / "__init__.py").write_text(f'__version__ = "{core_version}"\n', encoding="utf-8")
    (repo / "loopx" / "control_plane" / "testing" / "release_metadata.py").write_text(
        (REPO_ROOT / "loopx" / "control_plane" / "testing" / "release_metadata.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (repo / "man").mkdir()
    (repo / "man" / "loopx.1").write_text(".TH LOOPX 1\n", encoding="utf-8")

    desktop = repo / "apps" / "desktop" / "loopx-control-plane" / "src-tauri"
    desktop.mkdir(parents=True)
    (repo / "apps" / "desktop" / "loopx-control-plane" / "package.json").write_text(
        '{"name": "@loopx/control-plane-desktop", "version": "0.1.0"}\n',
        encoding="utf-8",
    )
    (desktop / "Cargo.toml").write_text('[package]\nname = "loopx-control-plane"\nversion = "0.1.0"\n', encoding="utf-8")
    (desktop / "tauri.conf.json").write_text(
        json.dumps(
            {
                "version": "0.1.0",
                "plugins": {
                    "updater": {
                        "pubkey": "fixture-pubkey",
                        "endpoints": ["https://github.com/loopx-project/loopx/releases/download/desktop-stable/desktop-updater.json"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (repo / "scripts").mkdir()
    (repo / "scripts" / "desktop_macos_signing.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    (repo / "scripts" / "desktop_release_artifacts.py").write_text(
        (REPO_ROOT / "scripts" / "desktop_release_artifacts.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    dsh = repo / "packages" / "dsh-loopx-plugin"
    dsh.mkdir(parents=True)
    (dsh / "package.json").write_text(
        json.dumps(
            {
                "name": "dsh-loopx-plugin",
                "version": dsh_version,
                "keywords": ["dsh-plugin"],
                "dsh": {"bundle": {"patch": "./cordis.patch.yml"}},
                "repository": {"type": "git", "url": "git+https://github.com/loopx-project/loopx.git"},
            }
        ),
        encoding="utf-8",
    )
    (dsh / "cordis.patch.yml").write_text("patches: {}\n", encoding="utf-8")
    (dsh / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")

    notes_dir = repo / "docs" / "product" / "releases"
    notes_dir.mkdir(parents=True)
    (notes_dir / f"v{core_version}.md").write_text(
        "## Release Decision\n\nGuide: https://my.feishu.cn/docx/FixtureDoc123\n\n### 升级决策\n\n验证完成。\n",
        encoding="utf-8",
    )

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "fixture release candidate")
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-u", "origin", "HEAD:refs/heads/stable")
    _git(repo, "push", "-u", "origin", "HEAD:refs/heads/main")
    _git(repo, "fetch", "origin")
    return repo


def test_real_checkout_offline_preflight_passes() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--repo-root",
            str(REPO_ROOT),
            "--format",
            "json",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["schema_version"] == "loopx_multi_surface_release_preflight_v1"
    assert payload["ready_for_local_qualification"] is True
    assert payload["published_complete"] is None
    assert set(payload["surfaces"]) == {"core", "desktop", "dsh", "notes"}


def test_fixture_offline_detects_dirty_tree_forbidden_note_path_and_version_mismatch(tmp_path: Path) -> None:
    mod = runpy.run_path(str(SCRIPT_PATH))
    run_preflight = mod["run_preflight"]
    repo = _create_fixture_repo(tmp_path)

    clean = run_preflight(repo_root=repo, selected_surfaces=("core", "desktop", "dsh", "notes"), require_clean=True)
    assert clean["ok"] is True

    # Dirty tracked file fails --require-clean
    (repo / "man" / "loopx.1").write_text(".TH LOOPX 1 modified\n", encoding="utf-8")
    # Forbidden local path string breaks notes local_ok
    (repo / "docs" / "product" / "releases" / "v2.4.0.md").write_text(
        "## Release Decision\nBad path /Users/example/work\n### 升级决策\n",
        encoding="utf-8",
    )
    bad = run_preflight(repo_root=repo, selected_surfaces=("core", "notes"), require_clean=True)
    assert bad["ok"] is False
    assert bad["surfaces"]["core"]["tracked_clean"] is False
    assert bad["surfaces"]["core"]["local_ok"] is False
    assert bad["surfaces"]["notes"]["public_boundary_clean"] is False
    assert bad["surfaces"]["notes"]["local_ok"] is False

    # Version mismatch fails metadata loader
    (repo / "loopx" / "__init__.py").write_text('__version__ = "2.5.0"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="version mismatch"):
        run_preflight(repo_root=repo, selected_surfaces=("core",))


@pytest.fixture(scope="module")
def published_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    # Only the readers share a checkout. Tests that edit notes or metadata create their own.
    return _create_fixture_repo(tmp_path_factory.mktemp("published"))


def _published_release(_repo: str, tag: str) -> dict[str, Any]:
    published = {"available": True, "exists": True, "is_draft": False, "is_prerelease": tag != "v2.4.0"}
    if tag == "v2.4.0":
        return {
            **published,
            "body": "## Release Decision\nGuide: https://my.feishu.cn/docx/FixtureDoc123\n\n### 升级决策\n验证完成。\n",
            "asset_names": [
                "DESKTOP-SHA256SUMS",
                "LoopX.app.tar.gz",
                "LoopX.app.tar.gz.sig",
                "LoopX.app.zip",
                "LoopX_2.4.0_aarch64.dmg",
                "LoopX_2.4.0_x64-setup.exe",
                "LoopX_2.4.0_x64_en-US.msi",
                "SHA256SUMS",
                "desktop-updater.json",
                "loopx-2.4.0-py3-none-any.whl",
                "loopx-2.4.0.tar.gz",
            ],
        }
    if tag == "desktop-stable":
        return {**published, "asset_names": ["desktop-updater.json"]}
    assert tag == "dsh-loopx-plugin-v0.1.1-beta.7"
    return {**published, "asset_names": ["dsh-loopx-plugin-0.1.1-beta.7.tgz"]}


@pytest.mark.parametrize(
    ("npm_status", "npm_payload", "expected_state", "expected_code", "expected_published"),
    [
        (
            200,
            {"dist-tags": {"latest": None}, "versions": {"0.1.1-beta.7": {"version": "0.1.1-beta.7"}}},
            "error",
            "release_readback_unavailable",
            False,
        ),
        (404, {}, "bootstrap_required", "npm_bootstrap_required", False),
        (
            200,
            {"dist-tags": {"latest": "0.0.0-stage"}, "versions": {"0.0.0-stage": {}}, "maintainers": []},
            "staging_scan_in_progress",
            "npm_staging_scan_in_progress",
            False,
        ),
        (
            200,
            {
                "dist-tags": {"latest": "0.1.1-beta.7"},
                "versions": {"0.1.1-beta.7": {"version": "0.1.1-beta.7"}},
                "maintainers": [{"name": "fixture-maintainer"}],
            },
            "published",
            None,
            True,
        ),
    ],
)
def test_fixture_online_classifies_npm_bootstrap_staging_and_published(
    published_repo: Path,
    npm_status: int,
    npm_payload: dict[str, Any],
    expected_state: str,
    expected_code: str | None,
    expected_published: bool,
) -> None:
    result = _read_publication(published_repo, npm_status, npm_payload)
    assert result["surfaces"]["dsh"]["online"]["npm"]["state"] == expected_state
    assert result["surfaces"]["dsh"]["published_ok"] is expected_published
    assert result["surfaces"]["desktop"]["online"]["updater_feed_version"] == "2.4.0"
    assert result["surfaces"]["notes"]["online"]["feishu_doc_verification"] == "requires_authenticated_lark_cli"
    assert result["published_complete"] is expected_published
    assert result["ok"] is expected_published
    codes = [item["code"] for item in result["remediations"]]
    if expected_code is None:
        assert codes == []
    else:
        assert expected_code in codes
        if expected_code == "npm_bootstrap_required":
            bootstrap_msg = next(
                item["action"] for item in result["remediations"] if item["code"] == "npm_bootstrap_required"
            )
            assert "Allow npm publish" in bootstrap_msg


def _read_publication(
    published_repo: Path, npm_status: int, npm_payload: dict[str, Any], changed_tag: str = "", **overrides: Any,
) -> dict[str, Any]:
    mod = runpy.run_path(str(SCRIPT_PATH))
    run_preflight = mod["run_preflight"]

    reads: list[str] = []

    def fake_gh_release(_gh_repo: str, tag: str) -> dict[str, Any]:
        reads.append(tag)
        info = _published_release(_gh_repo, tag)
        if tag == changed_tag:
            info.update(overrides)
        return info

    def fake_http(url: str) -> tuple[int | None, str, str | None]:
        if "pypi.org/pypi/loopx/json" in url:
            return 200, json.dumps({"releases": {"2.4.0": [{"filename": "loopx-2.4.0.tar.gz"}]}}), None
        if "desktop-updater.json" in url:
            return (
                200,
                json.dumps(
                    {
                        "version": "2.4.0",
                        "platforms": {"darwin-aarch64": {"signature": "fixture", "url": "https://example.com/LoopX.app.tar.gz"}},
                    }
                ),
                None,
            )
        if "registry.npmjs.org/dsh-loopx-plugin" in url:
            return npm_status, json.dumps(npm_payload), None
        if "awesome-dsh-plugin" in url:
            return 200, f"tarball: {DSH_TARBALL}\n", None
        return 404, "", "HTTP 404"

    result: dict[str, Any] = run_preflight(
        repo_root=published_repo,
        selected_surfaces=("core", "desktop", "dsh", "notes"),
        online=True,
        require_published=True,
        http_get=fake_http,
        gh_release=fake_gh_release,
    )
    assert sorted(reads) == ["desktop-stable", "dsh-loopx-plugin-v0.1.1-beta.7", "v2.4.0"]
    return result


@pytest.mark.parametrize(
    ("tag", "change", "blocked"),
    [
        ("v2.4.0", {"is_prerelease": True}, {"core", "desktop", "notes"}),
        ("v2.4.0", {"is_prerelease": None}, {"core", "desktop", "notes"}),
        ("v2.4.0", {"is_draft": True}, {"core", "desktop", "notes"}),
        ("desktop-stable", {"is_draft": True}, {"desktop"}),
        ("dsh-loopx-plugin-v0.1.1-beta.7", {"is_draft": True}, {"dsh"}),
        ("desktop-stable", {"is_draft": "false"}, {"desktop"}),
    ],
)
def test_publication_requires_the_right_release_state(
    published_repo: Path, tag: str, change: dict[str, Any], blocked: set[str],
) -> None:
    npm = {"dist-tags": {"latest": "0.1.1-beta.7"}, "versions": {"0.1.1-beta.7": {"version": "0.1.1-beta.7"}}}
    result = _read_publication(published_repo, 200, npm, tag, **change)
    assert result["ready_for_local_qualification"]
    assert result["ok"] is result["published_complete"] is False
    assert {name for name, row in result["surfaces"].items() if not row["published_ok"]} == blocked
    assert {item["surface"] for item in result["remediations"]} == blocked
    code = "github_release_state_mismatch" if any(value is True for value in change.values()) else "release_readback_unavailable"
    assert {item["code"] for item in result["remediations"]} == {code}


def test_release_readback_never_combines_two_partial_publications(published_repo: Path) -> None:
    run = runpy.run_path(str(SCRIPT_PATH))["run_preflight"]
    overrides: list[dict[str, Any]] = [{"body": ""}, {"asset_names": []}, {}]

    def changing_release(_repo: str, tag: str) -> dict[str, Any]:
        return {**_published_release(_repo, tag), **overrides.pop(0)}

    for core, guide in ((True, False), (False, True), (True, True)):
        result = run(
            repo_root=published_repo, selected_surfaces=("core", "notes"), online=True, require_published=True,
            gh_release=changing_release, http_get=lambda url: (200, '{"releases":{"2.4.0":[{"filename":"loopx-2.4.0.tar.gz"}]}}', None),
        )
        assert result["ok"] is (core and guide)
        assert result["surfaces"]["core"]["published_ok"] is core
        assert result["surfaces"]["notes"]["published_ok"] is guide


@pytest.mark.parametrize(
    ("github_unavailable", "status", "body"),
    [
        (True, None, ""),
        (False, None, ""),
        (False, 200, "[]"),
        (False, 200, '{"releases":["2.4.0"],"versions":[],"dist-tags":{}}'),
        (False, 200, "<html>Sign in</html>"),
    ],
)
def test_unverified_reads_do_not_recommend_republishing(
    published_repo: Path, github_unavailable: bool, status: int | None, body: str,
) -> None:
    run = runpy.run_path(str(SCRIPT_PATH))["run_preflight"]

    def release(repo: str, tag: str) -> dict[str, Any]:
        if github_unavailable:
            return {"available": True, "exists": False, "error": "timeout"}
        return _published_release(repo, tag)

    def http(url: str) -> tuple[int | None, str, str | None]:
        if status == 200 and url.endswith("desktop-updater.json"):
            return 200, "<html>Gateway</html>", None
        return status, body, "timeout" if status is None else None

    result = run(
        repo_root=published_repo, selected_surfaces=("core", "desktop", "dsh", "notes"),
        online=True, require_published=True, gh_release=release, http_get=http,
    )
    assert result["ok"] is result["published_complete"] is False
    assert result["ready_for_local_qualification"] is True
    failed = {"core", "desktop", "dsh"}
    if github_unavailable:
        failed.add("notes")
    assert {name for name, s in result["surfaces"].items() if not s["published_ok"]} == failed
    assert {r["surface"] for r in result["remediations"]} == failed
    assert {r["code"] for r in result["remediations"]} == {"release_readback_unavailable"}


def test_invalid_target_records_cannot_confirm_publication(published_repo: Path) -> None:
    run = runpy.run_path(str(SCRIPT_PATH))["run_preflight"]

    def http(url: str) -> tuple[int, str, None]:
        if "awesome-dsh-plugin" in url:
            return 200, f"tarball: {DSH_TARBALL}\ntarball : https://example.invalid/other.tgz\n", None
        return 200, json.dumps({
            "releases": {"2.4.0": None},
            "version": "2.4.0", "platforms": {"darwin-aarch64": False},
            "versions": {"0.1.1-beta.7": None}, "dist-tags": {"latest": "0.1.1-beta.7"},
        }), None

    result = run(
        repo_root=published_repo, selected_surfaces=("core", "desktop", "dsh", "notes"),
        online=True, require_published=True, gh_release=_published_release, http_get=http,
    )
    assert not result["published_complete"]
    assert sorted(r["surface"] for r in result["remediations"]) == ["core", "desktop", "dsh", "dsh"]
    assert {r["code"] for r in result["remediations"]} == {"release_readback_unavailable"}


def test_fixture_detects_bilingual_note_gap_updater_version_skew_and_keep_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = runpy.run_path(str(SCRIPT_PATH))
    run_preflight = mod["run_preflight"]
    build_parser = mod["build_parser"]
    repo = _create_fixture_repo(tmp_path)

    # 1. Missing bilingual Chinese heading emits explicit remediation
    note = repo / "docs" / "product" / "releases" / "v2.4.0.md"
    note.write_text("## Release Decision\nGuide: https://my.feishu.cn/docx/FixtureDoc123\n", encoding="utf-8")
    bilingual_gap = run_preflight(repo_root=repo, selected_surfaces=("notes",))
    assert bilingual_gap["surfaces"]["notes"]["local_ok"] is False
    assert any(r["code"] == "release_note_bilingual_sections_incomplete" for r in bilingual_gap["remediations"])

    # Restore valid local note, verify stale desktop-updater.json & release body without Feishu link fail online
    note.write_text(
        "## Release Decision\nGuide: https://my.feishu.cn/docx/FixtureDoc123\n\n### 升级决策\n通过。\n",
        encoding="utf-8",
    )

    def stale_gh(_gh_repo: str, tag: str) -> dict[str, Any]:
        release = _published_release(_gh_repo, tag)
        if tag == "v2.4.0":
            release["body"] = "## Release Decision\n\n### 升级决策\nMissing feishu link.\n"
        return release

    def stale_http(url: str) -> tuple[int | None, str, str | None]:
        if "desktop-updater.json" in url:
            return 200, json.dumps({"version": "2.3.0", "platforms": {"darwin-aarch64": {"signature": "fixture", "url": "https://example.com"}}}), None
        return 404, "", "HTTP 404"

    bad_online = run_preflight(
        repo_root=repo,
        selected_surfaces=("desktop", "notes"),
        online=True,
        require_published=True,
        http_get=stale_http,
        gh_release=stale_gh,
    )
    assert bad_online["ok"] is False
    assert bad_online["surfaces"]["desktop"]["published_ok"] is False
    assert bad_online["surfaces"]["notes"]["published_ok"] is False
    codes = {item["code"] for item in bad_online["remediations"]}
    assert "desktop_updater_feed_version_mismatch" in codes
    assert "github_release_notes_incomplete" in codes

    # 2. --keep-proxy preserves ambient proxy env while default strips it
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    assert build_parser().parse_args(["--keep-proxy"]).keep_proxy is True
    assert build_parser().parse_args([]).keep_proxy is False
    mod["main"](["--repo-root", str(repo), "--surface", "core", "--keep-proxy", "--format", "json"])
    import os

    assert os.environ.get("HTTPS_PROXY") == "http://127.0.0.1:7890"
    mod["main"](["--repo-root", str(repo), "--surface", "core", "--format", "json"])
    assert "HTTPS_PROXY" not in os.environ


def test_reviewed_body_binds_late_guide_to_exact_publication(tmp_path: Path) -> None:
    run = runpy.run_path(str(SCRIPT_PATH))["run_preflight"]
    repo = _create_fixture_repo(tmp_path)
    note = repo / "docs/product/releases/v2.4.0.md"
    guide = "https://my.feishu.cn/docx/FixtureDoc123"
    frozen = note.read_text().replace(guide, "")
    note.write_text(frozen)
    link = f"[Guide]({guide})"
    english = f"## Release Decision\n{link}\n"
    chinese = f"## 中文摘要\n### 升级决策\n{link}\n"
    final = english + chinese

    def check(remote: str, reviewed: bytes | None, **overrides: Any) -> bool:
        result = run(
            repo_root=repo, selected_surfaces=("notes",), online=True, require_published=True,
            reviewed_release_body=reviewed,
            gh_release=lambda *args: {**_published_release(*args), "body": remote, **overrides},
        )
        assert result["ok"] is result["published_complete"] is result["surfaces"]["notes"]["published_ok"]
        return result["ok"] is True

    assert not check(final, None)
    assert check(final, final.encode())
    crlf = final.replace("\n", "\r\n")
    assert check(crlf, crlf.encode())
    assert not check(final, crlf.encode())
    assert not check(final + "changed", final.encode())
    assert not check(final, final.encode(), is_draft=True)
    assert not check(final, final.encode(), is_prerelease=True)
    for invalid in (
        english + chinese.replace(link, ""),
        english + chinese.replace("Doc123", "Doc1234"),
        final.replace("my.feishu.cn", "notfeishu.cn"),
        final.replace("https://", "https://example.org/?target=https://"),
        final.replace("## 中文摘要", "## Other"),
        final + "raw_thread",
    ):
        assert not check(invalid, invalid.encode())
    assert note.read_text() == frozen
    note.write_text(frozen + "raw_thread")
    assert not check(final, final.encode())
    note.write_text(frozen + guide)
    other = final.replace("Doc123", "Doc1234")
    assert not check(other, other.encode())
    assert not check(other, None)


def test_reviewed_body_cannot_be_silently_ignored(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    main = runpy.run_path(str(SCRIPT_PATH))["main"]
    private = tmp_path / "unavailable-body.md"
    for args, message in (
        ([], "requires --require-published"),
        (["--require-published", "--surface", "core"], "notes surface"),
        (["--require-published"], "Cannot read"),
    ):
        with pytest.raises(SystemExit, match="2"):
            main([*args, "--reviewed-release-body", str(private)])
        error = capsys.readouterr().err
        assert message in error and str(private) not in error
