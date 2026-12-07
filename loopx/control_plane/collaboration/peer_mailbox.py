"""SQLite storage for immutable messages exchanged by registered peers.

A request addresses the receiving agent and each result addresses its requester.
Scope checks and turn-bound read authorization remain with collaboration.
"""
from __future__ import annotations

import json
import re
import sqlite3
import tempfile
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from os import fsencode
from pathlib import Path
from urllib.parse import quote_from_bytes
from random import uniform
from time import sleep
from typing import TypeVar

from ..content_digest import BARE_SHA256_PATTERN
from ..runtime.document_io import atomic_write_state_text, fsync_state_directory

DATABASE = Path("peer-mailbox-v1/messages.sqlite3")
PROVISIONED = DATABASE.parent.with_suffix(".initialized")
# Callers may hold a Goal or request fence. Leave time for those other callers
# when a different Goal owns the single SQLite writer.
_LOCK_WAIT_SECONDS = 0.25
_QUERIES = json.loads(Path(__file__).with_name("peer_message_queries.json").read_text(encoding="utf-8"))
_SCHEMA = """
CREATE TABLE requests (
    request_id TEXT PRIMARY KEY,
    sender_scope TEXT NOT NULL,
    operation TEXT NOT NULL,
    receiver_scope TEXT NOT NULL,
    delivered_at TEXT NOT NULL,
    receiver_override TEXT CHECK (receiver_override IS NULL OR length(CAST(receiver_override AS BLOB)) <= 128000),
    body TEXT NOT NULL CHECK (length(CAST(body AS BLOB)) <= 128000),
    UNIQUE(sender_scope, operation)
);
CREATE INDEX inbox ON requests(receiver_scope, request_id);
CREATE TABLE results (
    request_id TEXT NOT NULL REFERENCES requests(request_id),
    result_key TEXT NOT NULL,
    sender_scope TEXT NOT NULL,
    recipient_scope TEXT NOT NULL,
    operation TEXT NOT NULL,
    body TEXT NOT NULL CHECK (length(CAST(body AS BLOB)) <= 128000),
    consumed TEXT,
    PRIMARY KEY(request_id, result_key)
);
CREATE INDEX result_inbox ON results(recipient_scope, operation, result_key) WHERE consumed IS NULL;
"""


class PeerMailboxBusyError(OSError):
    """The local SQLite mailbox could not acquire a database lock."""


_Result = TypeVar("_Result")


def retry_busy(attempt: Callable[[], _Result]) -> _Result:
    """Retry a complete attempt after its caller has released all fences."""
    for delay in (0.02, 0.06, 0.12, 0.20):
        try:
            return attempt()
        except PeerMailboxBusyError:
            sleep(uniform(delay / 2, delay))
    return attempt()


_RECEIVER_INDEX_SCHEMA = (
    "ALTER TABLE requests ADD COLUMN receiver_decision TEXT",
    "ALTER TABLE requests ADD COLUMN receiver_settled INTEGER NOT NULL DEFAULT 0 CHECK (receiver_settled IN (0, 1))",
    "CREATE INDEX receiver_pending ON requests(receiver_scope, request_id) WHERE receiver_settled=0",
    """CREATE TRIGGER peer_result_reopens_inbox AFTER INSERT ON results
       BEGIN UPDATE requests SET receiver_settled=0 WHERE request_id=NEW.request_id; END""",
    """CREATE TRIGGER peer_changed_result_reopens_inbox AFTER UPDATE OF body ON results
       BEGIN UPDATE requests SET receiver_settled=0 WHERE request_id=NEW.request_id; END""",
    """CREATE TRIGGER peer_deleted_result_reopens_inbox AFTER DELETE ON results
       BEGIN UPDATE requests SET receiver_settled=0 WHERE request_id=OLD.request_id; END""",
    """CREATE TRIGGER peer_revision_reopens_inbox AFTER UPDATE OF body, receiver_override ON requests
       WHEN NEW.body IS NOT OLD.body OR NEW.receiver_override IS NOT OLD.receiver_override
       BEGIN UPDATE requests SET receiver_settled=0 WHERE request_id=NEW.request_id; END""",
    """CREATE TRIGGER peer_changed_decision_reopens_inbox AFTER UPDATE OF receiver_decision ON requests
       WHEN OLD.receiver_decision IS NOT NULL AND NEW.receiver_decision IS NOT OLD.receiver_decision
       BEGIN UPDATE requests SET receiver_settled=0 WHERE request_id=NEW.request_id; END""",
    "PRAGMA user_version=1",
)


