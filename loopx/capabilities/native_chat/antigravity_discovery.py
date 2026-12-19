"""Antigravity endpoint discovery, HTTP loopback RPC, and model/quota helpers."""

from __future__ import annotations

from datetime import datetime
from email.message import Message
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Callable, IO, Mapping, Protocol, Sequence, TypeAlias, TypeGuard
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from ...hosts.errors import CodexChatAgentError
from .antigravity_contracts import (
    AntigravityEndpointDict,
    AntigravityModelOptionDict,
    AntigravityRpcResponseDict,
    IndexedStep,
    JsonDict,
    JsonMap,
    JsonSeq,
    as_endpoint_dict,
    as_rpc_response,
)

EventSink: TypeAlias = Callable[[str, JsonDict], None]


class RpcPostFn(Protocol):
    def __call__(
        self,
        base_url: str,
        csrf_token: str,
        method: str,
        payload: JsonMap,
        *,
        timeout: float = 15.0,
    ) -> AntigravityRpcResponseDict: ...


class DiscoverFn(Protocol):
    def __call__(
        self,
        env: Mapping[str, str] | None = None,
        *,
        deadline: float | None = None,
        include_model_config: bool = False,
    ) -> AntigravityEndpointDict | None: ...


class CommandRunner(Protocol):
    def __call__(self, cmd: list[str], *, timeout: float) -> str: ...


ANTIGRAVITY_DEFAULT_MODEL = "gemini-4-argon-high"
ANTIGRAVITY_DEFAULT_REASONING_EFFORT = "high"

_ANTIGRAVITY_GEMINI_MODEL_SPECS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("argon", (("high", "MODEL_PLACEHOLDER_M417"), ("medium", "MODEL_PLACEHOLDER_M418"), ("low", "MODEL_PLACEHOLDER_M419"))),
    ("carbon", (("high", "MODEL_PLACEHOLDER_M427"), ("medium", "MODEL_PLACEHOLDER_M437"), ("low", "MODEL_PLACEHOLDER_M438"))),
    ("neon", (("xhigh", "MODEL_PLACEHOLDER_M535"), ("high", "MODEL_PLACEHOLDER_M532"), ("medium", "MODEL_PLACEHOLDER_M533"), ("low", "MODEL_PLACEHOLDER_M534"))),
    ("hydrogen", (("xhigh", "MODEL_PLACEHOLDER_M528"), ("high", "MODEL_PLACEHOLDER_M525"), ("medium", "MODEL_PLACEHOLDER_M526"), ("low", "MODEL_PLACEHOLDER_M527"))),
)
_ANTIGRAVITY_CLAUDE_MODEL_SPECS: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "claude-sonnet-5-5",
        "Claude Sonnet 5.5",
        (("high", "MODEL_PLACEHOLDER_M405"), ("medium", "MODEL_PLACEHOLDER_M404"), ("low", "MODEL_PLACEHOLDER_M403")),
    ),
    (
        "claude-opus-5-5",
        "Claude Opus 5.5",
        (("high", "MODEL_PLACEHOLDER_M402"), ("medium", "MODEL_PLACEHOLDER_M401"), ("low", "MODEL_PLACEHOLDER_M400")),
    ),
)
ANTIGRAVITY_MODEL_PLACEHOLDERS: dict[str, str] = {
    **{
        f"gemini-4-{family}-{effort}": placeholder
        for family, efforts in _ANTIGRAVITY_GEMINI_MODEL_SPECS
        for effort, placeholder in efforts
    },
    **{
        f"{family_prefix}-{effort}": placeholder
        for family_prefix, _, efforts in _ANTIGRAVITY_CLAUDE_MODEL_SPECS
        for effort, placeholder in efforts
    },
}
ANTIGRAVITY_PLACEHOLDER_MODELS: dict[str, str] = {
    placeholder: model_id for model_id, placeholder in ANTIGRAVITY_MODEL_PLACEHOLDERS.items()
}
ANTIGRAVITY_MODEL_OPTIONS: tuple[AntigravityModelOptionDict, ...] = (
    *tuple(
        AntigravityModelOptionDict(
            id=f"gemini-4-{family}-{effort}",
            display_name=f"Gemini 4 {family.title()} ({'XHigh' if effort == 'xhigh' else effort.title()})",
            is_default=family == "argon" and effort == "high",
            default_reasoning_effort=effort,
            supported_reasoning_efforts=[{"reasoning_effort": effort}],
        )
        for family, efforts in _ANTIGRAVITY_GEMINI_MODEL_SPECS
        for effort, _ in efforts
    ),
    *tuple(
        AntigravityModelOptionDict(
            id=f"{family_prefix}-{effort}",
            display_name=f"{display_prefix} ({effort.title()})",
            is_default=False,
            default_reasoning_effort=effort,
            supported_reasoning_efforts=[{"reasoning_effort": effort}],
        )
        for family_prefix, display_prefix, efforts in _ANTIGRAVITY_CLAUDE_MODEL_SPECS
        for effort, _ in efforts
    ),
)


