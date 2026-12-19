"""Drive typed native admission from a synthetic Feishu voice message."""

import base64
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import struct
from threading import Thread

import pytest

from loopx.extensions.lark import doubao_voice_transport
from loopx.extensions.lark.conversation_identity import identity_ref
from loopx.extensions.lark.private_conversations import LarkPrivateConversations
from test_native_steward_private import finish, steward  # noqa: F401


def _ogg_page(sequence, flags, samples, packet):
    # The 3-byte Opus silence packet is enough to send a valid tiny container
    # through the product boundary without platform audio encoders.
    page = bytearray(struct.pack("<4sBBQIIIBB", b"OggS", 0, flags, samples, 1, sequence, 0, 1, len(packet)) + packet)
    checksum = 0
    for byte in page:
        checksum ^= byte << 24
        for _ in range(8):
            checksum = ((checksum << 1) ^ (0x04C11DB7 if checksum & 0x80000000 else 0)) & 0xFFFFFFFF
    page[22:26] = checksum.to_bytes(4, "little")
    return bytes(page)


def _synthetic_opus(samples=1272):
    head = b"OpusHead" + struct.pack("<BBHIhB", 1, 1, 312, 48000, 0, 0)
    tags = b"OpusTags" + struct.pack("<II", 0, 0)
    return (
        _ogg_page(0, 2, 0, head)
        + _ogg_page(1, 0, 0, tags)
        + _ogg_page(2, 4, samples, b"\xf8\xff\xfe")
    )


