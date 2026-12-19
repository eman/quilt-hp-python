"""The sign-in calls, against a local HTTP server standing in for AWS Cognito."""

from __future__ import annotations

import json
import socket
import ssl
import threading
import urllib.error
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from quilt_hp import _cognito, auth
from quilt_hp.const import COGNITO_CLIENT_ID
from quilt_hp.exceptions import QuiltAuthError, QuiltConnectionError
from quilt_hp.tokens import CachedTokens, MemoryTokenStore

EMAIL = "user@example.com"
TOKENS = {"AuthenticationResult": {"IdToken": "id", "RefreshToken": "r2", "ExpiresIn": 3600}}


class _Cognito:
    """Gives the queued answers in order, the last one for good; ``None`` drops the connection."""

    def __init__(self) -> None:
        self.answers: list[tuple[int, object] | None] = []
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.headers: dict[str, str] = {}
        service = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                service.requests.append((self.headers["X-Amz-Target"], body))
                service.headers = dict(self.headers)
                answer = service.answers[0]
                if len(service.answers) > 1:
                    service.answers.pop(0)
                if answer is None:
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.close_connection = True
                    return
                status, content = answer
                data = content if isinstance(content, bytes) else json.dumps(content).encode()
                self.send_response(status)
                if 300 <= status < 400:
                    self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                raise AssertionError("followed a redirect")

            def log_message(self, *_args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)


@pytest.fixture
def cognito(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Cognito]:
    service = _Cognito()
    thread = threading.Thread(target=service.server.serve_forever, args=(0.01,))
    thread.start()
    monkeypatch.setattr(
        _cognito, "_ENDPOINT", f"http://127.0.0.1:{service.server.server_address[1]}/"
    )
    monkeypatch.setattr(_cognito, "_BACKOFF_S", 0.0)
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    yield service
    service.server.shutdown()
    thread.join()
    service.server.server_close()


def _error(code: str, status: int = 400) -> tuple[int, object]:
    return status, {"__type": code, "message": "nope"}


async def _refresh() -> str:
    store = MemoryTokenStore()
    await store.save(EMAIL, CachedTokens("old", "r1", 0.0))
    return await auth.authenticate(EMAIL, None, store)


async def test_login_sends_the_code_with_the_challenge_session(cognito: _Cognito) -> None:
    cognito.answers = [
        (200, {"ChallengeName": "CUSTOM_CHALLENGE", "Session": "s1"}),
        (200, TOKENS),
    ]
    assert await auth.authenticate(EMAIL, lambda _email: "123456") == "id"
    assert cognito.requests == [
        (
            "AWSCognitoIdentityProviderService.InitiateAuth",
            {
                "AuthFlow": "CUSTOM_AUTH",
                "AuthParameters": {"USERNAME": EMAIL},
                "ClientId": COGNITO_CLIENT_ID,
                "ClientMetadata": {},
            },
        ),
        (
            "AWSCognitoIdentityProviderService.RespondToAuthChallenge",
            {
                "ClientId": COGNITO_CLIENT_ID,
                "ChallengeName": "CUSTOM_CHALLENGE",
                "Session": "s1",
                "ChallengeResponses": {"USERNAME": EMAIL, "ANSWER": "123456"},
                "ClientMetadata": {},
            },
        ),
    ]
    assert cognito.headers["Content-Type"] == "application/x-amz-json-1.1"


async def test_wrong_code_is_an_auth_error(cognito: _Cognito) -> None:
    cognito.answers = [
        (200, {"ChallengeName": "CUSTOM_CHALLENGE", "Session": "s1"}),
        _error("NotAuthorizedException"),
    ]
    with pytest.raises(
        QuiltAuthError, match=r"OTP challenge failed \[NotAuthorizedException\]: nope"
    ):
        await auth.authenticate(EMAIL, lambda _email: "000000")
    assert len(cognito.requests) == 2


async def test_refresh_sends_the_refresh_token(cognito: _Cognito) -> None:
    cognito.answers = [(200, TOKENS)]
    assert await _refresh() == "id"
    ((operation, body),) = cognito.requests
    assert operation == "AWSCognitoIdentityProviderService.InitiateAuth"
    assert body == {
        "AuthFlow": "REFRESH_TOKEN_AUTH",
        "AuthParameters": {"REFRESH_TOKEN": "r1"},
        "ClientId": COGNITO_CLIENT_ID,
    }


