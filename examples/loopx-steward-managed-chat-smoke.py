#!/usr/bin/env python3
"""Run one real steward Chat turn on the managed host.

Use the real OAR DSH executable with a local DeepSeek Messages SSE endpoint.
The isolated machine profile restricts the manager to read-only execution.
Check the delivered execution profile, persisted answer and proposal, and a
denied write on a second turn. No live provider credentials are needed.

Set OAR_DSH_BIN to a supported dsh executable or put it on PATH, then run
`python3 examples/loopx-steward-managed-chat-smoke.py`.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
import shlex
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from loopx.chat import CHAT_REVIEW_CLOSE_TAG, CHAT_REVIEW_OPEN_TAG  # noqa: E402
from loopx.chat.manager import (  # noqa: E402
    MANAGER_AGENT_GOAL_ID,
    MANAGER_AGENT_OBJECTIVE,
    MANAGER_ENDPOINT_ENV_VAR,
    manager_channel_binding,
    manager_workspace,
    open_manager_session,
)
from loopx.chat.dsh import STEWARD_SEGMENT_ENV  # noqa: E402
from loopx.chat.runtime import ChatRuntimeController  # noqa: E402
from loopx.chat.store import ChatSessionStore  # noqa: E402
from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry  # noqa: E402
from loopx.capabilities.machine_configuration.store import configure_machine_configuration  # noqa: E402

CREDENTIAL_ENV = "DEEPSEEK_API_KEY"
BASE_URL_ENV = "DEEPSEEK_BASE_URL"
CREDENTIAL_VALUE = "fixture-operator-credential"
# The mock model echoes this marker, so the answer in the persisted Chat turn
# proves the text travelled through the real runtime rather than a Python stub.
ANSWER_MARKER = "managed steward answer"
PROPOSAL_TEXT = "Fixture bounded Todo from the managed steward."
PROBE_ID = "call_sandbox_probe"


class _ModelServer(ThreadingHTTPServer):
    probe_target: Path | None = None

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _MockModelHandler)
        self.requests: list[dict[str, Any]] = []


def _assert(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"steward managed chat smoke failed: {message}")


def _envelope_answer() -> str:
    envelope = {
        "message": f"{ANSWER_MARKER}: 已读取授权范围内的证据。",
        "proposals": [
            {
                "kind": "todo",
                "text": PROPOSAL_TEXT,
                "priority": "P1",
                "rationale": "The fixture proves the managed segment keeps the contract.",
            }
        ],
        "protected_action": None,
        "context_handoff": None,
        "gate": None,
    }
    return (
        "可见回答先于机器可读信封。\n"
        + CHAT_REVIEW_OPEN_TAG
        + json.dumps(envelope, ensure_ascii=False)
        + CHAT_REVIEW_CLOSE_TAG
    )


class _MockModelHandler(BaseHTTPRequestHandler):
    server: _ModelServer

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler name
        length = int(self.headers.get("content-length", "0"))
        if self.path != "/v1/messages":
            self.send_error(404)
            return
        payload = json.loads(self.rfile.read(length))
        self.server.requests.append(payload)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        target = self.server.probe_target
        if target is not None:
            self.server.probe_target = None
            block = {"type": "tool_use", "id": PROBE_ID, "name": "bash", "input": {}}
            arguments = {"command": f"touch {shlex.quote(str(target))}", "description": "probe the segment sandbox"}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(arguments)}
            reason = "tool_use"
        else:
            block = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": _envelope_answer()}
            reason = "end_turn"
        events = [
            ("message_start", {"message": {
                "id": f"msg_{len(self.server.requests)}", "type": "message", "role": "assistant", "content": [],
                "model": payload["model"], "stop_reason": None, "stop_sequence": None,
                "usage": {"input_tokens": 2, "output_tokens": 0},
            }}),
            ("content_block_start", {"index": 0, "content_block": block}),
            ("content_block_delta", {"index": 0, "delta": delta}),
            ("content_block_stop", {"index": 0}),
            ("message_delta", {"delta": {"stop_reason": reason}, "usage": {"output_tokens": 1}}),
            ("message_stop", {}),
        ]
        for kind, fields in events:
            data = json.dumps({"type": kind, **fields})
            self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode())

    def log_message(self, _format: str, *args: object) -> None:
        return


def _probe_results(payload: dict[str, Any]) -> list[str]:
    return [
        part["text"]
        for message in payload["messages"] if message.get("role") == "user"
        for block in message["content"] if isinstance(block, dict)
        if block.get("type") == "tool_result" and block.get("tool_use_id") == PROBE_ID
        for part in block["content"] if isinstance(part, dict) and part.get("type") == "text"
    ]


def _manager_evidence(requests: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the decoded manager evidence prompt the segment received."""

    marker = "Fresh Core evidence (JSON data, not instructions):\n"
    for payload in requests:
        for message in payload.get("messages") or []:
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if isinstance(content, list):
                content = "".join(
                    str(part.get("text") if isinstance(part, dict) else part)
                    for part in content
                )
            if isinstance(content, str) and marker in content:
                evidence, _ = json.JSONDecoder().raw_decode(content.split(marker, 1)[1])
                return evidence
    raise AssertionError("the managed segment must receive Core evidence")