_AGENDA_INDEX_SCHEMA = (
    "ALTER TABLE requests ADD COLUMN agenda_settled INTEGER NOT NULL DEFAULT 0 CHECK (agenda_settled IN (0, 1))",
    "CREATE INDEX receiver_agenda ON requests(receiver_scope, request_id) WHERE agenda_settled=0",
    "CREATE INDEX sender_agenda ON requests(sender_scope, operation) WHERE agenda_settled=0",
    """CREATE TRIGGER peer_request_reopens_agenda
       AFTER UPDATE OF request_id, body, receiver_override, receiver_decision, receiver_settled,
           sender_scope, receiver_scope, operation ON requests
       WHEN OLD.agenda_settled=1 AND NEW.agenda_settled=1 AND (
           OLD.request_id IS NOT NEW.request_id OR OLD.body IS NOT NEW.body
           OR OLD.receiver_override IS NOT NEW.receiver_override OR OLD.receiver_decision IS NOT NEW.receiver_decision
           OR OLD.sender_scope IS NOT NEW.sender_scope OR OLD.receiver_scope IS NOT NEW.receiver_scope
           OR OLD.operation IS NOT NEW.operation OR NEW.receiver_settled=0)
       BEGIN UPDATE requests SET agenda_settled=0 WHERE request_id=NEW.request_id; END""",
    """CREATE TRIGGER peer_result_reopens_agenda AFTER UPDATE ON results
       BEGIN UPDATE requests SET agenda_settled=0
           WHERE agenda_settled=1 AND request_id IN (OLD.request_id, NEW.request_id); END""",
    "PRAGMA user_version=2",
)


def _receiver_index_ready(db: sqlite3.Connection) -> bool:
    return db.execute("PRAGMA user_version").fetchone()[0] >= 1


def _ensure_receiver_index(db: sqlite3.Connection) -> None:
    if not _receiver_index_ready(db):
        for statement in _RECEIVER_INDEX_SCHEMA:
            db.execute(statement)


def _agenda_index_ready(db: sqlite3.Connection) -> bool:
    return db.execute("PRAGMA user_version").fetchone()[0] >= 2


def _ensure_agenda_index(db: sqlite3.Connection) -> None:
    _ensure_receiver_index(db)
    if not _agenda_index_ready(db):
        for statement in _AGENDA_INDEX_SCHEMA:
            db.execute(statement)


def _ensure_delivery_receipts(db: sqlite3.Connection) -> None:
    _ensure_agenda_index(db)
    if db.execute("PRAGMA user_version").fetchone()[0] < 3:
        db.execute("""ALTER TABLE results ADD COLUMN delivery TEXT
            CHECK (delivery IS NULL OR length(CAST(delivery AS BLOB)) <= 128000)""")
        db.execute("PRAGMA user_version=3")


def _mark_provisioned(provisioned: Path, *, sync_existing: bool = False) -> None:
    # Keep the marker outside the database directory so loss differs from first use.
    if not provisioned.exists():
        atomic_write_state_text(provisioned, "SQLite peer mailbox initialized\n")
    elif sync_existing:
        # A concurrent first publisher can make the marker visible before fsync.
        fsync_state_directory(provisioned)


def _database(root: Path, *, create: bool = False) -> Path | None:
    path = root / DATABASE
    provisioned = root / PROVISIONED
    if not path.parent.exists() and not provisioned.exists():
        if not create:
            return None
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as temporary:
            # Initialize privately before the first publisher exposes the database.
            staging = Path(temporary) / path.parent.name
            staging.mkdir(mode=0o700)
            database = staging / path.name
            with _connection(database, create=True) as db:
                db.executescript(_SCHEMA)
                db.execute("BEGIN IMMEDIATE")
                _ensure_delivery_receipts(db)
            fsync_state_directory(database)
            try:
                staging.rename(path.parent)
            except OSError:
                if not path.is_file():
                    raise
        fsync_state_directory(path.parent)
    if not path.is_file():
        raise OSError("peer mailbox database is missing; restore the existing mailbox and retry")
    if create:
        _mark_provisioned(provisioned, sync_existing=True)
    return path


