"""HTTP client for CortexEye APIs with JWT expiry checks and transport retries."""

from __future__ import annotations

import base64
import json
import math
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import requests
import urllib3

from . import __version__
from .config import Client


class AuthError(RuntimeError):
    """Raised when the supplied token cannot be used."""


class TokenExpiredError(AuthError):
    """Raised when the supplied JWT is missing or already expired."""


class TransportError(RuntimeError):
    """Raised when the API cannot be reached or the request is invalid."""


_RETRY_BACKOFF_SECONDS = 1.5
_TRANSIENT_ERRORS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    requests.exceptions.ChunkedEncodingError,
    requests.exceptions.ContentDecodingError,
)


@dataclass(frozen=True)
class ApiResponse:
    status_code: int
    elapsed_ms: float
    payload: Any | None
    text: str

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300


def decode_jwt_expiry(token: str) -> datetime | None:
    """Return the JWT expiry timestamp if the token is well-formed."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        segment = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(segment))
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(claims, dict):
        return None
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or isinstance(exp, bool) or not math.isfinite(exp):
        return None
    try:
        return datetime.fromtimestamp(exp, tz=UTC)
    except (ValueError, OverflowError, OSError):
        return None


def ensure_token_valid(token: str, now: datetime | None = None) -> datetime | None:
    """Fail fast when a JWT is present and already expired."""
    expiry = decode_jwt_expiry(token)
    if expiry is None:
        return None
    current = now or datetime.now(tz=UTC)
    if expiry <= current:
        raise TokenExpiredError(
            f"Token expired at {expiry.isoformat()}. Paste a fresh token into the token file."
        )
    return expiry


class CortexEyeClient:
    """HTTP session wrapper with auth headers, expiry validation and retries."""

    def __init__(
        self,
        client: Client,
        token: str,
        *,
        max_attempts: int = 3,
        timeout: float = 120.0,
    ) -> None:
        self.client = client
        self.token = token.strip()
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self.max_attempts = max_attempts
        self.timeout = timeout
        self.token_expiry = ensure_token_valid(self.token)
        self._session = requests.Session()
        if not client.verify_tls:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    def close(self) -> None:
        self._session.close()

    def __enter__(self) -> CortexEyeClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json, text/plain, */*",
            "Authorization": self.token,
            "Content-Type": "application/json",
            "Origin": self.client.base_url,
            "Referer": f"{self.client.base_url}/canvas/new",
            "application-code": self.client.application_code,
            "User-Agent": f"cortexeye-api-validation/{__version__}",
        }

    def get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> ApiResponse:
        return self.request("GET", path, params=params, timeout=timeout)

    def post(
        self,
        path: str,
        json_body: Any,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> ApiResponse:
        return self.request("POST", path, json_body=json_body, params=params, timeout=timeout)

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> ApiResponse:
        url = f"{self.client.base_url}{path}"
        effective_timeout = timeout if timeout is not None else self.timeout
        last_error: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            started = time.perf_counter()
            try:
                response = self._session.request(
                    method,
                    url,
                    json=json_body,
                    params=params,
                    headers=self.headers(),
                    timeout=effective_timeout,
                    verify=self.client.verify_tls,
                )
            except requests.RequestException as exc:
                last_error = exc
                if isinstance(exc, _TRANSIENT_ERRORS) and attempt < self.max_attempts:
                    time.sleep(_RETRY_BACKOFF_SECONDS * attempt)
                    continue
                break
            elapsed_ms = (time.perf_counter() - started) * 1000
            try:
                payload = response.json()
            except ValueError:
                payload = None
            return ApiResponse(
                status_code=response.status_code,
                elapsed_ms=elapsed_ms,
                payload=payload,
                text=response.text,
            )
        raise TransportError(f"{method} {path} failed after {attempt} attempt(s): {last_error}")
