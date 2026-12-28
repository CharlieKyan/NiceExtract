"""A reconnect before sending must never replay a submitted generation."""

import json
import ssl

import httpx
import pytest

from niceextract.backends import OpenAICompatibleBackend
from niceextract.diagnostics import RunTrace
from niceextract.errors import BackendError, ConfigurationError
from test_transport_policy import completion, intercept_clients, request


def fail_setup(incoming, cause, *, tcp=False):
    trace = incoming.extensions["trace"]
    phase = "connection.connect_tcp" if tcp else "connection.start_tls"
    trace(phase + ".started", {"server_hostname": incoming.url.host})
    trace(phase + ".failed", {"exception": cause})
    kind = httpx.ConnectTimeout if isinstance(cause, TimeoutError) else httpx.ConnectError
    raise kind("sensitive URL") from cause


def adapter(**kwargs):
    return OpenAICompatibleBackend("https://models.example/v1", "synthetic", api_key="secret-token",
                                   retry_unsent=True, sleep_fn=lambda _: None, **kwargs)


def test_probe_reset_reconnects_without_auth_or_switching_tls(monkeypatch, tmp_path):
    methods, events = [], []

    def handler(incoming):
        methods.append(incoming.method)
        if incoming.method == "GET":
            assert "authorization" not in incoming.headers
            if len(methods) == 1:
                fail_setup(incoming, ConnectionResetError(10054, "private reset"))
            return httpx.Response(401)
        return httpx.Response(200, json=completion())

    options = intercept_clients(monkeypatch, handler)
    trace = RunTrace(tmp_path / "run", on_event=events.append)
    reader = adapter(trace=trace)
    assert reader.generate(request()).attempts == 1
    assert methods == ["GET", "GET", "POST"] and reader.last_probe_requests == 2
    assert all(v["verify"].maximum_version == ssl.TLSVersion.TLSv1_2 for v in options)
    assert all(v["verify"].verify_mode == ssl.CERT_REQUIRED for v in options)
    assert next(e for e in events if e["event"] == "tls_selected")["fallback"] is False
    assert (tmp_path / "run/http/chunk-0001.probe-1.transport.json").exists()
    assert (tmp_path / "run/http/chunk-0001.probe-2.connection.json").exists()
    assert sum(e["event"] == "reconnect_unsent" for e in events) == 1


@pytest.mark.parametrize("tcp", [False, True])
def test_interrupted_handshake_or_connect_timeout_does_not_spend_a_second_post(monkeypatch, tmp_path, tcp):
    connections, submitted = [], []

    def handler(incoming):
        connections.append(incoming.method)
        if len(connections) == 1:
            error = TimeoutError("private timeout") if tcp else ssl.SSLEOFError(8, "private SSL error")
            fail_setup(incoming, error, tcp=tcp)
        submitted.append(incoming.content)
        return httpx.Response(200, json=completion())

    intercept_clients(monkeypatch, handler)
    reader = adapter(tls_mode="auto", trace=RunTrace(tmp_path / "run"))
    assert reader.generate(request()).attempts == reader.max_attempts == 1
    assert len(connections) == 2 and len(submitted) == 1
    http = tmp_path / "run/http"
    saved = json.loads((http / "chunk-0001.attempt-1.unsent.transport.json").read_bytes())
    assert saved["model_post_attempts"] == 0 and saved["request_outcome"] == "not_sent"
    assert (http / "chunk-0001.attempt-1.unsent.connection.json").exists()
    assert json.loads((http / "chunk-0001.attempt-1.connection.json").read_bytes())["body_complete"]
    for path in http.glob("*.json"):
        assert not any(s in path.read_text() for s in ("secret-token", "private", "sensitive URL"))


@pytest.mark.parametrize("probe_first", [True, False])
def test_recovery_is_limited_to_one_reconnect_per_generation(monkeypatch, probe_first):
    methods = []

    def handler(incoming):
        methods.append(incoming.method)
        if methods == ["GET", "GET"]:
            return httpx.Response(401)
        fail_setup(incoming, ConnectionResetError())

    intercept_clients(monkeypatch, handler)
    reader = adapter(tls_mode="tls12_fallback" if probe_first else "auto")
    with pytest.raises(BackendError) as caught:
        reader.generate(request())
    assert methods == (["GET", "GET", "POST"] if probe_first else ["POST", "POST"])
    assert caught.value.attempts == 1 and caught.value.confirmed_not_sent


@pytest.mark.parametrize("mode", ["auto", "tls12_fallback"])
@pytest.mark.parametrize("cause", [ssl.SSLCertVerificationError, PermissionError])
def test_permanent_error_never_reconnects_even_with_normal_retries(monkeypatch, mode, cause):
    calls = []

    def handler(incoming):
        calls.append(incoming.method)
        fail_setup(incoming, cause(1, "private configuration"))

    intercept_clients(monkeypatch, handler)
    with pytest.raises(BackendError) as caught:
        adapter(tls_mode=mode, max_attempts=3).generate(request())
    assert len(calls) == 1 and not caught.value.retryable
    assert caught.value.http_diagnostics["request_outcome"] == "not_sent"


@pytest.mark.parametrize("failure", [httpx.RemoteProtocolError, httpx.ConnectError])
def test_reconnect_followed_by_lost_body_keeps_unknown_outcome_locked(monkeypatch, tmp_path, failure):
    calls = []

    class Incomplete(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"choices":['
            raise failure("private response")

    def handler(incoming):
        calls.append(incoming.method)
        if len(calls) == 1:
            fail_setup(incoming, ssl.SSLEOFError(8, "private connection"))
        return httpx.Response(200, stream=Incomplete())

    intercept_clients(monkeypatch, handler)
    with pytest.raises(BackendError) as caught:
        adapter(tls_mode="auto", trace=RunTrace(tmp_path / "run")).generate(request())
    assert len(calls) == 2 and not caught.value.confirmed_not_sent
    assert caught.value.http_details == "http/chunk-0001.attempt-1.transport.json"
    assert (tmp_path / "run/http/chunk-0001.attempt-1.unsent.transport.json").exists()
    receipt = json.loads((tmp_path / "run" / caught.value.http_details).read_bytes())
    assert receipt["request_outcome"] == "unknown" and receipt["model_post_attempts"] == 1
    assert receipt["connection_observation"]["headers_received"]
    assert not receipt["connection_observation"]["body_complete"]


@pytest.mark.parametrize("failure", [httpx.ReadTimeout, httpx.WriteError, httpx.RemoteProtocolError,
                                     httpx.ConnectError])
def test_no_extra_connection_without_proof_that_nothing_was_sent(monkeypatch, failure):
    calls = []

    def handler(incoming):
        calls.append(incoming.method)
        raise failure("private")

    intercept_clients(monkeypatch, handler)
    with pytest.raises(BackendError):
        adapter(tls_mode="auto").generate(request())
    assert calls == ["POST"]


def test_reconnect_requires_explicit_boolean(monkeypatch):
    calls = []

    def handler(incoming):
        calls.append(incoming.method)
        fail_setup(incoming, ConnectionResetError())

    intercept_clients(monkeypatch, handler)
    with pytest.raises(ConfigurationError):
        OpenAICompatibleBackend("https://models.example/v1", "synthetic", retry_unsent="false")
    with pytest.raises(BackendError):
        OpenAICompatibleBackend("https://models.example/v1", "synthetic").generate(request())
    assert calls == ["GET"]