@contextmanager
def _connection(path: Path, *, write: bool = False, create: bool = False):
    mode = "rwc" if create else "rw" if write else "ro"
    # Keep Windows extended-length prefixes in the SQLite URI path.
    filename = quote_from_bytes(fsencode(path.absolute()), safe="")
    try:
        connection = sqlite3.connect(
            f"file:{filename}?mode={mode}", uri=True, timeout=_LOCK_WAIT_SECONDS,
        )
        with closing(connection) as db, db:
            if write and path.parts[-2:] == DATABASE.parts:
                _mark_provisioned(path.parents[1] / PROVISIONED)
            if write or create:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA synchronous=FULL")
            yield db
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", 0) & 0xff
        if code in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}:
            raise OSError(
                "peer mailbox database is damaged; restore the existing mailbox and retry the same operation"
            ) from exc
        error_name = getattr(exc, "sqlite_errorname", None)
        detail = f" ({error_name})" if error_name else ""
        message = f"peer mailbox transaction failed{detail}"
        if code == sqlite3.SQLITE_BUSY:
            raise PeerMailboxBusyError(f"io_busy: {message}. Retry the same mailbox operation.") from exc
        raise OSError(message) from exc


def _body(value: dict) -> str:
    data = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if len(data.encode("utf-8")) > 128_000:
        raise ValueError("manager context record too large")
    return data


def _read(root: Path, query: str, args: tuple):
    path = _database(root)
    if path is None:
        return []
    with _connection(path) as db:
        try:
            return db.execute(query, args).fetchall()
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_READONLY_ROLLBACK:
                raise
            # Only SQLite's rollback uses the writable connection. Keep the
            # original query read-only and repeat it once after recovery.
            with _connection(path, write=True) as recovery:
                recovery.execute("PRAGMA user_version").fetchone()
        return db.execute(query, args).fetchall()


def _decode(body: str) -> dict:
    if not isinstance(body, str) or len(body.encode("utf-8")) > 128_000:
        raise ValueError("invalid peer mailbox message")
    value = json.loads(body)
    if not isinstance(value, dict):
        raise ValueError("invalid peer mailbox message")
    return value


def read_message(path: Path) -> dict | None:
    if (len(path.parents) < 4 or path.parents[2].name != "manager-context"
            or path.parents[3].name != ".local" or path.suffix != ".json"):
        if (len(path.parents) >= 3 and path.parent.name == "decisions"
                and path.parents[1].name == "manager-context" and path.parents[2].name == ".local"
                and path.suffix == ".json" and BARE_SHA256_PATTERN.fullmatch(path.stem)):
            return receiver_decision(path)
        return None
    lane = path.parent.parent.name
    if lane == "entries" and BARE_SHA256_PATTERN.fullmatch(path.stem):
        return receiver_entry(path)
    if lane == "peer-operations" and BARE_SHA256_PATTERN.fullmatch(path.stem):
        return operation(path)
    if lane == "replies":
        if re.fullmatch(r"conclusion(?:-[0-9]{8})?", path.stem):
            return result(path)
        if re.fullmatch(r"conclusion(?:-[0-9]{8})?\.delivery", path.stem):
            return delivery_receipt(path)
    return None


def route_for_request(request: dict) -> dict:
    return {**{key: request[key] for key in _QUERIES["routeFields"] if key in request},
            "kind": "peer", "channel_id": "peer"}


def return_route(path: Path) -> dict | None:
    if not BARE_SHA256_PATTERN.fullmatch(path.stem):
        return None
    rows = _read(path.parents[1], _QUERIES["requestById"], (path.stem,))
    return route_for_request(_decode(rows[0][0])) if rows else None


def operation(path: Path) -> dict | None:
    rows = _read(path.parents[2], _QUERIES["operation"],
                 (path.parent.name, path.stem))
    return _decode(rows[0][0]) if rows else None


def publication_views(operation_path: Path, entry_path: Path) -> tuple[dict | None, dict | None]:
    """Read the sender and recipient addresses on one SQLite snapshot.

    An operation can already belong to a different recipient. Look up both
    addresses independently so the caller can detect that conflict.
    """
    rows = _read(operation_path.parents[2], """
        SELECT source.body, COALESCE(target.receiver_override, target.body),
               CASE WHEN target.receiver_override IS NULL THEN target.delivered_at END
        FROM (SELECT 1) AS address
        LEFT JOIN requests AS source ON source.sender_scope=? AND source.operation=?
        LEFT JOIN requests AS target ON target.receiver_scope=? AND target.request_id=?
    """, (operation_path.parent.name, operation_path.stem, entry_path.parent.name, entry_path.stem))
    if not rows:
        return None, None
    [(submitted, received, delivered_at)] = rows
    operation_record = _decode(submitted) if submitted is not None else None
    receiver_record = _decode_receiver_row((received, delivered_at)) if received is not None else None
    return operation_record, receiver_record


