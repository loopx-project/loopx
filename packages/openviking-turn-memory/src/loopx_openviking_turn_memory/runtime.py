"""Private delivery receipts, independent of Goal state and provider-side extraction."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
from typing import Any

from .transport import Client, Rejected


def _open(path: Path) -> sqlite3.Connection:
    if path.is_symlink() or (path.exists() and path.stat().st_size == 0):
        raise ValueError("unreadable turn memory ledger")
    fresh = not path.exists()
    db = sqlite3.connect(path, isolation_level=None, timeout=0.25)
    try:
        if fresh:
            path.chmod(0o600)
            # One row per event, never transcript text. Retaining the primary
            # key prevents an old retry becoming a new delivery after pruning.
            db.execute("""CREATE TABLE receipts (
                event TEXT PRIMARY KEY, request TEXT NOT NULL, epoch TEXT NOT NULL,
                session TEXT NOT NULL, position INTEGER NOT NULL CHECK (position > 0),
                stage INTEGER NOT NULL CHECK (stage BETWEEN 0 AND 3),
                sending INTEGER NOT NULL CHECK (sending IN (0,1)))""")
            db.execute("CREATE INDEX epochs ON receipts(epoch)")
        db.row_factory = sqlite3.Row
        return db
    except Exception:
        db.close()
        raise


def _reserve(db: sqlite3.Connection, request: dict[str, Any]) -> sqlite3.Row:
    event, epoch = request["event_id"], request["session_key"]
    previous = db.execute("SELECT * FROM receipts WHERE event=?", (event,)).fetchone()
    if isinstance(previous, sqlite3.Row):
        return previous
    last = db.execute(
        "SELECT * FROM receipts WHERE epoch=? ORDER BY rowid DESC LIMIT 1", (epoch,),
    ).fetchone()
    # Never interleave a newer turn with an incomplete or uncertain operation.
    # A late retry is bound to its own original session and commit decision.
    if last and last["stage"] == 3 and not last["sending"]:
        session, position, stage = last["session"], last["position"] + 1, 1
    else:
        session = "lx-" + sha256((epoch + event).encode()).hexdigest()[:40]
        position, stage = 1, 0
    db.execute("INSERT INTO receipts VALUES (?,?,?,?,?,?,0)",
               (event, request["request_id"], epoch, session, position, stage))
    row = db.execute("SELECT * FROM receipts WHERE event=?", (event,)).fetchone()
    if not isinstance(row, sqlite3.Row):
        raise ValueError("turn memory receipt missing after reservation")
    return row


def _receipt(status: str, writes: bool | None) -> dict[str, Any]:
    return {"status": status, "external_writes_performed": writes}


def _deliver(db: sqlite3.Connection, client: Client, request: dict[str, Any]) -> dict[str, Any]:
    row = _reserve(db, request)
    if row["sending"] or row["request"] != request["request_id"]:
        return _receipt("uncertain", None)
    if row["stage"] == 3:
        return _receipt("already_captured", False)
    client.check_scope()
    content = request["content"]
    final = content["compacted"] or content["source"] in ("direct_chat", "lark_mention")
    commit = final or row["position"] % 3 == 0
    event, session = row["event"], row["session"]
    wrote = False
    for stage in range(row["stage"], 3 if commit else 2):
        # Autocommit this fence before I/O. A crash during a request leaves it
        # in place. A lost acknowledgement is never permission to POST again.
        db.execute("UPDATE receipts SET sending=1 WHERE event=?", (event,))
        try:
            if stage == 0:
                client.create(session)
            elif stage == 1:
                client.append(session, event, content["inbound"], content["outbound"])
            else:
                client.commit(session, keep=0 if final else 2)
            wrote = True
            next_stage = 3 if stage == 1 and not commit else stage + 1
            db.execute("UPDATE receipts SET sending=0, stage=? WHERE event=?", (next_stage, event))
        except Rejected:
            db.execute("UPDATE receipts SET sending=0 WHERE event=?", (event,))
            return _receipt("provider_unavailable", wrote)
        except Exception:
            return _receipt("uncertain", True if wrote else None)
    return _receipt("captured", wrote)


def capture(directory: Path, client: Client, request: dict[str, Any]) -> dict[str, Any]:
    ledger = directory / "captures"
    if ledger.is_symlink():
        raise ValueError("invalid receipt directory")
    ledger.mkdir(mode=0o700, exist_ok=True)
    path = ledger / (client.profile.namespace + ".sqlite")
    # Hold one cross-process lock for this scope, independent of the ledger's
    # autocommit writes. SQLite releases it even if the parent kills the child.
    guard = path.with_suffix(".lock")
    if guard.is_symlink():
        raise ValueError("invalid delivery lock")
    with closing(sqlite3.connect(guard, timeout=client.remaining())) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        with closing(_open(path)) as db:
            return _deliver(db, client, request)