@pytest.fixture
def asr(monkeypatch):
    wire = []
    outcome = {"status": 200, "code": "20000000", "text": "请核对 LoopX 2.4，别动发布。"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            wire.append((self.path, dict(self.headers.items()), body))
            if before_response := outcome.get("before_response"):
                before_response()
            self.send_response(outcome["status"])
            self.send_header("X-Api-Status-Code", outcome["code"])
            self.end_headers()
            self.wfile.write(json.dumps({"result": {"text": outcome["text"]}}).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        def connection(host, *, timeout):
            assert host == "openspeech.bytedance.com" and timeout <= 20
            if outcome.get("timeout"):
                return TimedOutConnection("127.0.0.1", server.server_port)
            return HTTPConnection("127.0.0.1", server.server_port, timeout=timeout)

        monkeypatch.setattr(doubao_voice_transport, "HTTPSConnection", connection)
        monkeypatch.setenv("LOOPX_LARK_STEWARD_VOICE_PROVIDER", "doubao")
        monkeypatch.setenv("LOOPX_LARK_STEWARD_VOICE_PROFILE", "steward-app")
        monkeypatch.setenv("LOOPX_LARK_STEWARD_DOUBAO_ASR_KEY", "synthetic-only")
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield outcome, wire
        finally:
            server.shutdown()
            thread.join()


class TimedOutConnection(HTTPConnection):
    def getresponse(self):
        raise TimeoutError("simulated response timeout")


def _event(provider, name="voice", *, profile="steward-app", key="file_example"):
    event = provider.event(profile, name, f'<audio key="{key}" duration="0.02s"/>', kind="audio")
    provider.messages[event["message_id"]]["body"] = {"content": json.dumps({"file_key": key, "duration": 20})}
    return event


def _resource_runner(provider, *, audio, denied=False):
    downloads = []

    def runner(args, cwd=None, timeout=None):
        if "+messages-resources-download" not in args:
            result = provider(args, cwd, timeout)
            if "+messages-mget" in args:
                rendered = json.loads(result["stdout"])
                for row in rendered["data"]["items"]:
                    if row.get("msg_type") == "audio":
                        row.pop("body", None)
                result["stdout"] = json.dumps(rendered)
            return result
        assert args[args.index("--profile") + 1] == "steward-app"
        assert args[args.index("--type") + 1] == "file" and args[args.index("--as") + 1] == "bot"
        message_id = args[args.index("--message-id") + 1]
        key = args[args.index("--file-key") + 1]
        assert json.loads(provider.messages[message_id]["body"]["content"])["file_key"] == key
        output = Path(cwd, args[args.index("--output") + 1])
        downloads.append((message_id, key, output))
        if denied:
            return {"returncode": 1, "stdout": '{"ok":false}', "stderr": "private diagnostic"}
        output.write_bytes(audio)
        return {"returncode": 0, "stdout": json.dumps({"ok": True, "data": {"saved_path": str(output)}})}

    return runner, downloads


def test_voice_keeps_original_session_and_delivers_once_after_transport_restart(steward, asr):  # noqa: F811
    store, runtime, provider, transport, binding, capture, _ = steward
    outcome, wire = asr
    profile = "steward-app"
    assert transport.admit(profile, provider.event(profile, "before-voice", "Start the conversation."))["status"] == "durably_accepted"
    original, = transport.core.pending()
    assert finish(runtime, original)["status"] == "completed"
    assert transport.reconcile() == 1
    audio = _synthetic_opus()
    event = _event(provider)
    transport.runner, downloads = _resource_runner(provider, audio=audio)
    assert transport.admit(profile, event)["status"] == "durably_accepted"
    ref = identity_ref(binding["provider_ref"], event["message_id"])
    voice = transport.core.read_request(ref)
    assert voice["session_id"] == original["session_id"]
    assert voice["turn_id"] != original["turn_id"]
    assert voice["message"] == outcome["text"] and not voice.get("attachments")
    assert finish(runtime, voice)["status"] == "completed"
    writes = len(provider.writes)
    restarted = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
                                         runner=transport.runner, cli_bin=transport.cli_bin)
    assert restarted.admit(profile, {**event, "event_id": "redelivery"})["status"] == "durably_accepted"
    assert restarted.reconcile() == 1
    assert len(provider.writes) == writes + 1
    delivered = provider.messages[f"om_out_{writes}"]
    assert delivered["chat_id"] == event["chat_id"]
    assert delivered["sender"]["id"] == provider.profile_apps[profile]
    assert restarted.admit(profile, event)["status"] == "durably_accepted"
    assert restarted.reconcile() == 0
    messages = store.messages(original["session_id"])
    assert any(row["role"] == "user" and row["text"] == outcome["text"] for row in messages)
    assert outcome["text"] in json.dumps(
        [json.loads(line) for line in capture.read_text().splitlines()], ensure_ascii=False,
    )
    assert len(downloads) == len(wire) == 1
    assert not downloads[0][2].parent.exists()
    path, headers, body = wire[0]
    assert path == "/api/v3/auc/bigmodel/recognize/flash"
    assert headers["X-Api-Resource-Id"] == "volc.bigasr.auc_turbo"
    assert headers["X-Api-Key"] == "synthetic-only" and headers["X-Api-Sequence"] == "-1"
    assert headers["X-Api-Request-Id"] == body["user"]["uid"]
    assert body["audio"] == {
        "format": "ogg",
        "codec": "opus",
        "data": base64.b64encode(audio).decode(),
    }
    assert body["request"] == {"model_name": "bigmodel"}


@pytest.mark.parametrize(("case", "message", "submitted"), [
    ("resource_denied", "无法从原消息下载", False),
    ("malformed", "语音格式无效", False),
    ("too_long", "最长支持 2 分钟", False),
    ("silence", "未识别到有效语音", True),
    ("provider_bad_format", "语音格式无效", True),
    ("provider_denied", "语音资源授权不可用", True),
    ("provider_invalid_key", "语音资源授权不可用", True),
    ("provider_resource_ungranted", "语音资源授权不可用", True),
    ("limit", "限流或繁忙", True),
    ("timeout", "语音转写超时", True),
    ("oversized_response", "语音转写结果过长", True),
])
def test_voice_failures_return_to_source_without_model_turn(steward, asr, case, message, submitted):  # noqa: F811
    _, runtime, provider, transport, binding, _, _ = steward
    outcome, wire = asr
    audio = {
        "malformed": b"not audio",
        "too_long": _synthetic_opus(samples=121 * 48000),
    }.get(case, _synthetic_opus())
    outcome.update({
        "silence": {"code": "20000003"},
        "provider_bad_format": {"code": "45000151"},
        "provider_denied": {"status": 403},
        "provider_invalid_key": {"status": 200, "code": "45000010"},
        "provider_resource_ungranted": {"status": 200, "code": "45000030"},
        "limit": {"status": 429},
        "timeout": {"timeout": True},
        "oversized_response": {"text": "x" * (256 * 1024 + 1)},
    }.get(case, {}))
    transport.runner, downloads = _resource_runner(provider, audio=audio, denied=case == "resource_denied")
    event = _event(provider, case)
    assert transport.admit("steward-app", event)["status"] == "command_recorded"
    ref = identity_ref(binding["provider_ref"], event["message_id"])
    assert transport.core.read_request(ref)["turn_id"] is None
    assert transport.reconcile() == 1
    assert message in provider.writes[-1][1] and "尚未提交执行" in provider.writes[-1][1]

    restarted = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
                                         runner=transport.runner, cli_bin=transport.cli_bin)
    assert restarted.admit("steward-app", event)["status"] == "command_recorded"
    assert restarted.reconcile() == 0
    assert len(downloads) == 1
    if case == "timeout":
        # The simulated client can close before the server reads the body,
        # but duplicate delivery cannot start a second request.
        assert len(wire) <= 1
    else:
        assert len(wire) == int(submitted)
    assert not downloads[0][2].parent.exists()


