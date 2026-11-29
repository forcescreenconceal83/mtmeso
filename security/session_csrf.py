# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException, Request, status

from config.settings import settings
from security.key_manager import key_manager


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()


def generate_session_token() -> tuple[str, str]:
    raw = secrets.token_urlsafe(32)
    return raw, hash_session_token(raw)


def compute_ua_fingerprint(user_agent: str) -> str:
    norm = (user_agent or "unknown").strip()[:256]
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def verify_session_fingerprint(stored_fingerprint: str, current_user_agent: str) -> bool:
    if not stored_fingerprint:
        return True
    current_fp = compute_ua_fingerprint(current_user_agent)
    return hmac.compare_digest(stored_fingerprint, current_fp)


def derive_csrf_token(session_token_hash: str, stored_csrf: str = "") -> str:
    if stored_csrf:
        return stored_csrf
    return hmac.new(
        key_manager.csrf_key,
        session_token_hash.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_csrf_header(expected_csrf: str, provided_csrf: str | None) -> bool:
    clean_expected = (expected_csrf or "").strip()
    clean_provided = (provided_csrf or "").strip()
    if not clean_expected or not clean_provided:
        return False
    return hmac.compare_digest(clean_expected, clean_provided)


def _validated_ip_literal(token: str) -> str | None:
    clean = (token or "").strip()
    if not clean:
        return None
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1].strip()
    try:
        return str(ipaddress.ip_address(clean))
    except ValueError:
        return None


def extract_client_ip(request: Request) -> str:
    if request.client is None or not request.client.host:
        return "0.0.0.0"
    direct = request.client.host.strip()
    if direct in ("127.0.0.1", "::1", "localhost"):
        forwarded = (request.headers.get("X-Forwarded-For") or "").strip()
        if forwarded:
            hops = [h.strip() for h in forwarded.split(",") if h.strip()]
            if hops:
                valid_hop = _validated_ip_literal(hops[-1])
                if valid_hop is not None:
                    return valid_hop
        real_ip = (request.headers.get("X-Real-IP") or "").strip()
        if real_ip:
            valid_real = _validated_ip_literal(real_ip)
            if valid_real is not None:
                return valid_real
        if direct.lower() == "localhost":
            return "127.0.0.1"
    valid_direct = _validated_ip_literal(direct)
    return valid_direct if valid_direct is not None else direct[:64]


def get_client_ip(request: Request) -> str:
    return extract_client_ip(request)


def extract_session_credentials(request: Request) -> tuple[str | None, bool]:
    cookie_tok = request.cookies.get("cortex_session")
    if cookie_tok:
        return cookie_tok.strip(), False
    auth_hdr = (request.headers.get("Authorization") or "").strip()
    if auth_hdr.startswith("Bearer "):
        return auth_hdr[7:].strip(), True
    return None, False


def is_origin_allowed(
    origin_or_referer: str,
    host_header: str = "",
    request_scheme: str = "",
) -> bool:
    raw = (origin_or_referer or "").strip()
    if not raw:
        return True
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    netloc = (parsed.netloc or "").lower()
    if scheme not in ("http", "https") or not netloc:
        return False

    req_sch = (request_scheme or "").strip().lower()
    if req_sch == "https" and scheme != "https":
        return False
    if req_sch and req_sch not in ("http", "https") and scheme != req_sch:
        return False

    candidate = f"{scheme}://{netloc}"
    allowed = [o.lower() for o in settings.ALLOWED_ORIGINS if o]
    if candidate in allowed:
        return True
    clean_host = (host_header or "").strip().lower()
    if clean_host and netloc == clean_host:
        if not req_sch or scheme == req_sch or (req_sch == "http" and scheme == "https"):
            return True
    return False


def enforce_csrf_protection(
    request: Request,
    session_row: dict[str, Any],
    is_bearer_auth: bool = False,
) -> None:
    if request.method.upper() not in ("POST", "PUT", "DELETE", "PATCH"):
        return

    sec_fetch_site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Requisição cross-site bloqueada pela blindagem CSRF.",
        )

    req_scheme = request.url.scheme.lower() if request.url and request.url.scheme else "http"
    if request.client is not None and request.client.host in ("127.0.0.1", "::1", "localhost"):
        xf_proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if xf_proto in ("http", "https"):
            req_scheme = xf_proto

    host_hdr = request.headers.get("host", "")
    origin_hdr = request.headers.get("Origin", "")
    referer_hdr = request.headers.get("Referer", "")

    if origin_hdr and not is_origin_allowed(origin_hdr, host_hdr, request_scheme=req_scheme):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Origin não autorizado (CSRF).",
        )
    if not origin_hdr and referer_hdr and not is_origin_allowed(
        referer_hdr,
        host_hdr,
        request_scheme=req_scheme,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Referer não autorizado (CSRF).",
        )

    expected_csrf = derive_csrf_token(
        str(session_row.get("token_sha256", "")),
        str(session_row.get("csrf_token", "")),
    )
    provided_csrf = (request.headers.get("X-CSRF-Token") or "").strip()

    if not is_bearer_auth:
        if not provided_csrf or not hmac.compare_digest(provided_csrf, expected_csrf):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Token CSRF obrigatório ausente ou inválido.",
            )
    elif provided_csrf and not hmac.compare_digest(provided_csrf, expected_csrf):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token CSRF inválido.",
        )
