"""File-content I/O is separate from measurement and execution declarations."""
import hashlib
import json

import pytest

from loopx.capabilities.explore.candidate_content import candidate_snapshot, candidate_manifest_sha256


def test_content_manifest_keeps_existing_encoding_and_selected_file_scope(tmp_path):
    solver = tmp_path / "solver.py"
    output = tmp_path / "output.json"
    solver.write_bytes(b"print(7)\n")
    output.write_bytes(b"7")
    expected = [{"path": "output.json", "sha256": hashlib.sha256(b"7").hexdigest()},
                {"path": "solver.py", "sha256": hashlib.sha256(b"print(7)\n").hexdigest()}]
    digest, rows = candidate_snapshot([solver, output], tmp_path)
    assert rows == expected
    assert digest == hashlib.sha256(json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert candidate_snapshot([output, solver], tmp_path) == (digest, rows)
    solver.chmod(0o755)
    assert candidate_snapshot([solver, output], tmp_path)[0] == digest
    subset = candidate_snapshot([solver], tmp_path)[0]
    output.write_bytes(b"8")
    assert candidate_snapshot([solver, output], tmp_path)[0] != digest
    assert candidate_snapshot([solver], tmp_path)[0] == subset
    assert candidate_manifest_sha256(rows) == digest


def test_capture_rejects_ambiguous_or_unbounded_file_selections(tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"x")
    for paths in ([], [path, path], [tmp_path]):
        with pytest.raises(ValueError):
            candidate_snapshot(paths, tmp_path)


def test_archive_completed_todo_lines_pins_request_runtime_revision(monkeypatch) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.todos import completed_archive

    revisions: list[object] = []

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {
            "schema_version": "loopx_coordination_todo_archive_selection_v0",
            "moved_todo_ids": [],
            "active_done_before": 0,
            "active_done_after": 0,
            "moved_count": 0,
            "retained_standing_decision_count": 0,
        }

    monkeypatch.setattr(completed_archive, "effect_runtime_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    result = completed_archive.archive_completed_todo_lines(
        [f"## {completed_archive.TODO_SECTION_HEADINGS['agent']}", "- [x] Ship fix"]
    )
    assert result["moved_count"] == 0
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