def _is_dict(value: object) -> TypeGuard[JsonDict]:
    return isinstance(value, dict)


def _is_strict_int(value: object) -> TypeGuard[int]:
    return type(value) is int


def _is_real_number(value: object) -> TypeGuard[int | float]:
    return type(value) in (int, float)


def _as_int(value: object) -> int:
    if not value:
        return 0
    if isinstance(value, (int, float, str)):
        return int(value)
    raise TypeError("expected integer")


def _opt_dict(value: object) -> JsonDict:
    if not value:
        return {}
    if _is_dict(value):
        return value
    raise TypeError("expected JSON object")


def _subdict(mapping: JsonMap, key: str) -> JsonDict:
    return _opt_dict(mapping.get(key))


class _LocalRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> urllib.request.Request | None:
        # A local endpoint's CSRF token must never follow an HTTP redirect.
        return None


_NO_PROXY_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    _LocalRedirectHandler(),
)


def _local_url(value: str) -> str:
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    try:
        loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if (
        parsed.scheme != "http"
        or not loopback
        or not parsed.port
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ValueError("Antigravity requires an HTTP loopback endpoint with a port")
    return value.rstrip("/")


def _rpc_post(
    base_url: str,
    csrf_token: str,
    method: str,
    payload: JsonMap,
    *,
    timeout: float = 15.0,
) -> AntigravityRpcResponseDict:
    url = f"{_local_url(base_url)}/exa.language_server_pb.LanguageServerService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(dict(payload)).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-codeium-csrf-token": csrf_token,
        },
        method="POST",
    )
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data: object = json.loads(raw) if raw.strip() else {}
            return as_rpc_response(data if _is_dict(data) else {})
    except urllib.error.HTTPError as exc:
        raise CodexChatAgentError(
            f"Antigravity LanguageServerService/{method} failed with HTTP {exc.code}",
            gate=None,
            error_code="antigravity_rpc_error",
        ) from exc
    except Exception as exc:
        raise CodexChatAgentError(
            f"Antigravity LanguageServerService/{method} transport failed ({type(exc).__name__})",
            gate=None,
            error_code="antigravity_transport_error",
        ) from exc


def _index_step_batch(
    steps: JsonSeq,
    requested_start: int,
    total: int,
) -> tuple[int, list[IndexedStep], int]:
    """Decode absolute step indices for one LS trajectory step page."""
    if requested_start < 0 or total < requested_start:
        raise ValueError("Antigravity trajectory coverage is incomplete")
    bases: set[int] = set()
    validated: list[JsonDict] = []
    for offset, step in enumerate(steps):
        if not _is_dict(step):
            raise ValueError("Antigravity returned an invalid trajectory step")
        metadata = step.get("metadata")
        if metadata is not None and not _is_dict(metadata):
            raise ValueError("Antigravity returned invalid trajectory step metadata")
        source = metadata.get("sourceTrajectoryStepInfo") if metadata else None
        if source is not None and not _is_dict(source):
            raise ValueError("Antigravity returned invalid trajectory step source metadata")
        index = source.get("stepIndex") if source else None
        if index is not None:
            if not _is_strict_int(index) or index < 0:
                raise ValueError("Antigravity returned an invalid trajectory index")
            bases.add(index - offset)
        validated.append(step)
    if not validated and requested_start < total:
        raise ValueError("Antigravity trajectory coverage is incomplete")
    if len(bases) == 1:
        base = bases.pop()
    elif not bases and len(validated) == total - requested_start:
        base = requested_start  # Older servers honor the requested range without metadata.
    elif not bases and len(validated) == total:
        base = 0
    else:
        raise ValueError("Antigravity trajectory coverage is unknown")
    if base < 0:
        raise ValueError("Antigravity trajectory coverage is incomplete")
    indexed = [(base + offset, step) for offset, step in enumerate(validated)]
    return base, indexed, base + len(validated)


def _observed_turn_steps(
    steps: JsonSeq,
    start: int,
    total: int,
) -> tuple[list[IndexedStep], int]:
    """Read absolute native indices; some LS versions ignore range arguments."""
    _, indexed, covered = _index_step_batch(steps, start, total)
    current = [(index, step) for index, step in indexed if start <= index < total]
    if [index for index, _ in current] != list(range(start, total)):
        raise ValueError("Antigravity trajectory coverage is incomplete")
    return current, covered