def addresses(root: Path, request_id: str | None):
    query = "SELECT receiver_scope, request_id FROM requests"
    rows = _read(root, query + " WHERE request_id=?", (request_id,)) if request_id else _read(root, query, ())
    for receiver, rid in rows:
        if not all(
            isinstance(key, str) and BARE_SHA256_PATTERN.fullmatch(key)
            for key in (receiver, rid)
        ):
            raise ValueError("invalid peer mailbox address")
        yield receiver, rid


def matching_request_ids(root: Path, request_ids: list[str]) -> set[str]:
    """Find the supplied request addresses owned by the local peer mailbox."""
    database = _database(root)
    if database is None:
        return set()
    owned = set()
    with _connection(database) as db:
        # Return discovery can still use its normal route checks during a write.
        db.execute("PRAGMA busy_timeout=0")
        for first in range(0, len(request_ids), 128):
            batch = request_ids[first:first + 128]
            placeholders = ",".join("?" * len(batch))
            rows = db.execute(f"SELECT request_id FROM requests WHERE request_id IN ({placeholders})", batch)
            owned.update(row[0] for row in rows)
    return owned


def _decode_receiver_row(row: tuple[str, str | None]) -> dict:
    body, delivered_at = row
    entry = _decode(body)
    return entry if delivered_at is None else {**entry, "delivered_at": delivered_at}


def receiver_entry(path: Path) -> dict | None:
    rows = _read(path.parents[2], _QUERIES["receiver"], (path.parent.name, path.stem))
    return _decode_receiver_row(rows[0]) if rows else None


def receiver_decision(path: Path) -> dict | None:
    database = _database(path.parents[1])
    if database is None:
        return None
    with _connection(database) as db:
        if not _receiver_index_ready(db):
            return None
        row = db.execute(_QUERIES["receiverDecision"], (path.stem,)).fetchone()
    return _decode(row[0]) if row else None


def update_receiver(path: Path, value: dict) -> None:
    database = _database(path.parents[2])
    if database is not None:
        with _connection(database, write=True) as db:
            identity = (path.parent.name, path.stem)
            if db.execute("SELECT 1 FROM requests WHERE receiver_scope=? AND request_id=?", identity).fetchone():
                db.execute(_QUERIES["updateReceiver"],
                           (_body(value), *identity))


def publish(path: Path, value: dict, receiver_scope: str, entry: dict) -> None:
    database = _database(path.parents[2], create=True)
    assert database is not None
    with _connection(database, write=True) as db:
        _insert_request(db, path, value, receiver_scope, entry)


