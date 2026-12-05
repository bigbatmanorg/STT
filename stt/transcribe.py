"""Client for an OpenAI-compatible ``POST /v1/audio/transcriptions`` endpoint."""

from __future__ import annotations

import json
import secrets
import socket
import urllib.error
import urllib.request
from urllib.parse import urlparse

from . import VERSION, AppError
from .config import Config

TIMEOUT = 120.0
PATH = "/audio/transcriptions"


def endpoint(base_url: str) -> str:
    """``https://host/v1`` -> ``https://host/v1/audio/transcriptions`` (a full URL is kept)."""
    url = base_url.strip().rstrip("/")
    return url if url.endswith(PATH) else url + PATH


def multipart(fields: dict[str, str], filename: str, data: bytes) -> tuple[bytes, str]:
    boundary = "stt-" + secrets.token_hex(16)
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        )
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: audio/wav\r\n\r\n".encode()
    )
    parts.append(data)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _server_message(body: bytes) -> str:
    """The error text of an OpenAI-style error body, else the start of the body."""
    try:
        data = json.loads(body)
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str):
            return err
        if isinstance(data, dict) and data.get("detail"):
            return str(data["detail"])
    except ValueError:
        pass
    return body[:200].decode("utf-8", "replace").strip()


def transcribe(cfg: Config, wav: bytes, timeout: float = TIMEOUT) -> str:
    """Send the WAV and return the recognized text (stripped; may be empty)."""
    url = endpoint(cfg.base_url)
    host = urlparse(url).netloc
    fields = {"model": cfg.model, "response_format": "json"}
    if cfg.language:
        fields["language"] = cfg.language
    body, ctype = multipart(fields, "audio.wav", wav)
    headers = {"Content-Type": ctype, "User-Agent": f"stt/{VERSION}", "Accept": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = _server_message(exc.read())
        hint = {
            401: " Check the API key in Settings.",
            403: " Check the API key in Settings.",
            404: " Check the base URL in Settings (it usually ends in /v1).",
        }.get(exc.code, "")
        raise AppError(f"The server at {host} answered {exc.code}: {detail or exc.reason}.{hint}") from exc
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise AppError(f"The server at {host} did not answer within {timeout:.0f} s.") from exc
        raise AppError(f"Cannot reach {host}: {reason}. Check the base URL and the network.") from exc
    except TimeoutError as exc:
        raise AppError(f"The server at {host} did not answer within {timeout:.0f} s.") from exc
    except OSError as exc:
        raise AppError(f"The connection to {host} failed: {exc}.") from exc
    try:
        data = json.loads(raw)
        text = data["text"]
        if not isinstance(text, str):
            raise TypeError
    except (ValueError, KeyError, TypeError) as exc:
        raise AppError(f"The server at {host} sent an answer without a 'text' field.") from exc
    return text.strip()