def _read_trajectory_steps(
    fetch_page: Callable[[int, int], object],
    *,
    start: int,
    total: int,
) -> tuple[list[IndexedStep], int] | None:
    """Fetch complete trajectory coverage across stepOffset-bounded LS pages."""
    if start < 0 or total < start:
        raise ValueError("Antigravity trajectory coverage is incomplete")
    if start == total:
        raw = fetch_page(start, total)
        if raw is None:
            return None
        if not isinstance(raw, list):
            raise ValueError("Antigravity returned no trajectory coverage")
        return _observed_turn_steps(raw, start, total)
    cursor = start
    collected: list[IndexedStep] = []
    max_covered = total
    while cursor < total:
        raw = fetch_page(cursor, total)
        if raw is None:
            return None
        if not isinstance(raw, list):
            raise ValueError("Antigravity returned no trajectory coverage")
        base, indexed, batch_end = _index_step_batch(raw, cursor, total)
        if base > cursor or batch_end <= cursor:
            raise ValueError("Antigravity trajectory coverage is incomplete")
        collected.extend((index, step) for index, step in indexed if cursor <= index < total)
        max_covered = max(max_covered, batch_end)
        cursor = min(batch_end, total)
    if [index for index, _ in collected] != list(range(start, total)):
        raise ValueError("Antigravity trajectory coverage is incomplete")
    return collected, max_covered


def _daemon_discovery_candidates(
    daemon_pids: Mapping[int, str],
    source_env: Mapping[str, str],
) -> list[tuple[int, int, str]]:
    """Read verified standalone LS hub/daemon metadata files for live PIDs."""
    raw_home = str(source_env.get("HOME") or "").strip()
    home = Path(raw_home).expanduser() if raw_home else Path.home()
    files: list[tuple[float, str, Path]] = []
    for app_dir in dict.fromkeys(daemon_pids.values()):
        if app_dir in {".", ".."} or not re.fullmatch(r"[A-Za-z0-9._-]+", app_dir):
            continue
        daemon_dir = home / ".gemini" / app_dir / "daemon"
        if daemon_dir.is_symlink() or not daemon_dir.is_dir():
            continue
        for pat in ("hub_*.json", "ls_*.json"):
            for file_path in daemon_dir.glob(pat):
                try:
                    if not file_path.is_symlink() and file_path.is_file():
                        files.append((file_path.stat().st_mtime, app_dir, file_path))
                except OSError:
                    continue
    seen: set[tuple[int, int]] = set()
    resolved: list[tuple[int, int, str]] = []
    for _, app_dir, file_path in sorted(files, key=lambda item: item[0], reverse=True):
        try:
            data: object = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not _is_dict(data):
            continue
        pid, port, token = data.get("pid"), data.get("httpPort"), data.get("csrfToken")
        if (
            not _is_strict_int(pid)
            or daemon_pids.get(pid) != app_dir
            or not _is_strict_int(port)
            or not (1 <= port <= 65535)
            or not isinstance(token, str)
            or not token.strip()
            or (pid, port) in seen
        ):
            continue
        seen.add((pid, port))
        resolved.append((pid, port, token.strip()))
    return resolved


def _probe_model_config(
    url: str,
    token: str,
    *,
    pid: int | None,
    source: str,
    timeout: float,
    include_model_config: bool,
    rpc_post_fn: RpcPostFn = _rpc_post,
) -> AntigravityEndpointDict:
    model_data = rpc_post_fn(url, token, "GetCascadeModelConfigData", {}, timeout=timeout)
    return as_endpoint_dict({
        "url": url,
        "csrf_token": token,
        "pid": pid,
        "source": source,
        **({"model_config_data": model_data} if include_model_config else {}),
    })


def _cascade_summary_entry(resp: object, cascade_id: str) -> JsonDict | None:
    summaries = resp.get("trajectorySummaries") if _is_dict(resp) else None
    entry = summaries.get(cascade_id) if _is_dict(summaries) else None
    return entry if _is_dict(entry) else None


def _probe_cascade_status(
    url: str,
    csrf_token: str,
    cascade_id: str,
    *,
    timeout: float,
    fallback_timeout: float,
    confirm_status: str | None = None,
    rpc_post_fn: RpcPostFn = _rpc_post,
) -> str | None:
    """Read one cascade status string via summary lookup with trajectory confirmation/fallback."""
    try:
        resp = rpc_post_fn(url, csrf_token, "GetAllCascadeTrajectories", {}, timeout=timeout)
        entry = _cascade_summary_entry(resp, cascade_id)
        if entry is not None:
            raw = entry.get("status")
            status = raw if isinstance(raw, str) else ""
            if confirm_status is None or status != confirm_status:
                return status
    except CodexChatAgentError as exc:
        if exc.error_code != "antigravity_rpc_error":
            return None
    try:
        traj = rpc_post_fn(
            url,
            csrf_token,
            "GetCascadeTrajectory",
            {"cascadeId": cascade_id},
            timeout=fallback_timeout,
        )
    except CodexChatAgentError:
        return None
    if not _is_dict(traj):
        return None
    raw = traj.get("status")
    return raw if isinstance(raw, str) else ""