def _insert_request(db: sqlite3.Connection, path: Path, value: dict, receiver_scope: str, entry: dict) -> None:
    stamp = entry["delivered_at"]
    override = None if entry == {**value, "delivered_at": stamp} else _body(entry)
    try:
        db.execute("""INSERT INTO requests
            (request_id, sender_scope, operation, receiver_scope, delivered_at, receiver_override, body)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (value["request_id"], path.parent.name, path.stem, receiver_scope, stamp, override, _body(value)))
    except sqlite3.IntegrityError as exc:
        raise ValueError("peer request operation identity conflict") from exc
    stored = db.execute(_QUERIES["receiver"], (receiver_scope, value["request_id"])).fetchone()
    if stored is None or _decode_receiver_row(stored) != entry:
        raise ValueError("peer request readback failed")


def _validated_result_key(key: object) -> str:
    if not isinstance(key, str) or not re.fullmatch(r"conclusion(?:-[0-9]{8})?", key):
        raise ValueError("invalid peer result key")
    return key


def result_keys(folder: Path) -> list[str]:
    rows = _read(folder.parents[1], _QUERIES["resultKeys"], (folder.name,))
    return [_validated_result_key(row[0]) for row in rows]


def result_history(folder: Path) -> Iterator[tuple[str, dict]]:
    """Read the existing result chain in bounded, indexed SQLite pages."""
    root, request_id = folder.parents[1], folder.name
    page_size = 64  # Result bodies are bounded at 128,000 bytes each.
    select = "SELECT result_key, body FROM results WHERE request_id=?"
    order = " ORDER BY result_key LIMIT ?"
    rows = _read(root, select + order, (request_id, page_size))
    while rows:
        for key, body in rows:
            yield _validated_result_key(key), _decode(body)
        if len(rows) < page_size:
            return
        rows = _read(root, select + " AND result_key>?" + order, (request_id, rows[-1][0], page_size))


def result(path: Path) -> dict | None:
    rows = _read(path.parents[2], _QUERIES["result"],
                 (path.parent.name, path.stem))
    return _decode(rows[0][0]) if rows else None


def delivery_receipt(path: Path) -> dict | None:
    database = _database(path.parents[2])
    if database is None:
        return None
    with _connection(database) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] < 3:
            return None
        row = db.execute(_QUERIES["delivery"], (path.parent.name, path.name.removesuffix(".delivery.json"))).fetchone()
        return _decode(row[0]) if row else None


def terminal_replay_receipts(path: Path) -> tuple[dict, dict] | None:
    """Read the delivery and terminal consumption of one v3 result together."""
    database = _database(path.parents[2])
    if database is None:
        return None
    with _connection(database) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] < 3:
            return None
        row = db.execute("""
            SELECT delivery, consumed FROM results
            WHERE request_id=? AND result_key=? AND delivery IS NOT NULL AND consumed IS NOT NULL
        """, (path.parent.name, path.stem)).fetchone()
        return (_decode(row[0]), _decode(row[1])) if row else None


def publish_result(path: Path, value: dict, *, receiver_decision: dict | None = None) -> bool:
    root = path.parents[2]
    database = _database(root)
    if database is None:
        return False
    with _connection(database, write=True) as db:
        if receiver_decision is not None:
            db.execute("BEGIN IMMEDIATE")
            _ensure_receiver_index(db)
        written = _insert_result(db, path, value)
        if written and receiver_decision is not None:
            _record_receiver_settlement(db, path.parent.name, receiver_decision, settled="remaining_work" not in value)
        return written


def _insert_result(db: sqlite3.Connection, path: Path, value: dict, *, consumed: dict | None = None) -> bool:
    return bool(db.execute("""
        INSERT INTO results (request_id, result_key, body, sender_scope, recipient_scope, operation, consumed)
        SELECT request_id, ?, ?, receiver_scope, sender_scope, operation, ? FROM requests
        WHERE request_id=?
    """, (path.stem, _body(value), _body(consumed) if consumed is not None else None, path.parent.name)).rowcount)


def _record_receiver_settlement(db: sqlite3.Connection, request_id: str, decision: dict, *, settled: bool) -> None:
    canonical = _body(decision)
    saved = db.execute(_QUERIES["receiverDecision"], (request_id,)).fetchone()
    if saved is not None and _decode(saved[0]) != decision:
        raise ValueError("peer receiver decision identity conflict")
    db.execute(
        "UPDATE requests SET receiver_decision=COALESCE(receiver_decision,?), receiver_settled=? WHERE request_id=?",
        (canonical, int(settled), request_id),
    )


def validate_consumption_identity(receipt: dict, request: dict, result_key: str) -> None:
    if (receipt.get("request_id") != request["request_id"]
            or receipt.get("agent_id") != request["source_agent_id"]
            or receipt.get("goal_id") != request["goal_id"]
            or receipt.get("goal_ref") != request.get("goal_ref")
            or receipt.get("result_key", "conclusion") != result_key):
        raise ValueError("peer consumption identity conflict")
    if "turn_instance_id" in receipt or "disposition" in receipt:
        turn = receipt.get("turn_instance_id")
        if (not isinstance(turn, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", turn)
                or receipt.get("disposition") not in ("accepted", "rejected")):
            raise ValueError("invalid terminal consumption receipt")


def _verified_agenda_record(body: str) -> dict:
    record = _decode(body)
    _body(record)
    return record


def _record_agenda_settlement(db: sqlite3.Connection, root: Path, request_id: str) -> None:
    # Runtime callers hold the exact request fence. Links remain file-backed,
    # so an existing link (including damaged evidence) stays in observation.
    try:
        if (root / "links" / (request_id + ".json")).exists():
            return
    except OSError:
        return
    saved = db.execute("""
        SELECT COALESCE(receiver_override, body) FROM requests WHERE request_id=? AND receiver_settled=1
            AND NOT EXISTS (SELECT 1 FROM results WHERE request_id=requests.request_id AND consumed IS NULL)
    """, (request_id,)).fetchone()
    if saved is None:
        return
    try:
        request = _verified_agenda_record(saved[0])
        if (request.get("source_kind") != "peer" or request.get("request_id") != request_id
                or not request.get("goal_ref") or "request_control" in request or "recipient" in request):
            return
        deliveries = db.execute("PRAGMA user_version").fetchone()[0] >= 3
        results = db.execute(
            f"SELECT result_key, body, consumed, {'delivery' if deliveries else 'NULL'} FROM results WHERE request_id=?",
            (request_id,),
        )
        seen = False
        for key, body, consumed, delivery in results:
            reply, receipt = _verified_agenda_record(body), _verified_agenda_record(consumed)
            if "result_key" in reply and receipt.get("result_key") != key:
                return
            validate_consumption_identity(receipt, request, key)
            if delivery is None:
                # A legacy File delivery can change without invalidating the SQLite index.
                path = root / "replies" / request_id / (key + ".delivery.json")
                try:
                    path.lstat()
                except FileNotFoundError:
                    pass
                else:
                    return
            elif _verified_agenda_record(delivery).get("status") != "delivered":
                return
            seen = True
        if not seen:
            return
    except (KeyError, OSError, TypeError, ValueError):
        # The current acknowledgement can still succeed. The agenda must read
        # and report any damage it finds on the earlier result or receipt.
        return
    db.execute("UPDATE requests SET agenda_settled=1 WHERE request_id=?", (request_id,))


def reopen_agenda_for_link(root: Path, request_id: str) -> None:
    database = _database(root)
    if database is None:
        return
    with _connection(database, write=True) as db:
        if not _agenda_index_ready(db):
            return
        settled = db.execute("SELECT agenda_settled FROM requests WHERE request_id=?", (request_id,)).fetchone()
        if settled == (1,):
            db.execute("UPDATE requests SET agenda_settled=0 WHERE request_id=?", (request_id,))


def prepare_agenda_history(root: Path) -> None:
    """Upgrade the mailbox and rebuild closure on a staging copy."""
    database = _database(root)
    if database is None:
        raise ValueError("agenda history requires SQLite mailbox")
    with _connection(database, write=True) as db:
        db.execute("BEGIN IMMEDIATE")
        _ensure_delivery_receipts(db)
        db.execute("UPDATE requests SET agenda_settled=0 WHERE agenda_settled=1")


def index_verified_receiver_history(root: Path, decisions: list[tuple[str, dict]]) -> None:
    """Promote settled receipts already verified on an isolated cold snapshot."""
    if not decisions:
        return
    database = _database(root)
    if database is None:
        raise ValueError("receiver history requires SQLite mailbox")
    with _connection(database, write=True) as db:
        db.execute("BEGIN IMMEDIATE")
        _ensure_agenda_index(db)
        for request_id, decision in decisions:
            _record_receiver_settlement(db, request_id, decision, settled=True)
            _record_agenda_settlement(db, root, request_id)


def consumption(path: Path) -> dict | None:
    rows = _read(path.parents[2],
                 _QUERIES["consumption"],
                 (path.parent.name, path.name.removesuffix(".consumed.json")))
    return _decode(rows[0][0]) if rows else None


def consume(path: Path, value: dict, *, observed_delivery: dict | None = None) -> None:
    database = _database(path.parents[2])
    if database is None:
        return
    with _connection(database, write=True) as db:
        key = path.name.removesuffix(".consumed.json")
        if observed_delivery is not None and db.execute("PRAGMA user_version").fetchone()[0] >= 3:
            db.execute("BEGIN IMMEDIATE")
            saved = db.execute(_QUERIES["delivery"], (path.parent.name, key)).fetchone()
            if saved is not None and _decode(saved[0]) != observed_delivery:
                raise ValueError("peer result read receipt changed; repeat the Inbox read before acknowledging it")
        updated = db.execute("""
            UPDATE results SET consumed=? WHERE request_id=? AND result_key=? AND consumed IS NULL
        """, (_body(value), path.parent.name, key))
        if not updated.rowcount and db.execute(
                "SELECT 1 FROM results WHERE request_id=? AND result_key=?", (path.parent.name, key)).fetchone():
            raise ValueError("peer consumption receipt already committed; retry the original disposition")
        if updated.rowcount and _agenda_index_ready(db):
            _record_agenda_settlement(db, root=path.parents[2], request_id=path.parent.name)
