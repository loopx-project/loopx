"""Qualification over real HTTP/files, including interrupted and hostile transfers."""

from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
import subprocess
import sys
import tarfile
import threading
from urllib.parse import parse_qs, urlsplit

import pytest

from loopx.cli_commands import update_artifact as update


def test_exported_bootstrap_validates_metadata_without_an_installed_package(tmp_path):
    script = tmp_path / "bootstrap.py"
    script.write_text(update.standalone_source(), encoding="utf-8")
    descriptor = manifest(b"runtime", "https://publisher.invalid/runtime.tar.gz")
    probe = """
import json,runpy,sys
module=runpy.run_path(sys.argv[1])
value=json.load(sys.stdin)
assert module['validate_manifest'](value)==value
profile = module['PUBLIC_DEFAULT_CONTRACT']
assert module['validate_manifest']({**value, 'default_contract':profile})['default_contract']==profile
published = {**value, module['QUALIFIED_DEFAULT_CONTRACT_FIELD']: profile}
assert module['validate_published_manifest'](published)=={**value, 'default_contract':profile}
try:module['validate_manifest']({**published, 'default_contract':profile})
except ValueError:pass
else:raise AssertionError('ambiguous contract accepted by bootstrap')
quota_packet = {'surface': 'quota_packet', 'schema_version': None, 'interaction_schema_version': 'loopx_interaction_contract_v0'}
for invalid in [None, {}, quota_packet, {'surface':'complete_turn','schema_version':'loopx_turn_envelope_v1'}, {'surface':'unknown'}]:
    try:module['validate_manifest']({**value,'default_contract':invalid})
    except ValueError:pass
    else:raise AssertionError('unqualified contract accepted by bootstrap')
for invalid in ['A'*64,'a'*63,'a'*65,'sha256:'+('a'*64),'a'*63+'g']:
    try:module['validate_manifest']({**value,'sha256':invalid})
    except ValueError:pass
    else:raise AssertionError('invalid digest accepted')
assert not any(name=='loopx' or name.startswith('loopx.') for name in sys.modules)
print('standalone metadata boundary passed')
"""
    result = subprocess.run([sys.executable, "-I", "-c", probe, str(script)],
        cwd=tmp_path, input=json.dumps(descriptor), capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "standalone metadata boundary passed"


@contextmanager
def server(body: bytes):
    state = {"requests": [], "interrupt": False, "offline": False, "ignore_range": False,
             "etag": '"one"', "no_length": False, "wrong_range": False}
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if state.get("redirect"):
                self.send_response(302)
                self.send_header("Location", state["redirect"])
                self.end_headers()
                return
            offset = int(self.headers.get("Range", "bytes=0-")[6:-1])
            state["requests"].append((self.path, self.headers.get("Range"), self.headers.get("If-Range")))
            if state["offline"] or self.path == "/bad":
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if state["ignore_range"]:
                offset = 0
            self.send_response(206 if offset else 200)
            self.send_header("ETag", state["etag"])
            if not state["no_length"]:
                self.send_header("Content-Length", str(len(body) - offset))
            self.send_header("Connection", "close")
            if offset:
                self.send_header("Content-Range", f"bytes {offset + int(state['wrong_range'])}-{len(body) - 1}/{len(body)}")
            self.end_headers()
            if state["interrupt"]:
                state["offline"] = True
                self.wfile.write(body[:len(body) // 2])
                self.wfile.flush()
                self.close_connection = True
            else:
                self.wfile.write(body[offset:])
        def log_message(self, *_args):
            pass
    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{http.server_port}/runtime.tar.gz", state
    finally:
        http.shutdown()
        http.server_close()
        thread.join()


def manifest(body: bytes, url: str):
    return {"schema_version": update.RUNTIME_ARTIFACT_SCHEMA_VERSION, "source_revision": "a" * 40,
        "package_version": "1.2.3", "channel": "main", "size": len(body), "sha256": hashlib.sha256(body).hexdigest(), "urls": [url]}


def test_update_resource_reads_bounded_installer_bytes():
    script = b"#!/usr/bin/env bash\nexit 0\n"
    with server(script) as (url, _state):
        assert update.read_update_bytes(url, timeout=3) == script
    with server(b"x" * (update.MAX_MANIFEST + 1)) as (url, _state):
        with pytest.raises(ValueError, match="exceeds its size limit"):
            update.read_update_bytes(url, timeout=3)


@pytest.mark.parametrize("profile", [None, {}, {"surface": "future"},
    {"surface": "complete_turn", "schema_version": "loopx_turn_envelope_v0",
     "interaction_schema_version": "loopx_interaction_contract_v0"}])
def test_unqualified_default_stops_before_download_or_activation(monkeypatch, profile):
    descriptor = {**manifest(b"runtime", "https://publisher.invalid/runtime"), "default_contract": profile}
    calls = []
    monkeypatch.setattr(update, "download_artifact", lambda *_a, **_kw: calls.append("download"))
    monkeypatch.setattr(update, "run_installer", lambda *_a, **_kw: calls.append("activate"))
    with pytest.raises(ValueError, match="unqualified for public adoption"):
        update.install_artifact(descriptor, env={}, timeout_seconds=10)
    assert calls == []


def test_archive_metadata_accepts_an_omitted_or_current_contract():
    unannotated = manifest(b"runtime", "https://publisher.invalid/runtime")
    assert update.validate_manifest(unannotated) == unannotated
    current = {**unannotated, "default_contract": {
        "surface": "complete_turn", "schema_version": "loopx_turn_envelope_v1",
        "interaction_schema_version": "loopx_interaction_contract_v0",
    }}
    assert update.validate_manifest(current) == current


@pytest.mark.parametrize("ref", ["main", "stable"])
@pytest.mark.parametrize("previous_profile", [False, True])
def test_public_channel_requires_the_publisher_attestation(monkeypatch, ref, previous_profile):
    descriptor = {**manifest(b"runtime", "https://publisher.invalid/runtime"), "channel": ref}
    if previous_profile:
        descriptor[update.QUALIFIED_DEFAULT_CONTRACT_FIELD] = {
            "surface": "quota_packet", "schema_version": None,
            "interaction_schema_version": "loopx_interaction_contract_v0",
        }
    monkeypatch.setattr(update, "read_json", lambda _url: descriptor)
    with pytest.raises(ValueError, match="requires a qualified|unqualified for public adoption"):
        update.resolve_artifact("example/loopx", ref)


@pytest.mark.parametrize("contract_field", ["default_contract", update.QUALIFIED_DEFAULT_CONTRACT_FIELD])
def test_archive_contract_mismatch_stops_before_installer(tmp_path, monkeypatch, contract_field):
    archive = tmp_path / "runtime.tar.gz"
    identity = json.dumps({"source_revision": "a" * 40, "package_version": "1.2.3",
                           "default_contract": {"surface": "complete_turn"}}).encode()
    with tarfile.open(archive, "w:gz") as target:
        for name, content in [("runtime-artifact.json", identity), ("scripts/install-local.sh", b"exit 99\n")]:
            member = tarfile.TarInfo(name)
            member.size = len(content)
            target.addfile(member, io.BytesIO(content))
    descriptor = {**manifest(archive.read_bytes(), "https://publisher.invalid/runtime"),
                  contract_field: dict(update.PUBLIC_DEFAULT_CONTRACT)}
    monkeypatch.setattr(update, "download_artifact", lambda *_a, **_kw: archive)
    calls = []
    monkeypatch.setattr(update, "run_installer", lambda *_a, **_kw: calls.append("activate"))
    with pytest.raises(ValueError, match="default contract disagrees"):
        update.install_artifact(descriptor, env={}, timeout_seconds=10)
    assert calls == []


def test_redirects_cannot_weaken_source_tls():
    from urllib.request import Request
    handler = update.UpdateRedirectHandler()
    with pytest.raises(ValueError, match="preserve TLS"):
        handler.redirect_request(Request("https://publisher.invalid/runtime"), None, 302, "", {}, "http://127.0.0.1/runtime")
    with server(b"{}") as (url, state):
        state["redirect"] = "http://publisher.invalid/runtime"
        with pytest.raises(ValueError, match="metadata unavailable") as caught:
            update.read_json(url)
        assert "require HTTPS" in str(caught.value.__cause__)


def test_pinned_runtime_metadata_is_revision_addressed_in_its_own_release(monkeypatch):
    body = b"runtime"
    descriptor = manifest(body, "https://publisher.invalid/runtime.tar.gz")
    requests = []
    def metadata(url):
        requests.append(url)
        return descriptor
    monkeypatch.setattr(update, "read_json", metadata)
    assert update.resolve_artifact("example/loopx", "a" * 40)["source_revision"] == "a" * 40
    assert requests == ["https://github.com/example/loopx/releases/download/runtime-main-" + "a" * 40 + "/loopx-runtime-" + "a" * 40 + ".json"]


@pytest.mark.parametrize("status", [404, 403, 429, 500])
def test_pinned_metadata_falls_back_only_when_the_new_address_is_missing(monkeypatch, status):
    from urllib.error import HTTPError
    descriptor = manifest(b"runtime", "https://publisher.invalid/runtime.tar.gz")
    calls = []
    def metadata(url):
        calls.append(url)
        if len(calls) == 1:
            try:
                raise HTTPError(url, status, "synthetic response", None, None)
            except HTTPError as cause:
                raise ValueError("Update metadata unavailable") from cause
        return descriptor
    monkeypatch.setattr(update, "read_json", metadata)
    if status == 404:
        assert update.resolve_artifact("example/loopx", "a" * 40) == descriptor
        assert calls[1] == "https://github.com/example/loopx/releases/download/runtime-main/loopx-runtime-" + "a" * 40 + ".json"
    else:
        with pytest.raises(ValueError, match="metadata unavailable"):
            update.resolve_artifact("example/loopx", "a" * 40)
        assert len(calls) == 1


def test_legacy_fallback_still_rejects_another_revision(monkeypatch):
    from urllib.error import HTTPError
    calls = []
    def metadata(url):
        calls.append(url)
        if len(calls) == 1:
            raise ValueError("missing") from HTTPError(url, 404, "missing", None, None)
        return {**manifest(b"runtime", "https://publisher.invalid/runtime.tar.gz"), "source_revision": "b" * 40}
    monkeypatch.setattr(update, "read_json", metadata)
    with pytest.raises(ValueError, match="another revision"):
        update.resolve_artifact("example/loopx", "a" * 40)
    assert len(calls) == 2


@pytest.mark.parametrize("failure", ["invalid", "revision", "transport"])
def test_pinned_metadata_does_not_fallback_from_invalid_or_unverified_sources(monkeypatch, failure):
    descriptor = manifest(b"runtime", "https://publisher.invalid/runtime.tar.gz")
    calls = []
    def metadata(url):
        calls.append(url)
        if failure == "transport":
            raise ValueError("Update metadata unavailable") from OSError("synthetic TLS failure")
        if failure == "invalid":
            return {}
        return {**descriptor, "source_revision": "b" * 40}
    monkeypatch.setattr(update, "read_json", metadata)
    with pytest.raises(ValueError):
        update.resolve_artifact("example/loopx", "a" * 40)
    assert len(calls) == 1


@pytest.mark.parametrize("ref,channel,suffix", [
    ("main", "main", "download/runtime-main/loopx-runtime.json"),
    ("stable", "stable", "latest/download/loopx-runtime.json"),
    ("v1.2.3", "stable", "download/v1.2.3/loopx-runtime.json"),
])
def test_channel_and_product_release_addresses_remain_unchanged(monkeypatch, ref, channel, suffix):
    descriptor = {**manifest(b"runtime", "https://publisher.invalid/runtime.tar.gz"), "channel": channel}
    calls = []
    profile = dict(update.PUBLIC_DEFAULT_CONTRACT)
    published = {**descriptor, update.QUALIFIED_DEFAULT_CONTRACT_FIELD: profile}
    monkeypatch.setattr(update, "read_json", lambda url: calls.append(url) or published)
    assert update.resolve_artifact("example/loopx", ref) == {**descriptor, "default_contract": profile}
    assert calls == ["https://github.com/example/loopx/releases/" + suffix]


@pytest.mark.parametrize("relation", ["ahead", "behind", "diverged"])
def test_direction_uses_relation_without_downloading_first_page_patches(monkeypatch, relation):
    # GitHub includes all changed files on page one only. A later one-commit
    # page still carries the comparison status, including an empty page.
    first = json.dumps({"status": relation, "files": [{"patch": "x" * update.MAX_MANIFEST}]}).encode()
    later = json.dumps({"status": relation, "commits": []}).encode()
    read_json = update.read_json
    with server(first) as (first_url, first_state), server(later) as (later_url, later_state):
        def metadata(url):
            query = parse_qs(urlsplit(url).query)
            return read_json(later_url if query.get("page") == ["2"] and query.get("per_page") == ["1"] else first_url)
        monkeypatch.setattr(update, "read_json", metadata)
        assert update.target_direction("example/loopx", "a" * 40, "b" * 40) == relation
        assert not first_state["requests"]
        assert len(later_state["requests"]) == 1


def test_direction_preserves_unknown_and_identical_without_relaxing_metadata_limit(monkeypatch):
    with server(b"x" * (update.MAX_MANIFEST + 1)) as (url, _state):
        with pytest.raises(ValueError, match="metadata unavailable"):
            update.read_json(url)
    def unavailable(_url):
        raise ValueError("unavailable")
    monkeypatch.setattr(update, "read_json", unavailable)
    assert update.target_direction("example/loopx", "a" * 40, "b" * 40) == "unknown"
    assert update.target_direction("example/loopx", None, "b" * 40) == "unknown"
    assert update.target_direction("example/loopx", "a" * 40, "a" * 40) == "identical"
    monkeypatch.setattr(update, "read_json", lambda _url: {"status": "unrecognized"})
    assert update.target_direction("example/loopx", "a" * 40, "b" * 40) == "unknown"


def _install_stub_gh(tmp_path, monkeypatch, payload_path, *, exit_code: int = 0, record_path=None):
    bin_dir = tmp_path / "stub-bin"
    bin_dir.mkdir(exist_ok=True)
    record_value = str(record_path) if record_path is not None else ""
    body = (
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        f"record = {record_value!r}\n"
        "if record:\n"
        "    pathlib.Path(record).write_text(json.dumps({'argv': sys.argv[1:], 'prompt_disabled': os.environ.get('GH_PROMPT_DISABLED')}), encoding='utf-8')\n"
        f"sys.stdout.buffer.write(pathlib.Path({str(payload_path)!r}).read_bytes())\n"
        "sys.stdout.buffer.flush()\n"
        f"raise SystemExit({exit_code})\n"
    )
    if os.name == "nt":
        script = bin_dir / "gh_stub.py"
        script.write_text(body, encoding="utf-8")
        wrapper = bin_dir / "gh.cmd"
        wrapper.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        script = bin_dir / "gh"
        script.write_text(body, encoding="utf-8")
        script.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    return script


@pytest.mark.parametrize("cause_kind", ["http_403", "http_429", "http_503", "os_error"])
def test_direction_falls_back_to_gh_api_on_rate_limit_or_transport_failure(tmp_path, monkeypatch, cause_kind):
    from urllib.error import HTTPError

    def fail_anonymous(url):
        if cause_kind.startswith("http_"):
            code = int(cause_kind.split("_")[1])
            raise ValueError("Update metadata unavailable") from HTTPError(url, code, "rate limited", None, None)
        raise ValueError("Update metadata unavailable") from OSError("temporary transport error")

    payload = tmp_path / "gh-payload.bin"
    payload.write_bytes(b'{"status":"ahead"}')
    record = tmp_path / "gh-record.json"
    _install_stub_gh(tmp_path, monkeypatch, payload, record_path=record)
    monkeypatch.setattr(update, "read_json", fail_anonymous)
    assert update.target_direction("example/loopx", "a" * 40, "b" * 40) == "ahead"
    recorded = json.loads(record.read_text(encoding="utf-8"))
    assert recorded["argv"] == [
        "api",
        "--hostname", "github.com",
        "--method", "GET",
        "--header", "Accept: application/vnd.github+json",
        f"repos/example/loopx/compare/{'a' * 40}...{'b' * 40}?per_page=1&page=2",
    ]
    assert recorded["prompt_disabled"] == "1"


def test_direction_does_not_retry_gh_on_non_retryable_or_authoritative_results(monkeypatch):
    from urllib.error import HTTPError

    gh_calls = []

    def fail_if_gh(*args, **kwargs):
        gh_calls.append((args, kwargs))
        raise AssertionError("gh api fallback must not run for this case")

    monkeypatch.setattr(update.subprocess, "Popen", fail_if_gh)

    # Authoritative non-forward answers never retry under another account.
    for relation in ("behind", "diverged"):
        monkeypatch.setattr(update, "read_json", lambda _url, rel=relation: {"status": rel})
        assert update.target_direction("example/loopx", "a" * 40, "b" * 40) == relation

    # Unhashable/non-string status never raises TypeError.
    monkeypatch.setattr(update, "read_json", lambda _url: {"status": ["ahead"]})
    assert update.target_direction("example/loopx", "a" * 40, "b" * 40) == "unknown"

    # HTTP 404 and size-limit rejections do not bypass via gh.
    def not_found(url):
        raise ValueError("Update metadata unavailable") from HTTPError(url, 404, "not found", None, None)

    monkeypatch.setattr(update, "read_json", not_found)
    assert update.target_direction("example/loopx", "a" * 40, "b" * 40) == "unknown"

    def oversized(_url):
        raise ValueError("Update metadata unavailable") from ValueError("Update resource exceeds its size limit")

    monkeypatch.setattr(update, "read_json", oversized)
    assert update.target_direction("example/loopx", "a" * 40, "b" * 40) == "unknown"

    # Malformed repo/revisions never touch network or subprocesses.
    monkeypatch.setattr(update, "read_json", lambda _url: (_ for _ in ()).throw(AssertionError("no network")))
    assert update.target_direction("../bad", "a" * 40, "b" * 40) == "unknown"
    assert update.target_direction("example/loopx", "a" * 40, "short") == "unknown"
    assert not gh_calls


def test_direction_gh_fallback_enforces_raw_byte_limit_strict_utf8_and_string_status(tmp_path, monkeypatch):
    from urllib.error import HTTPError
    from loopx.cli_commands import update_source
    from loopx.self_update import build_update_plan
    from test_self_update_runtime_activation import doctor_payload

    def rate_limited(url):
        raise ValueError("Update metadata unavailable") from HTTPError(url, 403, "rate limited", None, None)

    monkeypatch.setattr(update, "read_json", rate_limited)
    monkeypatch.setattr(update_source, "resolve_artifact", lambda *_: {"source_revision": "2" * 40, "package_version": "2.4.3"})

    prefix = b'{"status":"ahead"}'
    payload = tmp_path / "payload.bin"

    # Exactly MAX_MANIFEST bytes (including CRLF) is accepted.
    exact = prefix + b" " * (update.MAX_MANIFEST - len(prefix) - 2) + b"\r\n"
    assert len(exact) == update.MAX_MANIFEST
    payload.write_bytes(exact)
    _install_stub_gh(tmp_path, monkeypatch, payload)
    assert update.target_direction("example/loopx", "1" * 40, "2" * 40) == "ahead"
    ok_plan = build_update_plan(action="apply", doctor_payload=doctor_payload(installed_commit="1" * 40), resolve_remote=True)
    assert ok_plan["plan"]["apply_supported"] is True

    # One byte over MAX_MANIFEST with trailing CRLF must be rejected before newline folding.
    over_crlf = prefix + b" " * (update.MAX_MANIFEST - len(prefix) - 1) + b"\r\n"
    assert len(over_crlf) == update.MAX_MANIFEST + 1
    payload.write_bytes(over_crlf)
    assert update.target_direction("example/loopx", "1" * 40, "2" * 40) == "unknown"
    blocked_plan = build_update_plan(action="apply", doctor_payload=doctor_payload(installed_commit="1" * 40), resolve_remote=True)
    assert blocked_plan["plan"]["apply_supported"] is False

    # Invalid UTF-8 bytes must fail closed instead of being replaced into valid JSON.
    payload.write_bytes(b'{"status":"ahead","note":"\xff"}')
    assert update.target_direction("example/loopx", "1" * 40, "2" * 40) == "unknown"

    # Non-string / unhashable status must return unknown without raising TypeError.
    payload.write_bytes(b'{"status":["ahead"]}')
    assert update.target_direction("example/loopx", "1" * 40, "2" * 40) == "unknown"

    # Non-zero exit code and missing gh executable fail closed.
    payload.write_bytes(b'{"status":"ahead"}')
    _install_stub_gh(tmp_path, monkeypatch, payload, exit_code=1)
    assert update.target_direction("example/loopx", "1" * 40, "2" * 40) == "unknown"

    monkeypatch.setattr(update.subprocess, "Popen", lambda *_a, **_kw: (_ for _ in ()).throw(FileNotFoundError("gh")))
    assert update.target_direction("example/loopx", "1" * 40, "2" * 40) == "unknown"


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group teardown test")
def test_direction_gh_fallback_timeout_bounds_read_and_terminates_inherited_stdout_child(tmp_path, monkeypatch):
    import signal
    import time
    from urllib.error import HTTPError
    from loopx.cli_commands import update_source
    from loopx.self_update import build_update_plan
    from test_self_update_runtime_activation import doctor_payload

    def rate_limited(url):
        raise ValueError("Update metadata unavailable") from HTTPError(url, 403, "rate limited", None, None)

    monkeypatch.setattr(update, "read_json", rate_limited)
    monkeypatch.setattr(update_source, "resolve_artifact", lambda *_: {"source_revision": "2" * 40, "package_version": "2.4.3"})
    monkeypatch.setattr(update, "_GH_COMPARE_TIMEOUT_SECONDS", 1.0)

    child_pid_file = tmp_path / "child.pid"
    bin_dir = tmp_path / "stub-launcher"
    bin_dir.mkdir()
    launcher = bin_dir / "gh"
    # Simulate a shell wrapper that spawns a child inheriting stdout and waits
    # for it, rather than replacing itself with exec.
    launcher.write_text(
        "\n".join([
            "#!/usr/bin/env sh",
            "sleep 15 &",
            "child_pid=$!",
            f"printf '%s' \"$child_pid\" > \"{child_pid_file}\"",
            "wait \"$child_pid\"",
            "exit $?",
        ]) + "\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))

    started = time.monotonic()
    plan = build_update_plan(
        action="apply",
        doctor_payload=doctor_payload(installed_commit="1" * 40),
        resolve_remote=True,
    )
    elapsed = time.monotonic() - started

    assert child_pid_file.is_file(), f"launcher was not invoked; plan={plan}"
    child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
    try:
        assert elapsed < 3.5, f"expected bounded timeout near 1.0s, took {elapsed:.2f}s"
        assert plan["source"]["direction"] == "unknown"
        assert plan["plan"]["apply_supported"] is False
        # Wait briefly for kernel reaping, then verify the inherited-stdout child exited.
        deadline = time.monotonic() + 2.0
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        assert alive is False, f"inherited-stdout child pid {child_pid} still alive after timeout"
    finally:
        try:
            os.kill(child_pid, signal.SIGKILL)
        except OSError:
            pass


@pytest.mark.skipif(os.name == "nt", reason="POSIX detached-session stdout retention test")
def test_direction_gh_fallback_timeout_does_not_block_on_detached_session_stdout(tmp_path, monkeypatch):
    import signal
    import time
    from urllib.error import HTTPError
    from loopx.cli_commands import update_source
    from loopx.self_update import build_update_plan
    from test_self_update_runtime_activation import doctor_payload

    def rate_limited(url):
        raise ValueError("Update metadata unavailable") from HTTPError(url, 403, "rate limited", None, None)

    monkeypatch.setattr(update, "read_json", rate_limited)
    monkeypatch.setattr(update_source, "resolve_artifact", lambda *_: {"source_revision": "2" * 40, "package_version": "2.4.3"})
    monkeypatch.setattr(update, "_GH_COMPARE_TIMEOUT_SECONDS", 1.0)

    child_pid_file = tmp_path / "detached-child.pid"
    bin_dir = tmp_path / "stub-detached-launcher"
    bin_dir.mkdir()
    launcher = bin_dir / "gh"
    # Spawn a grandchild in its own session (start_new_session=True) that inherits
    # stdout and stays alive well past the timeout, verifying cleanup does not block
    # in BufferedReader.close() while the detached writer still holds the pipe.
    launcher.write_text(
        "\n".join([
            f"#!{sys.executable}",
            "import pathlib, subprocess, sys",
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'], start_new_session=True)",
            f"pathlib.Path({str(child_pid_file)!r}).write_text(str(child.pid), encoding='utf-8')",
            "child.wait()",
        ]) + "\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))

    started = time.monotonic()
    plan = build_update_plan(
        action="apply",
        doctor_payload=doctor_payload(installed_commit="1" * 40),
        resolve_remote=True,
    )
    elapsed = time.monotonic() - started

    assert child_pid_file.is_file(), f"detached launcher was not invoked; plan={plan}"
    detached_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
    try:
        # Confirm the detached child is STILL holding stdout when build_update_plan returned.
        os.kill(detached_pid, 0)
        assert elapsed < 3.5, f"expected bounded timeout near 1.0s even with detached child, took {elapsed:.2f}s"
        assert plan["source"]["direction"] == "unknown"
        assert plan["plan"]["apply_supported"] is False
    finally:
        try:
            os.kill(detached_pid, signal.SIGKILL)
        except OSError:
            pass


def test_read_json_uses_github_vendor_accept_header_for_api_github(monkeypatch):
    seen = []

    def fake_read(url, *, timeout=10, accept="*/*"):
        seen.append((url, accept))
        return b'{"ok": true}'

    monkeypatch.setattr(update, "read_update_bytes", fake_read)
    assert update.read_json("https://api.github.com/repos/example/loopx/compare/a...b") == {"ok": True}
    assert update.read_json("https://github.com/example/loopx/releases/latest/download/loopx-runtime.json") == {"ok": True}
    assert seen == [
        ("https://api.github.com/repos/example/loopx/compare/a...b", "application/vnd.github+json"),
        ("https://github.com/example/loopx/releases/latest/download/loopx-runtime.json", "application/json"),
    ]


@pytest.mark.parametrize("ignore_range,new_etag,wrong_range", [(False, False, False), (True, False, False), (False, True, False), (False, False, True)])
def test_cross_invocation_resume_validates_origin_range_and_etag(tmp_path, ignore_range, new_etag, wrong_range):
    body = os.urandom(192 * 1024)
    with server(body) as (url, state):
        descriptor = manifest(body, url)
        state["interrupt"] = True
        with pytest.raises(ValueError, match="download failed"):
            update.download_artifact(descriptor, cache=tmp_path)
        partial = next(tmp_path.glob("*.partial"))
        assert partial.stat().st_size == len(body) // 2
        state.update(offline=False, interrupt=False, ignore_range=ignore_range, wrong_range=wrong_range)
        if new_etag:
            state["etag"] = '"two"'
        boundary = len(state["requests"])
        result = update.download_artifact(descriptor, cache=tmp_path)
        assert result.read_bytes() == body
        assert state["requests"][boundary][1:] == (f"bytes={len(body) // 2}-", '"one"')
        if new_etag or wrong_range:
            assert state["requests"][boundary + 1][1] is None
        requests = len(state["requests"])
        state["offline"] = True
        assert update.download_artifact(descriptor, cache=tmp_path) == result
        assert len(state["requests"]) == requests  # Qualified cache is network-free.
        result.write_bytes(b"corrupt")
        with pytest.raises(ValueError):
            update.download_artifact(descriptor, cache=tmp_path)
        assert not result.exists()  # A damaged cache is never returned.


def test_unknown_http_length_has_real_byte_progress_and_expected_manifest_size(tmp_path):
    body = os.urandom(128 * 1024)
    with server(body) as (url, state):
        state["no_length"] = True
        events = []
        result = update.download_artifact(manifest(body, url), cache=tmp_path, progress=events.append)
        assert result.read_bytes() == body
        assert events[-1]["received"] == events[-1]["total"] == len(body)


def test_mirror_serves_only_the_identical_hash_and_bad_bytes_never_install(tmp_path):
    body = os.urandom(8192)
    with server(body) as (url, state):
        descriptor = manifest(body, url)
        descriptor["urls"].insert(0, url.replace("/runtime.tar.gz", "/bad"))
        result = update.download_artifact(descriptor, cache=tmp_path)
        assert result.read_bytes() == body
        assert [entry[0] for entry in state["requests"]] == ["/bad", "/runtime.tar.gz"]
        descriptor["sha256"] = "0" * 64
        with pytest.raises(ValueError, match="integrity_mismatch"):
            update.download_artifact(descriptor, cache=tmp_path)
        assert len(list(tmp_path.glob("*.tar.gz"))) == 1


@pytest.mark.parametrize("url", ["http://example.com/update", "https://user:secret@example.com/update", "file:///tmp/archive"])
def test_update_source_policy_has_no_tls_or_credential_fallback(url):
    with pytest.raises(ValueError):
        update.validate_manifest(manifest(b"bytes", url))


@pytest.mark.parametrize("name,link", [("../escape", False), ("/escape", False), ("C:/escape", False), ("safe/link", True)])
def test_unsafe_archive_is_rejected_before_extraction(tmp_path, name, link):
    archive = tmp_path / "bad.tar.gz"
    with tarfile.open(archive, "w:gz") as output:
        member = tarfile.TarInfo(name)
        member.size = 1
        if link:
            member.type, member.linkname = tarfile.SYMTYPE, "../../escape"
        output.addfile(member, None if link else io.BytesIO(b"x"))
    destination = tmp_path / "extracted"
    destination.mkdir()
    with pytest.raises(ValueError, match="unsafe entry"):
        update.extract_artifact(archive, destination)
    assert not list(destination.iterdir())


def test_resolution_pins_exact_artifact_and_never_falls_back_to_codeload(monkeypatch):
    descriptor = manifest(b"bytes", "https://example.com/runtime.tar.gz")
    descriptor[update.QUALIFIED_DEFAULT_CONTRACT_FIELD] = dict(update.PUBLIC_DEFAULT_CONTRACT)
    calls = []
    monkeypatch.setattr(update, "read_json", lambda url: calls.append(url) or descriptor)
    assert update.resolve_artifact("loopx-project/loopx", "main")["source_revision"] == "a" * 40
    assert "/runtime-main/" in calls[0]
    with pytest.raises(ValueError, match="another revision"):
        update.resolve_artifact("loopx-project/loopx", "b" * 40)
    with pytest.raises(ValueError, match="explicitly use --source"):
        update.resolve_artifact("loopx-project/loopx", "developer-branch")


def test_real_installer_streams_only_explicit_events_and_bounds_diagnostics(tmp_path):
    import sys
    events = []
    script = tmp_path / "installer.py"
    script.write_text("import sys\nprint('private output'*3000)\nprint('LOOPX_UPDATE_EVENT {\"stage\":\"activate\"}',file=sys.stderr)\n")
    result = update.run_installer([sys.executable, str(script)], env=dict(os.environ), timeout=5, progress=events.append)
    assert result.returncode == 0
    assert events == [{"stage": "activate"}]
    assert len(result.stdout) <= 16384


def test_bootstrap_inherits_snapshot_choice_without_taking_over_a_package_owner(tmp_path, monkeypatch):
    import subprocess
    import sys
    binary = tmp_path / "bin"
    scripts = tmp_path / "release/scripts"
    scripts.mkdir(parents=True)
    binary.mkdir()
    (scripts / "loopx").touch()
    entry = binary / "loopx"
    entry.symlink_to(scripts / "loopx")
    (scripts.parent / "release.json").write_text(json.dumps({"source": {
        "repo": "example/fork", "ref": "main", "git_commit": "a" * 40}}))
    monkeypatch.setenv("LOOPX_BIN_DIR", str(binary))
    monkeypatch.setenv("LOOPX_UPDATE_REF_EXPLICIT", "0")
    monkeypatch.setenv("LOOPX_UPDATE_REPO_EXPLICIT", "0")
    monkeypatch.setattr(sys, "argv", ["update-artifact.py"])
    selected = []
    monkeypatch.setattr(update, "resolve_artifact", lambda repo, ref: selected.append((repo, ref)) or manifest(b"x", "https://example.com/runtime"))
    monkeypatch.setattr(update, "install_artifact", lambda *_a, **_kw: (subprocess.CompletedProcess([], 0, "", ""), {}))
    assert update.main() == 0
    assert selected == [("example/fork", "main")]
    entry.unlink()
    entry.touch()  # pip/another installer owns a regular console entry.
    assert update.main() == 1
    assert len(selected) == 1
