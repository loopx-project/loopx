"""Bounded loopback transport for native Lark conversation settings.

A request pins the socket to a literal loopback address and sends once.
Callers recover a failed mutation by reading the connection settings.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
from urllib.parse import urlsplit

from .private_conversation_api import PRIVATE_CONVERSATIONS_PATH


class BridgeRequestError(Exception):
    """Sanitized local HTTP failure; provider errors may contain credentials."""


class NativeChatClient:
    def __init__(self, endpoint: str):
        try:
            if any(ord(char) <= 32 or ord(char) == 127 for char in endpoint):
                raise ValueError
            url = urlsplit(endpoint)
            host = url.hostname
            if (url.scheme != "http" or not host or url.username is not None
                    or url.password is not None or url.path not in ("", "/")
                    or url.query or url.fragment):
                raise ValueError
            # Resolve localhost to a literal here, so DNS cannot redirect a mutation.
            self.host = "127.0.0.1" if host == "localhost" else str(ipaddress.ip_address(host))
            if not ipaddress.ip_address(self.host).is_loopback:
                raise ValueError
            self.port = url.port if url.port is not None else 80
            if not 1 <= self.port <= 65535:
                raise ValueError
        except ValueError:
            raise ValueError("--endpoint must be a loopback HTTP origin without credentials, path or query") from None

    def request(self, method: str, path: str, body=None) -> dict:
        connection = http.client.HTTPConnection(self.host, self.port, timeout=30)
        try:
            connection.request(method, path, body=None if body is None else json.dumps(body),
                               headers={"Content-Type": "application/json", "Accept": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                raise BridgeRequestError(f"Native Chat returned HTTP {response.status}; inspect its Connections settings.")
            raw = response.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise BridgeRequestError("Native Chat response exceeded the read limit.")
            payload = json.loads(raw)
            if not isinstance(payload, dict) or payload.get("ok") is not True:
                raise BridgeRequestError("Native Chat did not return a successful object.")
            return payload
        except (OSError, http.client.HTTPException):
            raise BridgeRequestError("Native Chat is unavailable; start loopx chat or check its endpoint.") from None
        except (ValueError, UnicodeError):
            raise BridgeRequestError("Native Chat returned invalid JSON.") from None
        finally:
            connection.close()

    def settings(self) -> dict:
        settings = self.request("GET", PRIVATE_CONVERSATIONS_PATH + "?view=settings")
        if (type(settings.get("revision")) is not int or not isinstance(settings.get("connections"), list)
                or any(not isinstance(row, dict) for row in settings["connections"])):
            raise BridgeRequestError("Native Chat returned invalid connection settings.")
        return settings
