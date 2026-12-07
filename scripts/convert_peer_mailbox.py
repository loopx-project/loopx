"""Convert a cold manager-context snapshot into a new, private sibling or destination.

All CLI, MCP and hosted writers must be stopped before taking the source
snapshot. This command never replaces a live runtime or changes the source.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path

from loopx.control_plane.collaboration import peer_mailbox
from loopx.control_plane.collaboration.inbox import _hash, _project_peer_entry, _write_file
from loopx.control_plane.content_digest import BARE_SHA256_PATTERN
from loopx.control_plane.runtime.document_io import fsync_state_directory
from loopx.control_plane.runtime.file_paths import windows_extended_path


def _validate_database(db: sqlite3.Connection) -> None:
    tables = db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('requests', 'results')"
    ).fetchall()
    if len(tables) != 2:
        raise ValueError("SQLite snapshot is missing the peer mailbox tables")
    if (
        db.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",)
        or db.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise ValueError("SQLite mailbox integrity check failed")


def _record(path: Path) -> dict:
    if path.stat().st_size > 128000:
        raise ValueError("oversized mailbox record")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("invalid mailbox record")
    return value


def _store(path: Path, value: dict) -> None:
    if path.exists():
        if _record(path) != value:
            raise ValueError("conflicting file in snapshot")
    else:
        _write_file(path, value)


def _addresses(owner: Path, sender: str, operation: str, row: dict):
    rid = row["request_id"]
    if not all(isinstance(key, str) and BARE_SHA256_PATTERN.fullmatch(key) for key in (sender, operation, rid)):
        raise ValueError("invalid mailbox address")
    scope = {"goal_ref": row["goal_ref"]} if "goal_ref" in row else {"goal_id": row["goal_id"]}
    target = {**scope, "agent_id": row["agent_id"]}
    if (row.get("source_kind") != "peer" or row["source_id"] != "peer:" + operation
            or _hash({**scope, "agent_id": row["source_agent_id"]}) != sender
            or _hash([row["source_id"], target]) != rid):
        raise ValueError("peer operation does not match its source and recipient")
    return owner / "entries" / _hash(target) / (rid + ".json"), owner / "peer-operations" / sender / (operation + ".json")


def _import(owner: Path) -> tuple[int, int]:
    from loopx.control_plane.collaboration.inbox import result_identity_matches, result_paths

    peer_mailbox._database(owner)  # Reject an incomplete snapshot before importing File records.
    count = results = 0
    verified_routes: set[str] = set()
    original_recipients: dict[str, dict] = {}
    for path in sorted((owner / "peer-operations").glob("*/*.json")):
        if not BARE_SHA256_PATTERN.fullmatch(path.stem):
            raise ValueError("invalid peer operation filename")
        row = _record(path)
        if "recipient" in row:  # Original conversation transport stays with its existing owner.
            request_id, recipient = row.get("request_id"), row["recipient"]
            if isinstance(request_id, str) and isinstance(recipient, dict):
                original_recipients[request_id] = recipient
            continue
        entry_path, _ = _addresses(owner, path.parent.name, path.stem, row)
        route_path = owner / "roundtrips" / (row["request_id"] + ".json")
        if _record(route_path) != peer_mailbox.route_for_request(row):
            raise ValueError("original peer return route is unavailable")
        entry = _record(entry_path)
        if any(entry.get(k) != row.get(k) for k in ("request_id", "source_id", "source_kind", "source_agent_id", "agent_id", "goal_id", "goal_ref")):
            raise ValueError("receiver entry identity conflict")
        replies = owner / "replies" / row["request_id"]
        publications = []
        for result_path in result_paths(replies, include_peer=False):
            if result_path.stem.startswith("decision"):
                continue
            value = _record(result_path)
            if (value.get("phase") != "conclusion" or any(
                    value.get(k) != entry.get(k) for k in ("request_id", "source_id", "agent_id", "goal_id", "goal_ref")
            ) or not result_identity_matches(value, entry, result_path)):
                raise ValueError("unverified peer result in source snapshot")
            publications.append((result_path, value))
        peer_mailbox.publish(path, row, entry_path.parent.name, entry)
        for result_path, value in publications:
            if not peer_mailbox.publish_result(result_path, value):
                raise ValueError("peer result import failed")
            consumed = result_path.with_name(result_path.stem + ".consumed.json")
            if consumed.exists():
                receipt = _record(consumed)
                if (receipt.get("request_id") != row["request_id"] or receipt.get("agent_id") != row["source_agent_id"]
                        or receipt.get("goal_id") != row["goal_id"] or receipt.get("goal_ref") != row.get("goal_ref")
                        or receipt.get("result_key", "conclusion") != result_path.stem):
                    raise ValueError("peer consumption identity conflict")
                if "turn_instance_id" in receipt or "disposition" in receipt:
                    turn = receipt.get("turn_instance_id")
                    if (not isinstance(turn, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", turn)
                            or receipt.get("disposition") not in {"accepted", "rejected"}):
                        raise ValueError("invalid terminal consumption receipt")
                peer_mailbox.consume(consumed, receipt)
                if peer_mailbox.consumption(consumed) != receipt:
                    raise ValueError("consumption receipt import readback failed")
            if peer_mailbox.result(result_path) != value:
                raise ValueError("peer result import readback failed")
            result_path.unlink()
        if peer_mailbox.operation(path) != row or peer_mailbox.receiver_entry(entry_path) != entry:
            raise ValueError("peer request import readback failed")
        verified_routes.add(route_path.name)
        path.unlink()
        count += 1
        results += len(publications)
    for route_path in (owner / "roundtrips").glob("*.json"):
        if route_path.name in verified_routes:
            continue
        try:
            route = _record(route_path)
        except ValueError:
            # Records with no identifiable local peer kind stay with their existing owners.
            continue
        if route.get("kind") != "peer":
            continue
        original_recipient = original_recipients.get(route_path.stem)
        if original_recipient is not None and route.get("recipient") == original_recipient:
            continue
        if peer_mailbox.return_route(route_path) != route:
            raise ValueError("peer return route has no matching sender operation")
    for entry_path in (owner / "entries").glob("*/*.json"):
        entry = _record(entry_path)
        if entry.get("source_kind") == "peer" and "recipient" not in entry and peer_mailbox.receiver_entry(entry_path) is None:
            raise ValueError("peer receiver entry has no matching sender operation")
    # The staging copy has no live file descriptors. The upgraded writer acquires
    # fresh kernel locks outside the mixed-format message index.
    for old_lock in (owner / "peer-operations").glob("*/*.lock.lock"):
        operation = old_lock.name.removesuffix(".lock.lock")
        if old_lock.is_file() and all(BARE_SHA256_PATTERN.fullmatch(k) for k in (old_lock.parent.name, operation)):
            old_lock.unlink()
    database = peer_mailbox._database(owner)
    if database is not None:
        with peer_mailbox._connection(database) as db:
            _validate_database(db)
    return count, results


def _export(owner: Path) -> tuple[int, int]:
    database = peer_mailbox._database(owner)
    if database is None:
        return 0, 0
    count = results = 0
    with peer_mailbox._connection(database) as db:
        _validate_database(db)
        for sender, key, rid, body in db.execute("SELECT sender_scope, operation, request_id, body FROM requests"):
            row = json.loads(body)
            if row.get("request_id") != rid:
                raise ValueError("peer request identity conflict")
            entry_path, path = _addresses(owner, sender, key, row)
            entry = peer_mailbox.receiver_entry(entry_path)
            if entry is None:
                raise ValueError("SQLite receiver entry is unavailable")
            _project_peer_entry(entry_path, entry)
            _store(path, row)
            _store(owner / "roundtrips" / (rid + ".json"), peer_mailbox.route_for_request(row))
            replies = owner / "replies" / rid
            for result_key in peer_mailbox.result_keys(replies):
                result_path = replies / (result_key + ".json")
                value = peer_mailbox.result(result_path)
                if value is None or value.get("request_id") != rid or value.get("source_id") != row["source_id"]:
                    raise ValueError("SQLite result identity conflict")
                _store(result_path, value)
                consumed = result_path.with_name(result_key + ".consumed.json")
                receipt = peer_mailbox.consumption(consumed)
                if receipt is not None:
                    _store(consumed, receipt)
                results += 1
            count += 1
    database.unlink()
    database.parent.rmdir()  # Unexpected files block publication of the staging copy.
    (owner / peer_mailbox.PROVISIONED).unlink(missing_ok=True)
    return count, results


def convert(source: Path, output: Path, backend: str) -> tuple[int, int]:
    if backend not in {"sqlite", "file"}:
        raise ValueError("unknown mailbox backend")
    source = windows_extended_path(source).resolve(strict=True)
    output = windows_extended_path(output.absolute())
    if not source.is_dir() or output.exists() or output.is_symlink() or output.resolve().is_relative_to(source):
        raise ValueError("select a cold source directory and an unused destination outside it")
    source = windows_extended_path(source)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / "manager-context"
        shutil.copytree(source, stage, symlinks=True)
        if any(path.is_symlink() for path in stage.rglob("*")):
            raise ValueError("snapshot contains a symlink")
        stage.chmod(0o700)
        counts = _import(stage) if backend == "sqlite" else _export(stage)
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
        stage.rename(output)
        fsync_state_directory(output)
        return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-snapshot", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--to", choices=("sqlite", "file"), required=True)
    args = parser.parse_args()
    requests, results = convert(args.source_snapshot, args.output, args.to)
    print(json.dumps({"converted_requests": requests, "converted_results": results}))