def probe_cascade_idle(
    url: str,
    csrf_token: str,
    cascade_id: str,
    *,
    timeout: float = 2.5,
    rpc_post_fn: RpcPostFn = _rpc_post,
) -> bool:
    """Return whether `cascade_id` is idle using summary polling with trajectory fallback."""
    return (
        _probe_cascade_status(
            url,
            csrf_token,
            cascade_id,
            timeout=timeout,
            fallback_timeout=max(timeout, 5.0),
            rpc_post_fn=rpc_post_fn,
        )
        == "CASCADE_RUN_STATUS_IDLE"
    )


def probe_cascade_running(
    cascade_id: str,
    *,
    timeout: float = 1.5,
    discover_fn: DiscoverFn | None = None,
    rpc_post_fn: RpcPostFn = _rpc_post,
) -> bool:
    """Return True only when the discovered Antigravity cascade explicitly reports RUNNING."""
    target = str(cascade_id or "").strip()
    if not target:
        return False
    discover = discover_fn or discover_antigravity_language_server
    found = discover(deadline=time.monotonic() + timeout)
    if found is None:
        return False
    return (
        _probe_cascade_status(
            str(found["url"]),
            str(found["csrf_token"]),
            target,
            timeout=timeout,
            fallback_timeout=timeout,
            confirm_status="CASCADE_RUN_STATUS_RUNNING",
            rpc_post_fn=rpc_post_fn,
        )
        == "CASCADE_RUN_STATUS_RUNNING"
    )


def _default_run_command(cmd: list[str], *, timeout: float) -> str:
    return str(
        subprocess.check_output(
            cmd,
            text=True,
            encoding="utf-8",
            errors="replace",
            stderr=subprocess.DEVNULL,
            timeout=timeout,
        )
    )


def _default_uid() -> int | None:
    uid = os.getuid() if hasattr(os, "getuid") else None
    return uid if isinstance(uid, int) else None


