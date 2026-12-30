"""Loopback-only default with mandatory API token guard for non-local exposure."""
from __future__ import annotations

import hmac
import os

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
TEST_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "testclient"})
EXEMPT_PATHS = frozenset({"/healthz"})


def is_loopback_host(host: str | None) -> bool:
    normalized = str(host or "").strip().lower()
    return normalized in LOOPBACK_HOSTS


def validate_bind_security(host: str | None, token: str | None) -> None:
    """Refuse to start bound to a non-loopback interface without an API token."""
    effective_host = str(host or "127.0.0.1").strip() or "127.0.0.1"
    if not is_loopback_host(effective_host) and not str(token or "").strip():
        raise RuntimeError(
            f"Refusing to bind non-loopback host '{effective_host}' without CASE_WORKBENCH_API_TOKEN"
        )


def _extract_token(request: Request) -> str:
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return request.headers.get("x-api-token", "").strip()


class LocalTokenMiddleware(BaseHTTPMiddleware):
    """Enforce CASE_WORKBENCH_API_TOKEN whenever configured or accessed non-locally."""

    async def dispatch(self, request: Request, call_next):
        if request.method == "OPTIONS" or request.url.path in EXEMPT_PATHS:
            return await call_next(request)

        configured_token = os.environ.get("CASE_WORKBENCH_API_TOKEN", "").strip()
        if configured_token:
            provided = _extract_token(request)
            if not provided or not hmac.compare_digest(provided, configured_token):
                return JSONResponse(
                    {"detail": "invalid or missing API token"},
                    status_code=401,
                )
            return await call_next(request)

        forwarded_for = request.headers.get("x-forwarded-for", "").strip()
        client_host = (request.client.host if request.client else "").strip().lower()
        if forwarded_for or (client_host and client_host not in TEST_LOCAL_HOSTS):
            return JSONResponse(
                {"detail": "non-local access requires CASE_WORKBENCH_API_TOKEN"},
                status_code=403,
            )
        return await call_next(request)