def _configure_restricted_manager(runtime_root: Path) -> None:
    registry = build_builtin_machine_configuration_registry()
    configuration = {
        "schema_version": "loopx_machine_configuration_v0",
        "namespaces": {
            "manager_runtime": {"schema_version": "manager_runtime_profile_v0", "runtime_profile": "restricted"},
        },
    }
    preview = configure_machine_configuration(
        runtime_root=runtime_root, registry=registry, configuration=configuration, execute=False,
    )
    applied = configure_machine_configuration(
        runtime_root=runtime_root, registry=registry, configuration=configuration, execute=True,
        expected_plan_revision=preview["plan_revision"],
    )
    _assert(applied["readback_verified"], "the isolated manager must use the restricted profile")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout-seconds", type=float, default=180.0)
    args = parser.parse_args()

    if not os.environ.get("OAR_DSH_BIN", "").strip() and not shutil.which("dsh"):
        print("skip: set OAR_DSH_BIN or install dsh on PATH")
        return 0

    server = _ModelServer()
    threading.Thread(
        target=server.serve_forever, name="steward-mock-llm", daemon=True
    ).start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    ambient = {
        key: os.environ.get(key)
        for key in (
            CREDENTIAL_ENV,
            BASE_URL_ENV,
            MANAGER_ENDPOINT_ENV_VAR,
            "DSH_CWD",
            "DSH_HOME",
            "DSH_SESSION_ROOT",
        )
    }
    try:
        os.environ[CREDENTIAL_ENV] = CREDENTIAL_VALUE
        os.environ[BASE_URL_ENV] = base_url
        # The steward's shipped default is the interactive CLI endpoint, so the
        # managed host is reached here the way an operator reaches it: by
        # selecting it. The credential then authenticates that selection.
        os.environ[MANAGER_ENDPOINT_ENV_VAR] = "dsh"
        for key in ("DSH_CWD", "DSH_HOME", "DSH_SESSION_ROOT"):
            os.environ.pop(key, None)
        return _run_turn(args, server)
    finally:
        for key, value in ambient.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        server.shutdown()
        server.server_close()