def test_voice_refuses_ineligible_or_conflicting_sources_before_download(steward, asr):  # noqa: F811
    _, _, provider, transport, _, _, _ = steward
    _, wire = asr
    transport.runner, downloads = _resource_runner(provider, audio=_synthetic_opus())
    event = _event(provider, "other-sender")
    assert transport.admit("steward-app", {**event, "sender_id": "ou_other"})["status"] == "audience_rejected"
    other_app = _event(provider, "other-app", profile="notes-app")
    assert transport.admit("notes-app", other_app)["status"] == "command_recorded"
    app = provider.profile_apps["steward-app"]
    provider.profile_apps["steward-app"] = "cli_new_app"
    wrong_app = _event(provider, "wrong-app")
    assert transport.admit("steward-app", wrong_app)["status"] == "audience_rejected"
    provider.profile_apps["steward-app"] = app
    recalled = _event(provider, "recalled")
    provider.messages[recalled["message_id"]]["deleted"] = True
    assert transport.admit("steward-app", recalled)["status"] == "source_verification_failed"
    conflict = _event(provider, "cross-message")
    provider.messages[conflict["message_id"]]["body"] = {"content": '{"file_key":"file_other"}'}
    assert transport.admit("steward-app", conflict)["status"] == "command_recorded"
    assert len(wire) == len(downloads) == 0


def test_voice_interruption_after_upload_is_not_replayed(steward, asr, monkeypatch):  # noqa: F811
    from loopx.extensions.lark import private_conversations

    _, runtime, provider, transport, binding, _, _ = steward
    _, wire = asr
    transport.runner, downloads = _resource_runner(provider, audio=_synthetic_opus())
    event = _event(provider, "interrupted")
    receive = private_conversations.recognize_doubao_voice

    def interrupted(*args, **kwargs):
        receive(*args, **kwargs)
        raise RuntimeError("simulated process loss before persisting the result")

    monkeypatch.setattr(private_conversations, "recognize_doubao_voice", interrupted)
    with pytest.raises(RuntimeError, match="simulated process loss"):
        transport.admit("steward-app", event)
    restarted = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
                                         runner=transport.runner, cli_bin=transport.cli_bin)
    assert restarted.admit("steward-app", event)["status"] == "command_recorded"
    ref = identity_ref(binding["provider_ref"], event["message_id"])
    assert restarted.core.read_request(ref)["turn_id"] is None
    assert restarted.reconcile() == 1
    assert "转写结果未能确认" in provider.writes[-1][1]
    assert len(downloads) == len(wire) == 1