def discover_antigravity_language_server(
    env: Mapping[str, str] | None = None,
    *,
    deadline: float | None = None,
    include_model_config: bool = False,
    rpc_post_fn: RpcPostFn = _rpc_post,
    run_command_fn: CommandRunner = _default_run_command,
    getuid_fn: Callable[[], int | None] = _default_uid,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> AntigravityEndpointDict | None:
    """Discover a running local endpoint without reusing an availability verdict.

    Readiness can bound the whole observation, including process listing. An
    execution caller without that deadline retains the existing phase limits.
    """
    source_env = os.environ if env is None else env
    explicit_token = str(source_env.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    explicit_ls_url = str(source_env.get("ANTIGRAVITY_LS_URL") or "").strip()
    inherited_ls_address = str(
        (source_env.get("ANTIGRAVITY_LS_ADDRESS") if explicit_token else "") or ""
    ).strip()
    raw_url = explicit_ls_url or inherited_ls_address
    explicit_url = f"http://{raw_url}" if raw_url and "://" not in raw_url else raw_url
    if explicit_url or explicit_token:
        if not explicit_url or not explicit_token:
            return None
        try:
            explicit_url = _local_url(explicit_url)
        except ValueError:
            return None
        timeout = 2.5 if deadline is None else min(2.5, deadline - monotonic_fn())
        if timeout <= 0:
            return None
        try:
            return _probe_model_config(
                explicit_url.rstrip("/"),
                explicit_token,
                pid=None,
                source="environment",
                timeout=timeout,
                include_model_config=include_model_config,
                rpc_post_fn=rpc_post_fn,
            )
        except CodexChatAgentError:
            # Explicit ANTIGRAVITY_LS_URL pins fail closed; inherited session
            # ANTIGRAVITY_LS_ADDRESS goes stale when Antigravity restarts while
            # a detached LoopX server stays alive, so fall back to live discovery.
            if explicit_ls_url:
                return None

    process_timeout = 3.0 if deadline is None else min(3.0, deadline - monotonic_fn())
    if process_timeout <= 0:
        return None
    try:
        uid = getuid_fn()
        if uid is None:
            return None
        ps_out = run_command_fn(
            ["ps", "-u", str(uid), "-o", "pid=,command="],
            timeout=process_timeout,
        )
    except Exception:
        return None

    candidates: list[tuple[int, str]] = []
    daemon_pids: dict[int, str] = {}
    for line in ps_out.splitlines():
        if "language_server" not in line or "antigravity" not in line.lower():
            continue
        match = re.match(r"^\s*(\d+)\s+(.*)$", line)
        if not match:
            continue
        pid, cmd = int(match.group(1)), match.group(2)
        token_match = re.search(r"--csrf_token(?:=|\s+)([A-Za-z0-9._-]+)", cmd)
        if token_match:
            candidates.append((pid, token_match.group(1)))
            continue
        dir_match = re.search(r"--app_data_dir(?:=|\s+)([A-Za-z0-9._-]+)", cmd)
        daemon_pids[pid] = dir_match.group(1) if dir_match else "antigravity"

    discovery_deadline = monotonic_fn() + 4.0
    deadline = min(discovery_deadline, deadline) if deadline is not None else discovery_deadline
    for pid, token in candidates:
        if monotonic_fn() >= deadline:
            break
        try:
            lsof_out = run_command_fn(
                ["lsof", "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN"],
                timeout=max(0.1, deadline - monotonic_fn()),
            )
        except Exception:
            continue
        for port_match in re.finditer(r":(\d+)\s+\(LISTEN\)", lsof_out):
            remaining = deadline - monotonic_fn()
            if remaining <= 0:
                return None
            try:
                return _probe_model_config(
                    f"http://127.0.0.1:{int(port_match.group(1))}",
                    token,
                    pid=pid,
                    source="process_discovery",
                    timeout=min(1.5, remaining),
                    include_model_config=include_model_config,
                    rpc_post_fn=rpc_post_fn,
                )
            except CodexChatAgentError:
                continue
    if daemon_pids:
        for pid, port, token in _daemon_discovery_candidates(daemon_pids, source_env):
            remaining = deadline - monotonic_fn()
            if remaining <= 0:
                break
            try:
                return _probe_model_config(
                    f"http://127.0.0.1:{port}",
                    token,
                    pid=pid,
                    source="daemon_discovery",
                    timeout=min(1.5, remaining),
                    include_model_config=include_model_config,
                    rpc_post_fn=rpc_post_fn,
                )
            except CodexChatAgentError:
                continue
    return None


def probe_antigravity_endpoint(
    env: Mapping[str, str] | None = None,
    *,
    discover_fn: DiscoverFn = discover_antigravity_language_server,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> tuple[bool, str, str]:
    """Return `(available, command_display, detail)` for `/api/chat/capabilities`."""
    # The four-second discovery allowance covers this whole advisory read,
    # rather than beginning again after a slow process-listing phase.
    discovered = discover_fn(env=env, deadline=monotonic_fn() + 4.0)
    if discovered is not None:
        return (
            True,
            "antigravity-ls",
            f"Antigravity Language Server ({discovered['url']}, default model {ANTIGRAVITY_DEFAULT_MODEL})",
        )
    app_ls = Path("/Applications/Antigravity.app/Contents/Resources/bin/language_server")
    agy_bin = shutil.which("agy")
    if app_ls.exists() or agy_bin:
        return (
            False,
            str(agy_bin or app_ls),
            "Antigravity is installed, but no active local Antigravity language_server process was found",
        )
    return (
        False,
        "antigravity",
        "Antigravity Language Server not found",
    )


def _matching_antigravity_model_config(
    rows: JsonSeq,
    model_id: str,
    *,
    require_dict_alias: bool = False,
) -> list[JsonDict]:
    """Match clientModelConfigs entries by modelId or placeholder when LS omits modelId."""
    expected_placeholder = ANTIGRAVITY_MODEL_PLACEHOLDERS.get(model_id)
    return [
        row
        for row in rows
        if _is_dict(row)
        and (
            not require_dict_alias
            or not row.get("modelOrAlias")
            or _is_dict(row.get("modelOrAlias"))
        )
        and (
            row.get("modelId") == model_id
            or (
                not row.get("modelId")
                and expected_placeholder is not None
                and _is_dict(row.get("modelOrAlias"))
                and _subdict(row, "modelOrAlias").get("model") == expected_placeholder
            )
        )
    ]


def resolve_antigravity_model_placeholder(
    model_id: object,
    reasoning_effort: object = None,
    *,
    dynamic_configs: JsonSeq | None = None,
) -> tuple[str, str]:
    """Return `(canonical_model_id, model_placeholder)` for Antigravity."""
    raw_model = str(model_id or "").strip().lower()
    effort = str(reasoning_effort or "").strip().lower()
    if effort and effort not in {"low", "medium", "high", "xhigh"}:
        raise CodexChatAgentError(
            "Choose low, medium, high, or xhigh for Antigravity.",
            gate=None,
            error_code="unsupported_configuration",
        )
    family_prefix = {
        "": "gemini-4-argon",
        "argon": "gemini-4-argon",
        "gemini-4-argon": "gemini-4-argon",
        "carbon": "gemini-4-carbon",
        "gemini-4-carbon": "gemini-4-carbon",
        "neon": "gemini-4-neon",
        "gemini-4-neon": "gemini-4-neon",
        "hydrogen": "gemini-4-hydrogen",
        "gemini-4-hydrogen": "gemini-4-hydrogen",
        "claude-sonnet-5-5": "claude-sonnet-5-5",
        "sonnet-5-5": "claude-sonnet-5-5",
        "claude-opus-5-5": "claude-opus-5-5",
        "opus-5-5": "claude-opus-5-5",
    }.get(raw_model)
    canonical = f"{family_prefix}-{effort or 'high'}" if family_prefix else raw_model
    if (
        canonical not in ANTIGRAVITY_MODEL_PLACEHOLDERS
        or effort and canonical.rsplit("-", 1)[-1] != effort
    ):
        raise CodexChatAgentError(
            "Choose a supported Antigravity model and its matching reasoning effort.",
            gate=None,
            error_code="unsupported_configuration",
        )
    placeholder = ANTIGRAVITY_MODEL_PLACEHOLDERS[canonical]
    if dynamic_configs is not None:
        matches = _matching_antigravity_model_config(
            list(dynamic_configs), canonical, require_dict_alias=True,
        )
        if not matches:
            raise CodexChatAgentError(
                "The local Antigravity account did not offer this model.",
                gate=None,
                error_code="unsupported_configuration",
            )
        placeholder = str(_subdict(matches[0], "modelOrAlias").get("model") or placeholder)
    return canonical, placeholder


def read_discovered_model_configs(
    discovered: JsonMap,
    *,
    rpc_post_fn: RpcPostFn = _rpc_post,
) -> list[JsonDict]:
    """Reuse verified metadata, or read it for an endpoint-only record."""
    data = discovered.get("model_config_data")
    if not isinstance(data, Mapping):
        data = rpc_post_fn(
            str(discovered["url"]),
            str(discovered["csrf_token"]),
            "GetCascadeModelConfigData",
            {},
            timeout=3.0,
        )
    raw = data.get("clientModelConfigs")
    return [row for row in raw if _is_dict(row)] if isinstance(raw, list) else []


def offered_antigravity_model_options(
    *,
    discovered: JsonMap | None = None,
    discover_fn: DiscoverFn = discover_antigravity_language_server,
    rpc_post_fn: RpcPostFn = _rpc_post,
) -> list[AntigravityModelOptionDict]:
    """Read registered choices from the local account without opening a cascade."""
    if discovered is None:
        discovered = discover_fn(include_model_config=True)
    if discovered is None:
        raise CodexChatAgentError(
            "Antigravity local language_server is not running or reachable",
            gate=None,
            error_code="antigravity_unavailable",
        )
    configs = read_discovered_model_configs(discovered, rpc_post_fn=rpc_post_fn)
    options: list[AntigravityModelOptionDict] = []
    for item in ANTIGRAVITY_MODEL_OPTIONS:
        try:
            resolve_antigravity_model_placeholder(item.get("id"), dynamic_configs=configs)
            options.append(item)
        except CodexChatAgentError:
            continue
    if not options:
        raise CodexChatAgentError(
            "The local Antigravity account did not offer a supported model. Retry model discovery.",
            gate=None,
            error_code="unsupported_configuration",
        )
    return options


def _extract_user_model_quota(
    user: object,
    model_id: str,
    *,
    fallback_rows: JsonSeq | None = None,
) -> tuple[str, float, str] | None:
    """Validate and extract `(account_ref, remaining_fraction, reset_time)` for one canonical model."""
    if not isinstance(user, Mapping):
        return None
    account = user.get("email")
    if not isinstance(account, str) or not account.strip():
        return None
    rows = _subdict(user, "cascadeModelConfigData").get("clientModelConfigs")
    if not isinstance(rows, list):
        if fallback_rows is None:
            return None
        rows = fallback_rows
    matching = _matching_antigravity_model_config(rows, model_id)
    if len(matching) != 1:
        return None
    quota = matching[0]["quotaInfo"]
    if not _is_dict(quota):
        raise TypeError("quotaInfo must be an object")
    fraction, reset = quota.get("remainingFraction", 0), quota.get("resetTime")
    if (
        not _is_real_number(fraction)
        or not math.isfinite(fraction)
        or not 0 <= fraction <= 1
        or not isinstance(reset, str)
        or datetime.fromisoformat(reset).tzinfo is None
    ):
        return None
    return (
        hashlib.sha256(account.strip().casefold().encode()).hexdigest(),
        float(fraction) if isinstance(fraction, int) else fraction,
        reset,
    )


def select_antigravity_quota_fallback_model(
    user: object,
    *,
    current_model_id: str,
    attempted_models: set[str],
    requires_images: bool = False,
    fallback_rows: JsonSeq | None = None,
) -> tuple[str, str] | None:
    """Select an offered alternate-family Antigravity model with verified positive quota."""
    rows: object = None
    if isinstance(user, Mapping):
        rows = _subdict(user, "cascadeModelConfigData").get("clientModelConfigs")
    if not isinstance(rows, list):
        rows = list(fallback_rows) if fallback_rows is not None else None
    if not isinstance(rows, list) or not rows:
        return None
    current_vendor = "claude" if current_model_id.startswith("claude-") else "gemini"
    raw_effort = current_model_id.rsplit("-", 1)[-1] if "-" in current_model_id else "high"
    effort_order_map: dict[str, tuple[str, ...]] = {
        "xhigh": ("xhigh", "high", "medium", "low"),
        "high": ("high", "xhigh", "medium", "low"),
        "medium": ("medium", "high", "low", "xhigh"),
        "low": ("low", "medium", "high", "xhigh"),
    }
    preferred_efforts = effort_order_map.get(raw_effort, ("high", "medium", "low", "xhigh"))
    vendor_families: dict[str, tuple[str, ...]] = {
        "claude": ("claude-sonnet-5-5", "claude-opus-5-5"),
        "gemini": ("gemini-4-carbon", "gemini-4-argon", "gemini-4-neon", "gemini-4-hydrogen"),
    }
    vendor_order = ("claude", "gemini") if current_vendor == "gemini" else ("gemini", "claude")
    for vendor in vendor_order:
        for effort in preferred_efforts:
            for family in vendor_families[vendor]:
                candidate_id = f"{family}-{effort}"
                if (
                    candidate_id not in ANTIGRAVITY_MODEL_PLACEHOLDERS
                    or candidate_id in attempted_models
                ):
                    continue
                matches = _matching_antigravity_model_config(
                    rows, candidate_id, require_dict_alias=True,
                )
                if not matches:
                    continue
                row = matches[0]
                if requires_images and row.get("supportsImages") is False:
                    continue
                quota = row.get("quotaInfo")
                if not _is_dict(quota):
                    continue
                fraction = quota.get("remainingFraction", 0)
                if (
                    not _is_real_number(fraction)
                    or not math.isfinite(fraction)
                    or fraction <= 0
                    or fraction > 1
                ):
                    continue
                placeholder = str(
                    _subdict(row, "modelOrAlias").get("model")
                    or ANTIGRAVITY_MODEL_PLACEHOLDERS[candidate_id]
                )
                return candidate_id, placeholder
    return None


def is_endpoint_refreshable_error(exc: CodexChatAgentError) -> bool:
    """Return whether an RPC error justifies rediscovering a rotated/restarted server."""
    if exc.error_code == "antigravity_transport_error":
        return True
    if exc.error_code == "antigravity_rpc_error":
        message = str(exc)
        return "HTTP 401" in message or "HTTP 403" in message
    return False


def can_retry_start_cascade(exc: CodexChatAgentError) -> bool:
    """Retry StartCascade only when failure proves the first request never ran."""
    if exc.error_code == "antigravity_rpc_error":
        message = str(exc)
        return "HTTP 401" in message or "HTTP 403" in message
    if exc.error_code != "antigravity_transport_error":
        return False
    cause = exc.__cause__
    if isinstance(cause, ConnectionRefusedError):
        return True
    return isinstance(cause, urllib.error.URLError) and isinstance(
        cause.reason, ConnectionRefusedError
    )


def refresh_endpoint_binding(
    *,
    current_fn: Callable[[], tuple[str, str]],
    apply_fn: Callable[[str, str], bool],
    failed_url: str,
    failed_token: str,
    env: Mapping[str, str] | None = None,
    timeout: float = 5.0,
    deadline: float | None = None,
    discover_fn: DiscoverFn = discover_antigravity_language_server,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> bool:
    """Rediscover and update endpoint coordinates when `(failed_url, failed_token)` is stale."""
    if current_fn() != (failed_url, failed_token):
        return True
    now = monotonic_fn()
    if deadline is not None and now >= deadline:
        return False
    discovery_deadline = (
        min(deadline, now + max(0.0, timeout))
        if deadline is not None
        else now + max(0.5, timeout)
    )
    discovered = discover_fn(env=env, deadline=discovery_deadline)
    if discovered is None:
        return False
    new_url, new_token = str(discovered["url"]), str(discovered["csrf_token"])
    if (new_url, new_token) == (failed_url, failed_token):
        return False
    return apply_fn(new_url, new_token)


def post_idempotent_with_refresh(
    *,
    current_fn: Callable[[], tuple[str, str]],
    refresh_fn: Callable[[str, str, float], bool],
    method: str,
    payload: JsonMap,
    timeout: float,
    rpc_post_fn: RpcPostFn = _rpc_post,
) -> AntigravityRpcResponseDict:
    """Execute one idempotent RPC, refreshing endpoint once on refreshable failure."""
    sent_url, sent_token = current_fn()
    try:
        return rpc_post_fn(sent_url, sent_token, method, payload, timeout=timeout)
    except CodexChatAgentError as exc:
        if is_endpoint_refreshable_error(exc) and refresh_fn(
            sent_url, sent_token, min(5.0, max(0.5, timeout))
        ):
            fresh_url, fresh_token = current_fn()
            return rpc_post_fn(fresh_url, fresh_token, method, payload, timeout=timeout)
        raise


def _start_cascade(
    ls_url: str,
    csrf_token: str,
    work_dir: Path,
    *,
    rpc_post_fn: RpcPostFn = _rpc_post,
) -> str:
    started = rpc_post_fn(
        ls_url,
        csrf_token,
        "StartCascade",
        {
            "source": "CORTEX_TRAJECTORY_SOURCE_CASCADE_CLIENT",
            "workspaceUris": [work_dir.resolve().as_uri()],
        },
        timeout=10.0,
    )
    cascade_id = str(started.get("cascadeId") or "").strip()
    if not cascade_id:
        raise CodexChatAgentError(
            f"StartCascade did not return a cascadeId: {started}",
            gate=None,
            error_code="antigravity_start_failed",
        )
    return cascade_id


def resolve_initial_cascade(
    *,
    ls_url: str,
    csrf_token: str,
    work_dir: Path,
    resume_thread_id: str | None,
    history: list[dict[str, str]] | None,
    max_steps: int,
    rpc_post_fn: RpcPostFn,
    rollover_fn: Callable[[Sequence[Mapping[str, object]]], list[dict[str, str]]],
    env: Mapping[str, str] | None = None,
    discover_fn: DiscoverFn | None = None,
) -> tuple[str, bool, list[dict[str, str]] | None, str, str]:
    """Resolve or rotate a resumed cascade, or start a new one."""
    endpoint = [ls_url, csrf_token]
    rediscovered = False

    def _apply(new_url: str, new_token: str) -> bool:
        endpoint[0], endpoint[1] = new_url, new_token
        return True

    def _refresh_once(failed_url: str, failed_token: str, timeout: float) -> bool:
        nonlocal rediscovered
        if rediscovered or discover_fn is None:
            return False
        rediscovered = True
        return refresh_endpoint_binding(
            current_fn=lambda: (endpoint[0], endpoint[1]),
            apply_fn=_apply,
            failed_url=failed_url,
            failed_token=failed_token,
            env=env,
            timeout=timeout,
            discover_fn=discover_fn,
        )

    cascade_id = str(resume_thread_id or "").strip()
    resumed = False
    rotated = False
    if cascade_id:
        rotate_now = False
        try:
            traj = post_idempotent_with_refresh(
                current_fn=lambda: (endpoint[0], endpoint[1]),
                refresh_fn=_refresh_once,
                method="GetCascadeTrajectory",
                payload={"cascadeId": cascade_id},
                timeout=10.0,
                rpc_post_fn=rpc_post_fn,
            )
            if _is_dict(traj) and traj.get("trajectory"):
                resumed = True
                raw_steps = _subdict(traj, "trajectory").get("steps")
                fallback_len = len(raw_steps) if isinstance(raw_steps, list) else 0
                total_steps = _as_int(traj.get("numTotalSteps")) or fallback_len
                rotate_now = (
                    max_steps > 0
                    and total_steps >= max_steps
                    and traj.get("status") != "CASCADE_RUN_STATUS_RUNNING"
                    and history is not None
                )
        except CodexChatAgentError as exc:
            resumed = False
            if (
                exc.error_code == "antigravity_transport_error"
                and max_steps > 0
                and history is not None
            ):
                try:
                    entry = _cascade_summary_entry(
                        rpc_post_fn(
                            endpoint[0], endpoint[1], "GetAllCascadeTrajectories", {}, timeout=5.0
                        ),
                        cascade_id,
                    )
                except CodexChatAgentError:
                    entry = None
                if (
                    entry is not None
                    and _as_int(entry.get("stepCount")) >= max_steps
                    and entry.get("status") != "CASCADE_RUN_STATUS_RUNNING"
                ):
                    rotate_now = True
        if rotate_now and history is not None:
            cascade_id = _start_cascade(endpoint[0], endpoint[1], work_dir, rpc_post_fn=rpc_post_fn)
            resumed, rotated, history = False, True, rollover_fn(history)
    if cascade_id and not resumed and not rotated:
        raise CodexChatAgentError(
            "The original Antigravity conversation is unavailable. Restore it in Antigravity or start a new Chat explicitly.",
            gate=None,
            error_code="resume_failed",
        )
    if not resumed and not rotated:
        cascade_id = _start_cascade(endpoint[0], endpoint[1], work_dir, rpc_post_fn=rpc_post_fn)
    return cascade_id, resumed, history, endpoint[0], endpoint[1]