async def test_rejected_refresh_token_is_not_retried(cognito: _Cognito) -> None:
    cognito.answers = [_error("com.amazonaws.cognito#NotAuthorizedException")]
    with pytest.raises(
        QuiltAuthError, match=r"Token refresh failed \[NotAuthorizedException\]: nope"
    ):
        await _refresh()
    assert len(cognito.requests) == 1


@pytest.mark.parametrize(
    "answer",
    [
        None,
        _error("TooManyRequestsException"),
        _error("InternalErrorException", 500),
        (429, b""),
        (502, b"<html>Bad gateway</html>"),
    ],
)
async def test_passing_faults_are_retried(
    cognito: _Cognito, answer: tuple[int, object] | None
) -> None:
    cognito.answers = [answer, answer, (200, TOKENS)]
    assert await _refresh() == "id"
    assert len(cognito.requests) == 3


async def test_gives_up_after_five_attempts(cognito: _Cognito) -> None:
    cognito.answers = [_error("ServiceUnavailable", 503)]
    with pytest.raises(QuiltConnectionError, match=r"unavailable \[ServiceUnavailable\]: nope"):
        await _refresh()
    assert len(cognito.requests) == 5


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ((200, b"<html>Sign in to this network</html>"), "HTTP 200"),
        ((200, ["not", "an", "object"]), "HTTP 200"),
        ((200, {}), "HTTP 200"),
        ((200, {"message": "Please sign in to this network"}), "HTTP 200"),
        ((302, b""), "HTTP 302"),
        ((403, b"<html>Blocked</html>"), "HTTP 403"),
        (_error("LimitExceededException"), "LimitExceededException"),
    ],
)
async def test_other_answers_do_not_condemn_the_refresh_token(
    cognito: _Cognito, answer: tuple[int, object], message: str
) -> None:
    cognito.answers = [answer]
    with pytest.raises(QuiltConnectionError, match=message):
        await _refresh()
    assert len(cognito.requests) == 1


async def test_bad_certificate_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def post(*_args: object) -> tuple[int, bytes]:
        nonlocal calls
        calls += 1
        raise urllib.error.URLError(ssl.SSLCertVerificationError("self-signed certificate"))

    monkeypatch.setattr(_cognito, "_post", post)
    with pytest.raises(QuiltConnectionError, match="self-signed certificate"):
        await _refresh()
    assert calls == 1


async def test_https_goes_through_the_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The proxy gets a CONNECT for Cognito's host, and refuses it."""
    proxy = socket.create_server(("127.0.0.1", 0))
    seen: list[bytes] = []

    def refuse() -> None:
        connection, _ = proxy.accept()
        with connection:
            seen.append(connection.recv(4096))
            connection.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")

    thread = threading.Thread(target=refuse)
    thread.start()
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("https_proxy", f"http://127.0.0.1:{proxy.getsockname()[1]}")
    monkeypatch.setattr(_cognito, "_MAX_ATTEMPTS", 1)
    with pytest.raises(QuiltConnectionError, match="Tunnel connection failed: 403"):
        await _refresh()
    thread.join()
    proxy.close()
    assert seen[0].startswith(b"CONNECT cognito-idp.us-west-2.amazonaws.com:443 ")


async def test_a_proxy_reached_over_tls_is_refused_before_sending_anything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    with socket.create_server(("127.0.0.1", 0)) as proxy:
        proxy.setblocking(False)
        monkeypatch.setenv("https_proxy", f"https://me:secret@127.0.0.1:{proxy.getsockname()[1]}")
        with pytest.raises(QuiltConnectionError, match="only http://") as raised:
            await _refresh()
        assert "secret" not in str(raised.value)
        with pytest.raises(BlockingIOError):
            proxy.accept()  # nobody connected
    monkeypatch.setenv("no_proxy", "amazonaws.com")
    _cognito._check_proxy("cognito-idp.us-west-2.amazonaws.com")


def test_the_connection_waits_longer_for_the_answer_than_to_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timeouts: list[float | None] = []

    def connect(self: Any) -> None:
        timeouts.append(self.timeout)
        self.sock = socket.socket()

    monkeypatch.setattr("http.client.HTTPSConnection.connect", connect)
    connection = _cognito._Connection("example.com", timeout=99)
    connection.connect()
    timeouts.append(connection.sock.gettimeout())
    connection.close()
    assert timeouts == [5, 15]


def test_certificates_are_checked() -> None:
    context = _cognito._ssl_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    assert context.cert_store_stats()["x509_ca"] > 50  # certifi's, whatever the system has
