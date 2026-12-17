"""Credentials belong only to this installed extension. No other memory owner's fallback."""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Profile:
    origin: str
    account: str
    user: str
    api_key: str = field(repr=False)

    @property
    def namespace(self) -> str:
        return _hash(self.origin, self.account, self.user)


def _hash(*parts: str) -> str:
    return sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def load_profile(directory: Path, goal_id: str, agent_id: str, goal_instance_id: str | None) -> Profile:
    path = directory / "configuration.json"
    if not directory.is_absolute() or directory.is_symlink() or path.is_symlink():
        raise ValueError("private extension configuration required")
    with path.open("rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 16384 or (
            os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077)
        ):
            raise ValueError("turn memory configuration must be owner-only")
        cfg = json.load(handle)
    if not isinstance(cfg, dict) or set(cfg) - {"service_url", "api_key", "account_id", "space"} or not all(
        isinstance(v, str) and v.strip() == v and v and v.isprintable() for v in cfg.values()
    ):
        raise ValueError("invalid private configuration")
    url = urlsplit(cfg["service_url"])
    local = url.hostname in {"127.0.0.1", "::1", "localhost"}
    if not url.hostname or url.username is not None or url.path not in ("", "/") or url.query or url.fragment:
        raise ValueError("configure an origin without embedded credentials")
    if url.scheme != "https" and not (url.scheme == "http" and local):
        raise ValueError("remote OpenViking requires HTTPS")
    if not local and not cfg.get("api_key"):
        raise ValueError("remote OpenViking requires explicit credentials")
    account = cfg.get("account_id", "default")
    user = "lx-" + _hash(cfg["space"], goal_id, goal_instance_id or "", agent_id)[:32]
    return Profile(cfg["service_url"].rstrip("/"), account, user, cfg.get("api_key", ""))