def test_voice_recall_during_recognition_does_not_start_a_turn(steward, asr):  # noqa: F811
    _, _, provider, transport, binding, _, _ = steward
    outcome, wire = asr
    transport.runner, downloads = _resource_runner(provider, audio=_synthetic_opus())
    event = _event(provider, "withdrawn-during-transcription")
    outcome["before_response"] = lambda: provider.messages[event["message_id"]].update(deleted=True)
    assert transport.admit("steward-app", event)["status"] == "source_verification_failed"
    ref = identity_ref(binding["provider_ref"], event["message_id"])
    assert not (transport.core.root / f"{ref}.json").exists()
    assert transport.reconcile() == 0 and not provider.writes
    assert len(downloads) == len(wire) == 1


def test_voice_exact_control_transcript_remains_ordinary_input(steward, asr):  # noqa: F811
    _, runtime, provider, transport, binding, _, _ = steward
    outcome, wire = asr
    outcome["text"] = "/stop"
    transport.runner, downloads = _resource_runner(provider, audio=_synthetic_opus())
    event = _event(provider, "transcribed-slash")
    assert transport.admit("steward-app", event)["status"] == "durably_accepted"
    ref = identity_ref(binding["provider_ref"], event["message_id"])
    row = transport.core.read_request(ref)
    assert row["message"] == "/stop" and row["turn_id"] and row.get("command") is None
    assert finish(runtime, row)["status"] == "completed"
    assert len(downloads) == len(wire) == 1


def test_voice_supports_legacy_app_and_access_key_headers_and_rejects_partial_pair(steward, asr, monkeypatch):  # noqa: F811
    from loopx.extensions.lark.private_voice import steward_voice_health

    _, runtime, provider, transport, binding, _, _ = steward
    outcome, wire = asr
    monkeypatch.delenv("LOOPX_LARK_STEWARD_DOUBAO_ASR_KEY", raising=False)
    monkeypatch.setenv("LOOPX_LARK_STEWARD_DOUBAO_APP_KEY", "app-only-synthetic")
    monkeypatch.delenv("LOOPX_LARK_STEWARD_DOUBAO_ACCESS_KEY", raising=False)
    assert steward_voice_health("steward-app") == {
        "enabled": True,
        "provider": "doubao",
        "profile_matched": True,
        "credential_configured": False,
        "ready": False,
    }

    audio = _synthetic_opus()
    transport.runner, downloads = _resource_runner(provider, audio=audio)
    partial_event = _event(provider, "partial-legacy-creds")
    assert transport.admit("steward-app", partial_event)["status"] == "command_recorded"
    assert transport.reconcile() == 1
    assert "尚未配置豆包语音凭据" in provider.writes[-1][1]
    assert len(wire) == 0 and len(downloads) == 1

    monkeypatch.setenv("LOOPX_LARK_STEWARD_DOUBAO_ACCESS_KEY", "access-token-synthetic")
    assert steward_voice_health("steward-app") == {
        "enabled": True,
        "provider": "doubao",
        "profile_matched": True,
        "credential_configured": True,
        "ready": True,
    }
    full_event = _event(provider, "full-legacy-creds")
    assert transport.admit("steward-app", full_event)["status"] == "durably_accepted"
    ref = identity_ref(binding["provider_ref"], full_event["message_id"])
    admitted = transport.core.read_request(ref)
    assert admitted["message"] == outcome["text"]
    assert finish(runtime, admitted)["status"] == "completed"
    assert len(wire) == 1
    _, headers, _ = wire[0]
    assert "X-Api-Key" not in headers
    assert headers["X-Api-App-Key"] == "app-only-synthetic"
    assert headers["X-Api-Access-Key"] == "access-token-synthetic"


