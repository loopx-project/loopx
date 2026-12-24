from __future__ import annotations

from pathlib import Path

import pytest

from loopx.cli_commands import context_delivery_continuity_refs as refs_mod
from loopx.cli_commands.context_delivery_session_retention import _extract_continuity_cross_refs


def test_extract_continuity_cross_refs_skips_prose_resolve_and_preserves_paths_and_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "context-delivery"
    own_sess_name = "a" * 64
    other_sess_name = "b" * 64
    own_sess = root / own_sess_name
    (own_sess / "context-own1").mkdir(parents=True)
    (root / other_sess_name / "prepared-peer2").mkdir(parents=True)
    (root / "decision-top1").mkdir(parents=True)
    (root / "manager-context-mgr1").mkdir(parents=True)

    work_cwd = tmp_path / "work"
    work_cwd.mkdir()
    symlink_in_cwd = work_cwd / "link_to_top"
    symlink_in_cwd.symlink_to(root / "decision-top1")
    monkeypatch.chdir(work_cwd)

    # Ensure plain prose words never invoke _expand_user_safe / Path.resolve.
    expand_calls: list[str] = []
    orig_expand = refs_mod._expand_user_safe

    def _spy_expand(raw_or_path: str | Path) -> Path | None:
        expand_calls.append(str(raw_or_path))
        return orig_expand(raw_or_path)

    monkeypatch.setattr(refs_mod, "_expand_user_safe", _spy_expand)

    doc = {
        "summary": "Ordinary prose words with no paths repeated " + ("word " * 100),
        "digest_ref": "sha256:" + ("c" * 64),
        "top_abs": str(root / "decision-top1" / "payload.json"),
        "aux_abs": str(root / "manager-context-mgr1" / "note.json"),
        "own_abs": str(own_sess / "context-own1" / "ctx.json"),
        "peer_abs": str(root / other_sess_name / "prepared-peer2" / "p.json"),
        "cwd_symlink_token": "read link_to_top right now",
        "relative_dotdot": f"../context-delivery/{other_sess_name}/prepared-peer2/p.json",
    }
    top_names, digests, by_session = _extract_continuity_cross_refs(
        doc,
        abs_root=root,
        resolved_root=root.resolve(),
        own_session=own_sess,
    )
    assert top_names == {"decision-top1", "manager-context-mgr1"}
    assert digests == {"c" * 64}
    assert by_session == {
        own_sess_name: {"context-own1"},
        other_sess_name: {"prepared-peer2"},
    }
    # Only the relative `../` token should have fallen back to _expand_user_safe.
    assert expand_calls == [f"../context-delivery/{other_sess_name}/prepared-peer2/p.json"]


def test_extract_continuity_cross_refs_matches_plain_child_when_cwd_inside_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "context-delivery"
    own_sess_name = "d" * 64
    own_sess = root / own_sess_name
    (own_sess / "readiness-local1").mkdir(parents=True)
    monkeypatch.chdir(own_sess)

    top_names, digests, by_session = _extract_continuity_cross_refs(
        {"cmd": "inspect readiness-local1 now"},
        abs_root=root,
        resolved_root=root.resolve(),
        own_session=own_sess,
    )
    assert top_names == set()
    assert digests == set()
    assert by_session == {own_sess_name: {"readiness-local1"}}


def test_extract_continuity_cross_refs_preserves_multiword_digests_with_plain_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "context-delivery"
    root.mkdir(parents=True)
    plain_cwd = tmp_path / "plain-cwd"
    plain_cwd.mkdir()
    monkeypatch.chdir(plain_cwd)

    digest_a = "a" * 64
    digest_b = "b" * 64
    digest_c = "e" * 64
    doc = {
        "note": f"referenced capture sha256:{digest_a} and digest={digest_b} then {digest_c} end",
    }
    top_names, digests, by_session = _extract_continuity_cross_refs(
        doc,
        abs_root=root,
        resolved_root=root.resolve(),
        own_session=None,
    )
    assert top_names == set()
    assert by_session == {}
    assert digests == {digest_a, digest_b, digest_c}
