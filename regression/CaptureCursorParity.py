"""Compare the Python byte observer and both native TS paths to the Lean cursor contract."""
import hashlib
from itertools import product
from pathlib import Path
import subprocess

from loopx.control_plane.effect_runtime import effect_runtime_request_scope
from loopx.control_plane.quota.turn_envelope import update_native_context_lifecycle
from loopx.control_plane.turn_driver.decision_capture import capture_page_range


def observations():
    text = '"🙂"'
    raw = text.encode()
    digest = hashlib.sha256(raw).hexdigest()
    event = {"session_id": "s", "cwd": "workspace", "hook_event_name": "PostToolUse"}
    ref = {"target": {"context_epoch": "e"}, "sha256": digest, "total_bytes": len(raw)}
    state = {**event, "context_epoch": "e", "recovery": ref, "source_recovery": ref}
    flags = [({}, "none"), ({"eof": True}, "(some true)"), ({"eof": False}, "(some false)")]
    cursors = [({}, ".missing"), ({"next_offset": None}, ".terminal"), ({"next_offset": True}, ".missing")]
    cursors += [({"next_offset": n}, f"(.next {n})") for n in (1, 3, 5, 6)]
    for (offset, body), (flag, eof), (field, cursor) in product(
        [(0, text), (0, text[:1]), (1, text[1:]), (1, text[1]), (0, "")], flags, cursors
    ):
        page = {"schema_version": "context_capture_page_v1", "ok": True, "sha256": digest,
                "total_bytes": len(raw), "offset": offset, "content": body, **flag, **field}
        accepted = capture_page_range(page, raw=raw, digest=digest) is not None
        for selected in (False, True):
            wire = dict(page, read_sections={"/item": "observed"}, source_sha256=digest) if selected else page
            out = update_native_context_lifecycle(state, event, new_epoch="next", pages=[wire], pages_verified=True)
            partial, complete = ("section_reads", "confirmed_read_sections") if selected else ("pending", "candidate")
            if bool(out.get(partial) or out.get(complete)) != accepted:
                raise AssertionError((offset, body, eof, cursor, selected))
            if bool(out.get(complete)) != (accepted and body == text):
                raise AssertionError("partial page changed continuity")
        yield (f"example : valid {len(raw)} ⟨{offset}, {len(body.encode())}, {eof}, {cursor}⟩ = "
               f"{str(accepted).lower()} := by decide")


if __name__ == "__main__":
    with effect_runtime_request_scope():
        rows = list(observations())
    model = Path(__file__).with_name("CaptureCursor.lean").read_text()
    subprocess.run(["lean", "-DwarningAsError=true", "--stdin"], check=True, timeout=60,
                   text=True, input=model + "\nopen CaptureCursor\n" + "\n".join(rows))
    print(f"Lean checked {len(rows)} cursor observations against both native paths.")
