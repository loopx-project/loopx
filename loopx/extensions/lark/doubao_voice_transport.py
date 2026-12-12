"""Fixed-origin HTTPS transport for Steward voice transcription."""

from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPSConnection, HTTPResponse


@contextmanager
def open_doubao_voice_response(
    body: bytes, *, api_key: str, request_id: str,
) -> Iterator[HTTPResponse]:
    """Keep the response available for status checks and a bounded body read."""
    connection = HTTPSConnection("openspeech.bytedance.com", timeout=20)
    try:
        connection.request(
            "POST",
            "/api/v3/auc/bigmodel/recognize/flash",
            body=body,
            headers={
                "Content-Type": "application/json",
                "X-Api-Key": api_key,
                "X-Api-Resource-Id": "volc.bigasr.auc_turbo",
                "X-Api-Request-Id": request_id,
                "X-Api-Sequence": "-1",
            },
        )
        yield connection.getresponse()
    finally:
        connection.close()
