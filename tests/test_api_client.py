import base64
import json
from datetime import UTC, datetime

import pytest
import requests

from cortexeye_api import __version__
from cortexeye_api.api_client import (
    ApiResponse,
    CortexEyeClient,
    TokenExpiredError,
    TransportError,
    decode_jwt_expiry,
    ensure_token_valid,
)
from cortexeye_api.config import Client


def make_token(payload: dict) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{header}.{body}.signature"


def test_decode_jwt_expiry() -> None:
    exp = 1797424919
    token = make_token({"exp": exp, "sub": "user"})
    assert decode_jwt_expiry(token) == datetime.fromtimestamp(exp, tz=UTC)


def test_decode_rejects_malformed_tokens() -> None:
    assert decode_jwt_expiry("not-a-jwt") is None
    assert decode_jwt_expiry("a.b.c") is None
    assert decode_jwt_expiry(make_token({"sub": "no-exp"})) is None
    assert decode_jwt_expiry(make_token({"exp": float("nan")})) is None
    header = base64.urlsafe_b64encode(b"{}").decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps([1, 2]).encode()).decode().rstrip("=")
    assert decode_jwt_expiry(f"{header}.{body}.sig") is None


def test_ensure_token_valid_raises_when_expired() -> None:
    token = make_token({"exp": 1000})
    with pytest.raises(TokenExpiredError):
        ensure_token_valid(token, now=datetime(2026, 1, 1, tzinfo=UTC))


def test_ensure_token_valid_accepts_future_expiry() -> None:
    expires = datetime(2030, 1, 1, tzinfo=UTC)
    token = make_token({"exp": int(expires.timestamp())})
    assert ensure_token_valid(token, now=datetime(2026, 1, 1, tzinfo=UTC)) == expires


def _profile() -> Client:
    return Client(
        name="demo",
        env="prod",
        base_url="https://demo.example/api",
        application_code="7",
    )


def _client(max_attempts: int = 3) -> CortexEyeClient:
    return CortexEyeClient(_profile(), "opaque-token", max_attempts=max_attempts, timeout=5)


class _FakeResponse:
    def __init__(self, status_code: int, payload: object, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self) -> object:
        if self._payload is None:
            raise ValueError("no JSON body")
        return self._payload


class _FakeSession:
    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []

    def close(self) -> None:
        pass

    def request(self, method: str, url: str, **kwargs: object) -> _FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        assert isinstance(outcome, _FakeResponse)
        return outcome


def _with_session(client: CortexEyeClient, outcomes: list[object]) -> _FakeSession:
    session = _FakeSession(outcomes)
    client._session.close()
    client._session = session
    return session


def test_client_rejects_expired_token_before_any_request() -> None:
    with pytest.raises(TokenExpiredError):
        CortexEyeClient(_profile(), make_token({"exp": 1000}))


def test_max_attempts_must_be_positive() -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        _client(max_attempts=0)


def test_headers_carry_auth_and_profile_values() -> None:
    with _client() as client:
        headers = client.headers()
    assert headers["Authorization"] == "opaque-token"
    assert headers["application-code"] == "7"
    assert headers["Origin"] == "https://demo.example/api"
    assert headers["Referer"] == "https://demo.example/api/canvas/new"
    assert headers["User-Agent"] == f"cortexeye-api-validation/{__version__}"


def test_request_returns_parsed_payload_and_passes_transport_options() -> None:
    body = '{"data": []}'
    with _client() as client:
        session = _with_session(client, [_FakeResponse(200, {"data": []}, body)])
        response = client.post("/things", {"a": 1}, params={"limit": 5}, timeout=9)
    assert response.ok
    assert response.status_code == 200
    assert response.payload == {"data": []}
    assert response.text == body
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://demo.example/api/things"
    assert call["json"] == {"a": 1}
    assert call["params"] == {"limit": 5}
    assert call["timeout"] == 9
    assert call["verify"] is True
    assert call["headers"]["Authorization"] == "opaque-token"


def test_get_uses_default_timeout_and_non_json_body_keeps_text() -> None:
    with _client() as client:
        session = _with_session(client, [_FakeResponse(200, None, "<html>oops</html>")])
        response = client.get("/things")
    assert response.ok
    assert response.payload is None
    assert response.text == "<html>oops</html>"
    assert session.calls[0]["timeout"] == 5
    assert session.calls[0]["json"] is None


def test_http_error_statuses_are_returned_not_retried() -> None:
    with _client() as client:
        session = _with_session(client, [_FakeResponse(503, {"error": "x"})])
        response = client.get("/things")
    assert not response.ok
    assert response.status_code == 503
    assert len(session.calls) == 1


def test_transient_errors_are_retried_with_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("time.sleep", sleeps.append)
    outcomes = [
        requests.exceptions.ConnectionError("dropped"),
        requests.exceptions.ReadTimeout("slow"),
        _FakeResponse(200, {}),
    ]
    with _client() as client:
        session = _with_session(client, outcomes)
        response = client.get("/things")
    assert response.status_code == 200
    assert len(session.calls) == 3
    assert sleeps == [1.5, 3.0]


def test_transient_errors_stop_after_max_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    with _client() as client:
        session = _with_session(client, [requests.exceptions.ConnectionError("dropped")] * 3)
        with pytest.raises(TransportError, match="after 3 attempt\\(s\\): dropped"):
            client.get("/things")
    assert len(session.calls) == 3


def test_permanent_request_errors_are_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("time.sleep", sleeps.append)
    with _client() as client:
        session = _with_session(client, [requests.exceptions.InvalidURL("bad url")])
        with pytest.raises(TransportError, match="after 1 attempt\\(s\\): bad url"):
            client.get("/things")
    assert len(session.calls) == 1
    assert sleeps == []


def test_api_response_ok_covers_2xx_only() -> None:
    assert ApiResponse(200, 0.0, {}, "").ok
    assert ApiResponse(299, 0.0, None, "").ok
    assert not ApiResponse(199, 0.0, {}, "").ok
    assert not ApiResponse(300, 0.0, {}, "").ok
    assert not ApiResponse(401, 0.0, None, "").ok