def test_steward_voice_diagnostics_projected_in_lark_bridge_status_without_secret_leak(steward, monkeypatch):  # noqa: F811
    from types import SimpleNamespace
    from loopx.chat_server import ChatHTTPServer, ChatRequestHandler
    from loopx.cli import build_parser
    from loopx.cli_commands.lark_bridge import run
    from loopx.extensions.lark.cli_resolution import LarkCliResolution

    store, runtime, provider, transport, binding, _, _ = steward
    contexts = runtime.project_contexts
    project_ref = contexts.available()[0]["project_ref"]
    if not any(row["transport_ref"] == "notes-app" for row in contexts.conversation_bindings.read()["bindings"]):
        observed_notes = contexts.conversation_bindings.observe("notes-app")
        contexts.conversation_bindings.configure(
            transport_ref="notes-app",
            project_ref=project_ref,
            executor_endpoint_id="codex",
            context_kind="project",
            project_grant="workspace_read",
            expected_provider_ref=observed_notes["provider_ref"],
            expected_operator_ref=observed_notes.get("operator_ref"),
        )
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller, server.verbose = store, runtime, False
    server.selected_goal_id = None
    server.lark_cli_resolution = LarkCliResolution(
        command="lark-cli", available=True, source="explicit", version="fixture", error_code=None,
    )
    server.registry_path, server.runtime_root_override = runtime.registry_path, store.root.parent
    server.lark_runner, server.lark_private_conversations = provider, transport
    server.lark_goal_topic_runtime = SimpleNamespace(
        refresh=lambda: None, health_snapshot=lambda: {}, close=lambda: None,
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}"
    try:
        for var in (
            "LOOPX_LARK_STEWARD_VOICE_PROVIDER",
            "LOOPX_LARK_STEWARD_VOICE_PROFILE",
            "LOOPX_LARK_STEWARD_DOUBAO_ASR_KEY",
            "LOOPX_LARK_STEWARD_DOUBAO_APP_KEY",
            "LOOPX_LARK_STEWARD_DOUBAO_ACCESS_KEY",
        ):
            monkeypatch.delenv(var, raising=False)

        def read_status():
            payload = run(build_parser().parse_args(["lark-bridge", "status", "--endpoint", endpoint]))
            assert payload["ok"] is True
            rows = {row["binding_id"]: row for row in payload["diagnostics"]["connections"]}
            return payload, rows

        _, rows_disabled = read_status()
        assert rows_disabled[binding["binding_id"]]["steward_voice"] == {
            "enabled": False,
            "provider": None,
            "profile_matched": False,
            "credential_configured": False,
            "ready": False,
        }
        project_rows = [row for bid, row in rows_disabled.items() if bid != binding["binding_id"]]
        assert len(project_rows) == 1 and "steward_voice" not in project_rows[0]

        monkeypatch.setenv("LOOPX_LARK_STEWARD_VOICE_PROVIDER", "doubao")
        monkeypatch.setenv("LOOPX_LARK_STEWARD_VOICE_PROFILE", "steward-app")
        _, rows_missing_cred = read_status()
        assert rows_missing_cred[binding["binding_id"]]["steward_voice"] == {
            "enabled": True,
            "provider": "doubao",
            "profile_matched": True,
            "credential_configured": False,
            "ready": False,
        }

        secret_marker = "doubao-secret-do-not-leak-987654"
        monkeypatch.setenv("LOOPX_LARK_STEWARD_DOUBAO_ASR_KEY", secret_marker)
        full_payload, rows_ready = read_status()
        assert rows_ready[binding["binding_id"]]["steward_voice"] == {
            "enabled": True,
            "provider": "doubao",
            "profile_matched": True,
            "credential_configured": True,
            "ready": True,
        }
        assert secret_marker not in json.dumps(full_payload)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