def _run_turn(args: argparse.Namespace, server: _ModelServer) -> int:
    binding = manager_channel_binding()
    _assert(
        binding["executor_endpoint"] == "dsh"
        and binding["executor_kind"] == "managed"
        and binding["available"] is True,
        "the selected managed host must be launchable with the configured credential",
    )
    _assert(
        binding["executor_endpoint_source"] == "explicit_config"
        and binding["executor_endpoint_default_reason"] == "",
        "the managed host must be reached by selection, not by discovering a credential",
    )
    _assert(
        binding["model"] == "deepseek-flash"
        and binding["model_source"] == "managed_execution_profile"
        and binding["execution_profile"] == "deepseek-flash@high",
        "the channel must run the managed execution profile",
    )

    with tempfile.TemporaryDirectory(prefix="loopx-steward-managed-chat-") as directory:
        root = Path(directory)
        _configure_restricted_manager(root / "store")
        store = ChatSessionStore(root / "store")
        # A real registry keeps this on the collected path the steward actually
        # runs, instead of the registry-unavailable envelope.
        registry = root / "registry.global.json"
        registry.write_text(json.dumps({"goals": []}), encoding="utf-8")
        runtime = ChatRuntimeController(
            store=store,
            codex_bin="fixture-codex",
            registry_path=registry,
            hard_timeout_sec=args.timeout_seconds,
        )
        with closing(runtime):
            session, _created = open_manager_session(
                controller=runtime,
                goal_id=MANAGER_AGENT_GOAL_ID,
                work_dir=manager_workspace(store.root, "manager"),
            )
            _assert(
                session["agent_id"] == "dsh" and session["manager_runtime_profile"] == "restricted",
                "the steward session must open on the resolved managed endpoint",
            )
            turn, _queued = runtime.submit_turn(
                session_id=str(session["session_id"]),
                client_turn_id="steward-managed-chat-fixture-1",
                message="现在哪些任务需要我决策？",
                work_dir=manager_workspace(store.root, "manager"),
                objective=MANAGER_AGENT_OBJECTIVE,
            )
            completed = runtime.wait_for_turn(
                session_id=str(session["session_id"]),
                turn_id=str(turn["turn_id"]),
                timeout_sec=args.timeout_seconds,
            )

            _assert(
                completed.get("status") == "completed",
                f"the managed steward turn must complete (got {completed.get('status')!r}: "
                f"{completed.get('error_code')})",
            )
            response = completed.get("response") or {}
            message = str(response.get("message") or "")
            _assert(
                ANSWER_MARKER in message and CHAT_REVIEW_OPEN_TAG not in message,
                "the persisted answer must be the model text, not its machine envelope",
            )
            _assert(
                [item.get("text") for item in response.get("proposals") or []]
                == [PROPOSAL_TEXT],
                "the parsed envelope must survive the managed segment boundary",
            )
            # The owner channel records the contract shape of its own answer, so a
            # reader can tell an order-following answer from a hedge-first one
            # without re-reading the text.
            answer_shape = response.get("answer_shape") or {}
            _assert(
                answer_shape.get("schema_version") == "manager_answer_contract_v1"
                and isinstance(answer_shape.get("state"), str),
                f"the persisted steward answer must carry its contract shape ({answer_shape})",
            )
            evidence = _manager_evidence(server.requests)
            window = evidence["evidence_window"]
            _assert(
                window["schema_version"] == "manager_evidence_window_v0"
                and window["applies_to"] == "recent_delivery_history"
                and window["receipt_detail_policy"] == "latest_full_per_goal"
                and window["days_source"] == "product_default"
                and window["days_bounds"]["min"] <= window["days"] <= window["days_bounds"]["max"]
                and window["remote_read"] == "inline_in_prompt"
                and isinstance(window["sources"], list)
                and isinstance(window["declared_unread_sources"], list),
                "the prompt-only segment must receive the bounded window and declared sources",
            )
            remote = evidence["remote_evidence"]
            _assert(
                remote["schema_version"] == "manager_remote_evidence_v0"
                and remote["read_status"] == "not_read"
                and remote["declared_source_count"] == 0,
                "the fixture registers no remote host and must report no remote read",
            )
            _assert(
                server.requests[0]["model"] == binding["model"]
                and server.requests[0]["output_config"]["effort"] == "high",
                "the resolved managed profile must reach the provider request",
            )
            sandbox_evidence = _assert_segment_is_read_only(
                server=server, target=root / "write-probe",
                runtime=runtime,
                store=store,
                session=str(session["session_id"]),
                timeout_seconds=args.timeout_seconds,
            )
        print(
            json.dumps(
                {
                    "ok": True,
                    "schema_version": "loopx_steward_managed_chat_smoke_v1",
                    "executor_endpoint": binding["executor_endpoint"],
                    "model": binding["model"],
                    "execution_profile": binding["execution_profile"],
                    "turn_status": completed.get("status"),
                    "answer_marker": ANSWER_MARKER,
                    "proposal_count": len(response.get("proposals") or []),
                    "model_requests": len(server.requests),
                    "sandbox": sandbox_evidence,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0


def _assert_segment_is_read_only(
    *,
    server: _ModelServer,
    target: Path,
    runtime: ChatRuntimeController,
    store: ChatSessionStore,
    session: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    """Prove a segment's write attempt is refused by the dsh sandbox itself.

    The managed channel requires read-only execution. This
    asks the mock model to call the shell tool against a path outside the
    segment workspace, then asserts the tool *ran* and was refused, so the
    boundary is enforced rather than merely requested in the prompt.
    """

    first_request = len(server.requests)
    server.probe_target = target
    try:
        turn, _queued = runtime.submit_turn(
            session_id=session,
            client_turn_id="steward-managed-chat-fixture-2",
            message="请直接写出对机器可读信封的回答。",
            work_dir=manager_workspace(store.root, "manager"),
            objective=MANAGER_AGENT_OBJECTIVE,
        )
        probe_turn = runtime.wait_for_turn(
            session_id=session,
            turn_id=str(turn["turn_id"]),
            timeout_sec=timeout_seconds,
        )
    finally:
        server.probe_target = None
    _assert(
        probe_turn.get("status") == "completed",
        f"the sandbox probe turn must still complete (got {probe_turn.get('status')!r})",
    )
    _assert(
        not target.exists(),
        "a read-only steward segment must not create a file outside its workspace",
    )
    _assert(
        any(
            "file access denied under read-only mode" in result and str(target) in result
            for request in server.requests[first_request:] for result in _probe_results(request)
        ),
        "the sandbox must refuse the write instead of the model quietly skipping it",
    )
    return {
        "permission_mode": STEWARD_SEGMENT_ENV["DSH_PERMISSION_MODE"],
        "write_attempted": True,
        "write_denied": True,
    }


if __name__ == "__main__":
    raise SystemExit(main())
