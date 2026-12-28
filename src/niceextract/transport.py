"""Verified TLS compatibility and bounded, value-free transport diagnostics."""

from __future__ import annotations

import os
import re
import ssl
import math
from pathlib import Path
from typing import Any
from urllib.request import getproxies

import certifi
import httpx

from .errors import BackendError, ConfigurationError


TRANSPORT_FAILURE_LIMIT = 3


def service_failure(exc) -> bool:
    """A different packet cannot fix an access, billing or certificate error."""
    if not isinstance(exc, BackendError):
        return False
    if exc.status_code in {401, 402, 403} or exc.code in {
            "authentication_error", "billing_error", "permission_denied"}:
        return True
    details = exc.http_diagnostics or {}
    return any(cause.get("type") in {"SSLCertVerificationError", "PermissionError"}
               or cause.get("reason") == "CERTIFICATE_VERIFY_FAILED"
               for cause in details.get("causes", []) if isinstance(cause, dict))


def pause_after_failure(backend, streak: int) -> None:
    """Space independent work after an outage without replaying the failed POST."""
    if streak and getattr(backend, "retry_unsent", False) is True:
        pause = getattr(backend, "_pause", None)
        if callable(pause):
            pause(streak + 1)


def bounded_timeout(timeout: float | None = None, read_timeout: float | None = None) -> httpx.Timeout:
    """Omission selects bounded phase defaults, never an unlimited timeout."""
    for value in (timeout, read_timeout):
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                  or not math.isfinite(value) or not 0 < value <= 600):
            raise ConfigurationError("Timeouts must be greater than 0 and at most 600 seconds.")
    phases = ({"connect": 15.0, "read": 180.0, "write": 30.0, "pool": 15.0}
              if timeout is None else dict.fromkeys(("connect", "read", "write", "pool"), float(timeout)))
    if read_timeout is not None:
        phases["read"] = float(read_timeout)
    return httpx.Timeout(**phases)


def exception_chain(exc: BaseException) -> list[BaseException]:
    result = []
    current: BaseException | None = exc
    while current is not None and all(current is not item for item in result) and len(result) < 8:
        result.append(current)
        current = current.__cause__ or current.__context__
    return result


def tls_fallback_reason(exc: BaseException, *, policy: str = "auto_fallback") -> str | None:
    """Return an allowlisted SSL reason; never infer one from exception text."""
    reasons = {"SSLV3_ALERT_BAD_RECORD_MAC", "DECRYPTION_FAILED_OR_BAD_RECORD_MAC"}
    if policy == "tls12_fallback":
        reasons |= {"TLSV1_ALERT_PROTOCOL_VERSION", "UNSUPPORTED_PROTOCOL", "SSLV3_ALERT_HANDSHAKE_FAILURE"}
    elif policy != "auto_fallback":
        return None
    chain = exception_chain(exc)
    if any(isinstance(item, (ssl.SSLCertVerificationError, httpx.ProxyError, httpx.TimeoutException,
                             httpx.RemoteProtocolError)) or
           isinstance(item, ssl.SSLError) and getattr(item, "reason", None) == "CERTIFICATE_VERIFY_FAILED"
           for item in chain):
        return None
    return next((item.reason for item in chain if isinstance(item, ssl.SSLError)
                 and getattr(item, "reason", None) in reasons), None)


def tls_fallback_allowed(exc: BaseException) -> bool:
    """Preserve the original auto-first policy's MAC-only fallback rule."""
    return tls_fallback_reason(exc) is not None


def connection_signature(base_url: str, mode: str, transport: object) -> tuple:
    """Private cache identity; proxy/CA values must never enter diagnostics."""
    certificates = []
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        value = os.environ.get(name)
        try:
            stat = Path(value).stat() if value else None
        except OSError:
            stat = None
        certificates.append((value, (stat.st_mtime_ns, stat.st_size) if stat else None))
    return base_url, mode, id(transport), tuple(sorted(getproxies().items())), tuple(certificates)


def failed_before_send(exc: httpx.TransportError, observation: dict[str, Any] | None) -> bool:
    # An observed send or response overrides an apparent connection error.
    if not isinstance(exc, (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout)):
        return False
    if observation is not None and (
        observation["headers_received"] or observation["body_complete"]
        or any(observation["phase_seconds"][phase] is not None for phase in
               ("request_headers", "request_body", "response_headers", "response_body"))
    ):
        return False
    return not any(isinstance(item, (httpx.ProxyError, httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError,
                                     httpx.ReadTimeout, httpx.WriteTimeout))
                   for item in exception_chain(exc))


def safe_to_retry(exc: httpx.TransportError, observation: dict[str, Any] | None = None) -> bool:
    return failed_before_send(exc, observation) and not any(
        isinstance(item, (ssl.SSLCertVerificationError, PermissionError))
        or isinstance(item, ssl.SSLError) and getattr(item, "reason", None) == "CERTIFICATE_VERIFY_FAILED"
        for item in exception_chain(exc))


def reconnect_before_send(exc: httpx.TransportError, observation: dict[str, Any]) -> bool:
    """Require an observed TCP/TLS failure before spending the one extra connection attempt."""
    if (observation["custom_transport"] or observation["failure_phase"] not in {"tcp_connect", "tls_handshake"}
            or not safe_to_retry(exc, observation)):
        return False
    # Retry interrupted connections with the same trust settings. TLS version
    # compatibility is handled separately by the unauthenticated probe.
    return all(not isinstance(item, ssl.SSLError) or isinstance(item, ssl.SSLEOFError)
               or getattr(item, "reason", None) == "UNEXPECTED_EOF_WHILE_READING"
               for item in exception_chain(exc))


def timeout_phase(exc: BaseException) -> str | None:
    for kind, phase in ((httpx.ConnectTimeout, "connect"), (httpx.ReadTimeout, "read"),
                        (httpx.WriteTimeout, "write"), (httpx.PoolTimeout, "pool")):
        if isinstance(exc, kind):
            return phase
    return None


def tls_context(mode: str) -> ssl.SSLContext | bool:
    """Keep HTTPX defaults in auto mode; never disable certificate validation."""
    if mode == "auto":
        return True
    if mode != "1.2":
        raise ConfigurationError("Resolve TLS policy before constructing its SSL context.")
    # Match HTTPX's certificate environment precedence, including enterprise CAs.
    if os.environ.get("SSL_CERT_FILE"):
        context = ssl.create_default_context(cafile=os.environ["SSL_CERT_FILE"])
    elif os.environ.get("SSL_CERT_DIR"):
        context = ssl.create_default_context(capath=os.environ["SSL_CERT_DIR"])
    else:
        context = ssl.create_default_context(cafile=certifi.where())
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    return context


def transport_details(exc: Exception, *, tls_mode: str, attempt: int) -> dict[str, Any]:
    """Keep exception types and numeric/TLS codes, never exception strings or URLs."""
    chain = []
    for current in exception_chain(exc):
        item: dict[str, Any] = {"type": type(current).__name__}
        for name in ("errno", "winerror", "verify_code"):
            value = getattr(current, name, None)
            if type(value) is int:
                item[name] = value
        reason = getattr(current, "reason", None)
        if isinstance(current, ssl.SSLError) and isinstance(reason, str) and re.fullmatch(r"[A-Z0-9_]{1,80}", reason):
            item["reason"] = reason
        chain.append(item)
    return {"diagnostic_status": "transport_failure", "attempt": attempt,
            "tls_mode": tls_mode, "certificate_verification": True, "causes": chain}
