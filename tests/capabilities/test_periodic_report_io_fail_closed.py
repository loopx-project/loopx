"""Adversarial fail-closed I/O tests for loopx.capabilities.periodic_report."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import stat

import pytest

from loopx.capabilities.periodic_report import (
    cadence_journal,
    cli as periodic_cli,
    incremental,
    pending_intent,
    periodic_report_regular_file_io as io_helper,
    private_generation,
    request_action,
    todo_source,
)

_IS_POSIX = os.name == "posix"


def _make_fifo(path: Path) -> Path:
    os.mkfifo(path)
    return path


def test_periodic_report_regular_file_io_primitives_fail_closed(tmp_path: Path) -> None:
    target = tmp_path / "state.json"
    io_helper.atomic_write_regular_bytes(target, b'{"ok":true}\n', mode=0o600)
    assert io_helper.read_regular_json(target) == {"ok": True}
    if _IS_POSIX:
        assert stat.S_IMODE(os.lstat(target).st_mode) == 0o600

    with pytest.raises(OSError) as oversize:
        io_helper.read_regular_bytes(target, max_bytes=4)
    assert oversize.value.errno == errno.EFBIG

    if _IS_POSIX:
        sym = tmp_path / "sym.json"
        sym.symlink_to(target)
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(sym)
        assert exc.value.errno == errno.ELOOP
        with pytest.raises(OSError) as exc:
            io_helper.atomic_write_regular_bytes(sym, b"overwrite")
        assert exc.value.errno == errno.ELOOP
        assert target.read_bytes() == b'{"ok":true}\n'

        dangling = tmp_path / "dangling.json"
        dangling.symlink_to(tmp_path / "missing.json")
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(dangling)
        assert exc.value.errno == errno.ELOOP

        hard = tmp_path / "hard.json"
        os.link(target, hard)
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(hard)
        assert exc.value.errno == errno.EMLINK
        assert io_helper.read_regular_bytes(hard, reject_hardlinks=False) == b'{"ok":true}\n'

        fifo = _make_fifo(tmp_path / "pipe.json")
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(fifo)
        assert exc.value.errno == errno.EINVAL

        subdir = tmp_path / "dir.json"
        subdir.mkdir()
        with pytest.raises(OSError) as exc:
            io_helper.read_regular_bytes(subdir)
        assert exc.value.errno == errno.EINVAL


def test_cadence_journal_and_incremental_cursor_fail_closed(tmp_path: Path) -> None:
    goal_id = "goal-periodic-sec"
    assert cadence_journal.read_cadence_journal(runtime_root=tmp_path, goal_id=goal_id) is None
    assert (
        incremental._read_periodic_report_publication_cursor_path(
            path=tmp_path / "absent.json", goal_id=goal_id, agent_id="agent-1"
        )
        is None
    )

    if _IS_POSIX:
        # Dangling symlink at cadence.json must fail closed (never appear empty)
        journal_path = cadence_journal.cadence_journal_path(tmp_path, goal_id)
        journal_path.parent.mkdir(parents=True, exist_ok=True)
        journal_path.symlink_to(tmp_path / "missing_cadence.json")
        with pytest.raises(OSError) as exc:
            cadence_journal.read_cadence_journal(runtime_root=tmp_path, goal_id=goal_id)
        assert exc.value.errno == errno.ELOOP

        # FIFO at cadence.json fails non-blockingly
        journal_path.unlink()
        _make_fifo(journal_path)
        with pytest.raises(OSError) as exc:
            cadence_journal.read_cadence_journal(runtime_root=tmp_path, goal_id=goal_id)
        assert exc.value.errno == errno.EINVAL

        # Dangling symlink and FIFO at publication cursor fail closed (never reset cursor)
        dangling_cursor = tmp_path / "dangling_cursor.json"
        dangling_cursor.symlink_to(tmp_path / "missing_cursor.json")
        with pytest.raises(OSError) as exc:
            incremental._read_periodic_report_publication_cursor_path(
                path=dangling_cursor, goal_id=goal_id, agent_id="agent-1"
            )
        assert exc.value.errno == errno.ELOOP

        fifo_cursor = _make_fifo(tmp_path / "fifo_cursor.json")
        with pytest.raises(OSError) as exc:
            incremental._read_periodic_report_publication_cursor_path(
                path=fifo_cursor, goal_id=goal_id, agent_id="agent-1"
            )
        assert exc.value.errno == errno.EINVAL


def test_pending_intent_private_generation_and_request_action_fail_closed(
    tmp_path: Path,
) -> None:
    # _atomic_write_text creates 0o600 file and rejects symlink target
    out = tmp_path / "draft.md"
    pending_intent._atomic_write_text(out, "hello\n")
    assert out.read_text(encoding="utf-8") == "hello\n"
    if _IS_POSIX:
        assert stat.S_IMODE(os.lstat(out).st_mode) == 0o600

        sym = tmp_path / "sym_draft.md"
        sym.symlink_to(out)
        with pytest.raises(OSError):
            pending_intent._atomic_write_text(sym, "overwrite\n")
        assert out.read_text(encoding="utf-8") == "hello\n"

        # _load_frozen_editorial_request fails closed on symlink / dangling symlink / FIFO
        dangling_req = tmp_path / "dangling_req.json"
        dangling_req.symlink_to(tmp_path / "missing_req.json")
        with pytest.raises(ValueError, match="unreadable"):
            pending_intent._load_frozen_editorial_request(
                request_path=dangling_req,
                intent_digest="sha256:" + "0" * 64,
                goal_id="goal-1",
                agent_id="agent-1",
            )
        fifo_req = _make_fifo(tmp_path / "fifo_req.json")
        with pytest.raises(ValueError, match="unreadable"):
            pending_intent._load_frozen_editorial_request(
                request_path=fifo_req,
                intent_digest="sha256:" + "0" * 64,
                goal_id="goal-1",
                agent_id="agent-1",
            )

        # _load_editorial_response fails closed on symlink / FIFO
        with pytest.raises(ValueError, match="unreadable"):
            pending_intent._load_editorial_response(
                request={"request_digest": "x"}, response_path=dangling_req
            )
        with pytest.raises(ValueError, match="unreadable"):
            pending_intent._load_editorial_response(
                request={"request_digest": "x"}, response_path=fifo_req
            )

        # private_generation._read fails closed on symlink / FIFO
        real_json = tmp_path / "real.json"
        real_json.write_text(json.dumps({"ok": True}), encoding="utf-8")
        sym_json = tmp_path / "sym.json"
        sym_json.symlink_to(real_json)
        with pytest.raises(OSError):
            private_generation._read(sym_json)
        with pytest.raises(OSError):
            private_generation._read(fifo_req)

        # request_action._load_request_entry returns None without following symlink or blocking on FIFO
        assert request_action._load_request_entry(sym_json) is None
        assert request_action._load_request_entry(fifo_req) is None


def test_cli_and_todo_source_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = tmp_path / "input.json"
    good.write_text(json.dumps({"hello": "world"}), encoding="utf-8")
    assert periodic_cli._load_json_object(str(good), 1024) == {"hello": "world"}
    with pytest.raises(ValueError, match="exceeds the 4-byte limit"):
        periodic_cli._load_json_object(str(good), 4)

    if _IS_POSIX:
        sym = tmp_path / "sym_input.json"
        sym.symlink_to(good)
        with pytest.raises(OSError) as exc:
            periodic_cli._load_json_object(str(sym), 1024)
        assert exc.value.errno == errno.ELOOP

        fifo = _make_fifo(tmp_path / "fifo_input.json")
        with pytest.raises(OSError) as exc:
            periodic_cli._load_json_object(str(fifo), 1024)
        assert exc.value.errno == errno.EINVAL

        # todo_source file fallback rejects symlinked ACTIVE_GOAL_STATE.md
        registry_path = tmp_path / "registry.json"
        real_state = tmp_path / "ACTIVE_GOAL_STATE.md"
        real_state.write_text("# Active Goal State\n", encoding="utf-8")
        sym_state = tmp_path / "sym_state.md"
        sym_state.symlink_to(real_state)
        registry_path.write_text(
            json.dumps(
                {
                    "goals": [
                        {
                            "id": "goal-ts",
                            "repo": str(tmp_path),
                            "state_file": str(sym_state),
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            todo_source,
            "read_canonical_todos_if_promoted",
            lambda **_kwargs: None,
        )
        with pytest.raises(OSError) as exc:
            todo_source.read_report_todo_source(
                registry_path=registry_path,
                goal_id="goal-ts",
                runtime_root=tmp_path / "runtime",
            )
        assert exc.value.errno == errno.ELOOP
