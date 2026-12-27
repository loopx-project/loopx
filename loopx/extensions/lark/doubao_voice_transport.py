"""Fixed-origin HTTPS transport for Steward voice transcription."""

from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPSConnection, HTTPResponse


@contextmanager
def open_doubao_voice_response(
    body: bytes,
    *,
    api_key: str = "",
    app_key: str = "",
    access_key: str = "",
    request_id: str,
) -> Iterator[HTTPResponse]:
    """Keep the response available for status checks and a bounded body read."""
    auth_headers: dict[str, str]
    if api_key:
        auth_headers = {"X-Api-Key": api_key}
    elif app_key and access_key:
        auth_headers = {
            "X-Api-App-Key": app_key,
            "X-Api-Access-Key": access_key,
        }
    else:
        raise ValueError("Doubao voice authentication requires api_key or app_key and access_key")
    connection = HTTPSConnection("openspeech.bytedance.com", timeout=20)
    try:
        connection.request(
            "POST",
            "/api/v3/auc/bigmodel/recognize/flash",
            body=body,
            headers={
                "Content-Type": "application/json",
                **auth_headers,
                "X-Api-Resource-Id": "volc.bigasr.auc_turbo",
                "X-Api-Request-Id": request_id,
                "X-Api-Sequence": "-1",
            },
        )
        yield connection.getresponse()
    finally:
        connection.close()
