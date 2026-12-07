"""Convert a cold manager-context snapshot into a new, private sibling or destination.

All CLI, MCP and hosted writers must be stopped before taking the source
snapshot. This command never replaces a live runtime or changes the source.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import tempfile
from contextlib import ExitStack, nullcontext
from pathlib import Path

from loopx.control_plane.collaboration import peer_mailbox
from loopx.control_plane.collaboration.inbox import _hash, _project_peer_entry, _validate_receipt, _write_file
from loopx.control_plane.content_digest import BARE_SHA256_PATTERN
from loopx.control_plane.effect_runtime import effect_runtime_request_scope
from loopx.control_plane.runtime.document_io import fsync_state_directory
from loopx.control_plane.runtime.file_paths import windows_extended_path
from loopx.turn_identity import TURN_INSTANCE_ID_RE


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


def _validate_result_routes(db: sqlite3.Connection) -> None:
    # Return discovery uses these columns before it opens the request body.
    invalid = db.execute("""
        SELECT 1 FROM results AS result
        JOIN requests AS request USING (request_id)
        WHERE result.sender_scope IS NOT request.receiver_scope
           OR result.recipient_scope IS NOT request.sender_scope
           OR result.operation IS NOT request.operation
        LIMIT 1
    """).fetchone()
    if invalid is not None:
        raise ValueError("peer result routing index disagrees with its request")


def _validate_terminal_turn(consumed: dict, delivery: dict) -> None:
    # Some older snapshots have no bound Turn evidence. Compare the two
    # authorities only when the snapshot carries both sides of the replay.
    consumed_turn = consumed.get("turn_instance_id")
    if consumed_turn is None or "model_turn" not in delivery:
        return
    observed = delivery["model_turn"]
    if not isinstance(observed, dict) or observed.get("turn_instance_id") != consumed_turn:
        raise ValueError("peer delivery and consumption Turn mismatch")


def _effective_consumption(path: Path, stored: dict | None) -> dict | None:
    if not path.exists():
        return stored
    retained = _record(path)
    if stored is not None and stored != retained:
        raise ValueError("conflicting file in snapshot")
    return retained


@effect_runtime_request_scope()
def _validate_sqlite_results(owner: Path, db: sqlite3.Connection) -> None:
    delivery_column = "result.delivery" if db.execute("PRAGMA user_version").fetchone()[0] >= 3 else "NULL"
    for rid, key, result_body, consumed, delivery, request_body, receiver_override in db.execute(f"""
        SELECT result.request_id, result.result_key, result.body, result.consumed, {delivery_column},
               request.body, request.receiver_override
        FROM results AS result JOIN requests AS request USING (request_id)
    """):
        if not isinstance(rid, str) or not BARE_SHA256_PATTERN.fullmatch(rid):
            raise ValueError("invalid mailbox address")
        key = peer_mailbox._validated_result_key(key)
        replies = owner / "replies" / rid
        request = peer_mailbox._decode(request_body)
        if request.get("request_id") != rid:
            raise ValueError("peer request identity conflict")
        entry = request if receiver_override is None else peer_mailbox._decode(receiver_override)
        _require_entry_identity(entry, request)
        result = peer_mailbox._decode(result_body)
        _validate_peer_result(result, request, entry, replies / (key + ".json"))

        # Restoring an older database can leave the only terminal receipt in File.
        terminal = _effective_consumption(replies / (key + ".consumed.json"),
                                          peer_mailbox._decode(consumed) if consumed is not None else None)
        if terminal is not None:
            peer_mailbox.validate_consumption_identity(terminal, request, key)
        receipt = peer_mailbox._decode(delivery) if delivery is not None else None
        _verify_delivery(replies / (key + ".delivery.json"), receipt, request, key, terminal, result=result)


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


def _validated_sqlite_requests(owner: Path, db: sqlite3.Connection):
    decisions = "receiver_decision" if peer_mailbox._receiver_index_ready(db) else "NULL"
    for sender, operation, receiver, rid, body, override, delivered_at, archived in db.execute(f"""
        SELECT sender_scope, operation, receiver_scope, request_id, body, receiver_override, delivered_at, {decisions}
        FROM requests
    """):
        row = peer_mailbox._decode(body)
        if row.get("request_id") != rid:
            raise ValueError("peer request identity conflict")
        entry_path, operation_path = _addresses(owner, sender, operation, row)
        if entry_path.parent.name != receiver:
            raise ValueError("peer receiver scope disagrees with its request")
        entry = peer_mailbox._decode_receiver_row((override, None) if override is not None else (body, delivered_at))
        _require_entry_identity(entry, row)
        decision = peer_mailbox._decode(archived) if archived is not None else None
        if decision is not None:
            _validate_receipt(decision, "decisions", entry)
        yield row, entry, entry_path, operation_path, decision


def _require_entry_identity(entry: dict, request: dict) -> None:
    if any(entry.get(field) != request.get(field) for field in (
            "request_id", "source_id", "source_kind", "source_agent_id", "agent_id", "goal_id", "goal_ref"
    )):
        raise ValueError("peer receiver entry identity conflict")


def _validate_peer_result(value: dict, request: dict, entry: dict, path: Path) -> None:
    from loopx.control_plane.collaboration.inbox import result_identity_matches

    if (value.get("phase") != "conclusion" or value.get("result_key", "conclusion") != path.stem or any(
            value.get(field) != request.get(field)
            for field in ("request_id", "source_id", "agent_id", "goal_id", "goal_ref")
    )):
        raise ValueError("peer result identity conflict")
    if not result_identity_matches(value, entry, path):
        raise ValueError("unverified peer result in source snapshot")


def _import(owner: Path) -> tuple[int, int]:
    from loopx.control_plane.collaboration.inbox import result_paths

    peer_mailbox._database(owner)  # Reject an incomplete snapshot before importing File records.
    count = results = 0
    verified_routes: set[str] = set()
    original_recipients: dict[str, dict] = {}
    verified_entries: set[Path] = set()
    with ExitStack() as import_transaction:
        db: sqlite3.Connection | None = None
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
            _require_entry_identity(entry, row)
            replies = owner / "replies" / row["request_id"]
            publications = []
            for result_path in result_paths(replies, include_peer=False):
                if result_path.stem.startswith("decision"):
                    continue
                value = _record(result_path)
                _validate_peer_result(value, row, entry, result_path)
                publications.append((result_path, value))
            if db is None:
                database = peer_mailbox._database(owner, create=True)
                assert database is not None
                db = import_transaction.enter_context(peer_mailbox._connection(database, write=True))
                # The staged copy is private until all import checks pass.
                db.execute("BEGIN IMMEDIATE")
            peer_mailbox._insert_request(db, path, row, entry_path.parent.name, entry)
            for result_path, value in publications:
                consumed = result_path.with_name(result_path.stem + ".consumed.json")
                receipt = _record(consumed) if consumed.exists() else None
                if receipt is not None:
                    peer_mailbox.validate_consumption_identity(receipt, row, result_path.stem)
                    delivery = result_path.with_suffix(".delivery.json")
                    if delivery.exists():
                        _validate_terminal_turn(receipt, _record(delivery))
                if not peer_mailbox._insert_result(db, result_path, value, consumed=receipt):
                    raise ValueError("peer result import failed")
                stored = db.execute("SELECT body, consumed FROM results WHERE request_id=? AND result_key=?",
                                    (row["request_id"], result_path.stem)).fetchone()
                if stored is None or peer_mailbox._decode(stored[0]) != value:
                    raise ValueError("peer result import readback failed")
                terminal = peer_mailbox._decode(stored[1]) if stored[1] is not None else None
                if terminal != receipt:
                    raise ValueError("consumption receipt import readback failed")
                result_path.unlink()
            stored = db.execute(peer_mailbox._QUERIES["operation"], (path.parent.name, path.stem)).fetchone()
            if stored is None or peer_mailbox._decode(stored[0]) != row:
                raise ValueError("peer request import readback failed")
            receiver = db.execute(peer_mailbox._QUERIES["receiver"],
                                  (entry_path.parent.name, entry_path.stem)).fetchone()
            if receiver is None or peer_mailbox._decode_receiver_row(receiver) != entry:
                raise ValueError("peer receiver entry import readback failed")
            verified_routes.add(route_path.name)
            verified_entries.add(entry_path)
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
    database = peer_mailbox._database(owner)
    # Reuse one connection to verify projections on the isolated staging copy.
    connection = peer_mailbox._connection(database) if database is not None else nullcontext(None)
    with connection as db:
        for entry_path in (owner / "entries").glob("*/*.json"):
            if entry_path in verified_entries:
                continue
            entry = _record(entry_path)
            if entry.get("source_kind") != "peer" or "recipient" in entry:
                continue
            stored = db.execute(peer_mailbox._QUERIES["receiver"],
                                (entry_path.parent.name, entry_path.stem)).fetchone() if db is not None else None
            if stored is None:
                raise ValueError("peer receiver entry has no matching sender operation")
            peer_mailbox._decode_receiver_row(stored)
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


def _validate_delivery_turn_evidence(receipt: dict) -> None:
    if "model_turn" in receipt:
        turn = receipt["model_turn"]
        if (not isinstance(turn, dict) or not isinstance(turn.get("turn_instance_id"), str)
                or not TURN_INSTANCE_ID_RE.fullmatch(turn["turn_instance_id"])
                or "read_token" in turn and (not isinstance(turn["read_token"], str)
                or not BARE_SHA256_PATTERN.fullmatch(turn["read_token"]))):
            raise ValueError("peer delivery receipt has invalid Turn evidence")


def _validate_sqlite_delivery(receipt: dict, request: dict, key: str) -> None:
    identity = {"status": "delivered", "kind": "requester_cli_read", "goal_ref": request.get("goal_ref"),
                "request_id": request["request_id"], "result_key": key}
    if (not request.get("goal_ref") or any(receipt.get(field) != value for field, value in identity.items())):
        raise ValueError("peer delivery receipt identity conflict")
    _validate_delivery_turn_evidence(receipt)


def _validate_file_delivery(receipt: dict, request: dict, key: str, *, result: dict) -> None:
    # Mirror Inbox: request-bound receipts must identify the result. An
    # older unbound receipt may omit the key only for an unkeyed result.
    identity = {"status": "delivered", "goal_ref": request.get("goal_ref")}
    bound = "request_id" in receipt
    if bound:
        identity["request_id"] = request["request_id"]
    if bound or "result_key" in receipt or "result_key" in result:
        identity["result_key"] = key
    if any(receipt.get(field) != value for field, value in identity.items()):
        raise ValueError("peer delivery receipt identity conflict")
    _validate_delivery_turn_evidence(receipt)


def _verify_delivery(path: Path, stored: dict | None, request: dict, key: str, consumed: dict | None, *,
                     result: dict, project: bool = False) -> None:
    retained = _record(path) if path.exists() else None
    if retained is not None:
        _validate_file_delivery(retained, request, key, result=result)
    if stored is not None:
        _validate_sqlite_delivery(stored, request, key)
    # A valid File receipt can be older. Consumption refers to the effective receipt.
    effective = stored if stored is not None else retained
    if consumed is not None and effective is not None:
        _validate_terminal_turn(consumed, effective)
    if project and stored is not None and stored != retained:
        _write_file(path, stored)


@effect_runtime_request_scope()
def _export(owner: Path) -> tuple[int, int]:
    database = peer_mailbox._database(owner)
    if database is None:
        return 0, 0
    count = results = 0
    with peer_mailbox._connection(database) as db:
        _validate_database(db)
        _validate_result_routes(db)
        for row, entry, entry_path, path, decision in _validated_sqlite_requests(owner, db):
            rid = row["request_id"]
            _project_peer_entry(entry_path, entry)
            _store(path, row)
            _store(owner / "roundtrips" / (rid + ".json"), peer_mailbox.route_for_request(row))
            replies = owner / "replies" / rid
            for result_key in peer_mailbox.result_keys(replies):
                result_path = replies / (result_key + ".json")
                value = peer_mailbox.result(result_path)
                if value is None:
                    raise ValueError("SQLite peer result is unavailable")
                _validate_peer_result(value, row, entry, result_path)
                _store(result_path, value)
                consumed = result_path.with_name(result_key + ".consumed.json")
                receipt = _effective_consumption(consumed, peer_mailbox.consumption(consumed))
                if receipt is not None:
                    peer_mailbox.validate_consumption_identity(receipt, row, result_key)
                    if not consumed.exists():
                        _write_file(consumed, receipt)
                delivery_path = result_path.with_name(result_key + ".delivery.json")
                _verify_delivery(delivery_path, peer_mailbox.delivery_receipt(delivery_path), row, result_key, receipt,
                                 result=value, project=True)
                results += 1
            if decision is not None:
                _store(owner / "decisions" / (rid + ".json"), decision)
            count += 1
    database.unlink()
    database.parent.rmdir()  # Unexpected files block publication of the staging copy.
    (owner / peer_mailbox.PROVISIONED).unlink(missing_ok=True)
    return count, results


@effect_runtime_request_scope()
def _index_receiver_history(owner: Path, database: Path) -> None:
    from loopx.control_plane.collaboration.inbox import _pending_receipt_states, _receipt, result_paths

    runtime = owner.parents[1]
    after = ""
    while True:
        with peer_mailbox._connection(database) as db:
            rows = db.execute("""
                SELECT request_id, sender_scope, operation, receiver_scope,
                       COALESCE(receiver_override, body), receiver_decision FROM requests
                WHERE request_id>? AND EXISTS (SELECT 1 FROM results
                    WHERE results.request_id=requests.request_id AND result_key='conclusion')
                ORDER BY request_id LIMIT 128
            """, (after,)).fetchall()
        if not rows:
            return
        after = rows[-1][0]
        candidates = []
        for rid, sender, operation, receiver, body, archived_decision in rows:
            row = json.loads(body)
            if row.get("request_id") != rid or "request_control" in row:
                continue
            try:
                entry, _ = _addresses(owner, sender, operation, row)
            except (FileNotFoundError, ValueError):
                # The exact legacy evidence remains visible for manual recovery.
                continue
            if entry.parent.name != receiver or result_paths(owner / "replies" / rid, include_peer=False):
                continue
            if archived_decision is None:
                decision, error = _receipt(runtime, "decisions", row, include_peer=False)
                if not decision or error:
                    continue
            else:
                try:
                    decision = peer_mailbox._decode(archived_decision)
                    _validate_receipt(decision, "decisions", row)
                except (TypeError, ValueError):
                    continue
            candidates.append((row, decision))
        if candidates:
            states = _pending_receipt_states(runtime, [row for row, _ in candidates])
            peer_mailbox.index_verified_receiver_history(owner, [
                (row["request_id"], decision)
                for (row, decision), state in zip(candidates, states, strict=True) if state["kind"] == "settled"
            ])


def convert(source: Path, output: Path, backend: str) -> tuple[int, int]:
    if backend not in {"sqlite", "file"}:
        raise ValueError("unknown mailbox backend")
    source = windows_extended_path(source).resolve(strict=True)
    output = windows_extended_path(output.absolute())
    if not source.is_dir() or output.exists() or output.is_symlink() or output.resolve().is_relative_to(source):
        raise ValueError("select a cold source directory and an unused destination outside it")
    source = windows_extended_path(source)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / ".local" / "manager-context"
        shutil.copytree(source, stage, symlinks=True)
        if any(path.is_symlink() for path in stage.rglob("*")):
            raise ValueError("snapshot contains a symlink")
        stage.chmod(0o700)
        if backend == "sqlite":
            counts = _import(stage)
            database = peer_mailbox._database(stage)
            if database is not None:
                with peer_mailbox._connection(database) as db:
                    _validate_result_routes(db)
                    for _ in _validated_sqlite_requests(stage, db):
                        pass
                    _validate_sqlite_results(stage, db)
                peer_mailbox.prepare_agenda_history(stage)
                _index_receiver_history(stage, database)
                with peer_mailbox._connection(database) as db:
                    _validate_database(db)
        else:
            counts = _export(stage)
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
