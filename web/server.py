from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from config.settings import settings
from engine.custody_sync import CustodyReconciler
from engine.orchestrator import CortexOrchestrator
from engine.panic_service import PanicService
from security.rate_limit import bi_api_limiter
from security.session_csrf import extract_session_credentials, get_client_ip
from storage.audit_repo import AuditRepository
from storage.bi_tokens_repo import BiTokensRepository
from storage.connection import DatabaseConnection
from storage.users_repo import UsersRepository
from web.dependencies import (
    is_allowed_mobile_read_request,
    is_bi_token,
    is_mobile_token,
    is_scoped_token,
)
from web.routers import ALL_ROUTERS

STATIC_DIR = Path(__file__).resolve().parent / "static"

_CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self' ws: wss:; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


class _BodyLimitExceeded(Exception):
    pass


class MaxBodySizeMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max(1024, int(max_bytes))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        for header_name, header_val in scope.get("headers", []):
            if header_name.lower() == b"content-length":
                try:
                    declared = int(header_val.decode("latin1").strip())
                except ValueError:
                    resp = JSONResponse(
                        status_code=400,
                        content={"detail": "Cabeçalho Content-Length inválido."},
                    )
                    await resp(scope, receive, send)
                    return
                if declared > self.max_bytes:
                    resp = JSONResponse(
                        status_code=413,
                        content={
                            "detail": f"Corpo da requisição excede o limite máximo de {self.max_bytes} bytes."
                        },
                    )
                    await resp(scope, receive, send)
                    return

        received_bytes = 0
        response_started = False

        async def _limited_receive() -> Message:
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"") or b""
                received_bytes += len(chunk)
                if received_bytes > self.max_bytes:
                    raise _BodyLimitExceeded()
            return message

        async def _tracked_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, _limited_receive, _tracked_send)
        except _BodyLimitExceeded:
            if not response_started:
                resp = JSONResponse(
                    status_code=413,
                    content={
                        "detail": f"Corpo em stream excede o limite máximo de {self.max_bytes} bytes."
                    },
                )
                await resp(scope, receive, send)


def _has_authenticated_browser_session(request: Request, db: DatabaseConnection) -> bool:
    raw_token, _ = extract_session_credentials(request)
    if not raw_token or is_scoped_token(raw_token):
        return False
    users_repo = UsersRepository(db)
    sess, _ = users_repo.validate_session(
        raw_token,
        request.headers.get("User-Agent", ""),
        touch=False,
    )
    if sess is None:
        return False
    user = users_repo.get_by_id(int(sess["user_id"]))
    if user is None or not bool(user.get("is_active", 1)):
        return False
    if users_repo.is_invite_expired(user):
        return False
    if bool(user.get("must_change_password", 0)):
        return False
    return True


def _safe_owner_lookup(db: DatabaseConnection, token: str) -> tuple[int | None, int | None]:
    try:
        return BiTokensRepository(db).lookup_owner_for_audit(token)
    except Exception:
        return None, None


def create_web_app(
    orchestrator: CortexOrchestrator | None = None,
    db: DatabaseConnection | None = None,
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[Any]] | None = None,
) -> FastAPI:
    target_db = db or (orchestrator.db if orchestrator is not None else DatabaseConnection())

    app = FastAPI(
        title="Córtex IA B3",
        version=settings.VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    app.state.db = target_db
    app.state.orchestrator = orchestrator
    app.state.panic_service = (
        orchestrator.panic_service
        if orchestrator is not None
        else PanicService(db=target_db)
    )
    app.state.custody_reconciler = (
        orchestrator.custody_reconciler
        if orchestrator is not None
        else CustodyReconciler(db=target_db)
    )

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next: Any) -> Response:
        path = request.url.path
        method = request.method.upper()
        auth_hdr = (request.headers.get("Authorization") or "").strip()
        bearer_tok = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
        cookie_tok = (request.cookies.get("cortex_session") or "").strip()

        is_public_or_logout = (
            path == "/login"
            or path.startswith("/static/")
            or path == "/api/auth/logout"
        )
        is_browser_nav = is_public_or_logout or path == "/"

        bearer_is_bi = is_bi_token(bearer_tok)
        cookie_is_bi = is_bi_token(cookie_tok) and not is_browser_nav
        bearer_is_mob = is_mobile_token(bearer_tok)
        cookie_is_mob = is_mobile_token(cookie_tok) and not is_browser_nav

        blocked_response: Response | None = None
        if (bearer_is_bi or cookie_is_bi) and not path.startswith("/api/bi/v1/") and not is_public_or_logout:
            active_db = getattr(request.app.state, "db", None) or target_db
            ip_addr = get_client_ip(request)
            offending = bearer_tok if bearer_is_bi else cookie_tok
            locked_viol, _ = bi_api_limiter.hit(f"bi_viol:{ip_addr}")
            if not locked_viol:
                actor_uid, target_wid = _safe_owner_lookup(active_db, offending)
                AuditRepository(active_db).record_event(
                    event_type="BI_TOKEN_SCOPE_VIOLATION",
                    actor_user_id=actor_uid,
                    target_wallet_id=target_wid,
                    ip_address=ip_addr,
                    details={
                        "path": path,
                        "method": method,
                        "token_prefix": offending[:14],
                    },
                )
            blocked_response = JSONResponse(
                status_code=403,
                content={
                    "detail": "Tokens BI possuem acesso estritamente somente-leitura em /api/bi/v1/*."
                },
            )
        elif bearer_is_mob or cookie_is_mob:
            mob_allowed = (
                is_allowed_mobile_read_request(method, path)
                or (method == "POST" and path == "/api/auth/logout")
                or path == "/login"
                or path.startswith("/static/")
            )
            if not mob_allowed:
                active_db = getattr(request.app.state, "db", None) or target_db
                ip_addr = get_client_ip(request)
                offending_mob = bearer_tok if bearer_is_mob else cookie_tok
                locked_viol, _ = bi_api_limiter.hit(f"mob_viol:{ip_addr}")
                if not locked_viol:
                    actor_uid, target_wid = _safe_owner_lookup(active_db, offending_mob)
                    AuditRepository(active_db).record_event(
                        event_type="BI_TOKEN_SCOPE_VIOLATION",
                        actor_user_id=actor_uid,
                        target_wallet_id=target_wid,
                        ip_address=ip_addr,
                        details={
                            "path": path,
                            "method": method,
                            "token_prefix": offending_mob[:14],
                            "scope": "mobile_read_only",
                        },
                    )
                blocked_response = JSONResponse(
                    status_code=403,
                    content={
                        "detail": "Tokens Mobile possuem acesso estritamente somente-leitura nas rotas de monitoramento."
                    },
                )

        if blocked_response is not None:
            response = blocked_response
        else:
            response = await call_next(request)

        response.headers["Content-Security-Policy"] = _CSP_POLICY
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if settings.COOKIE_SECURE:
            response.headers["Strict-Transport-Security"] = (
                "max-age=63072000; includeSubDomains; preload"
            )
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        elif path in ("/", "/login"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    app.add_middleware(MaxBodySizeMiddleware, max_bytes=settings.MAX_REQUEST_BODY_BYTES)

    for rtr in ALL_ROUTERS:
        app.include_router(rtr)

    @app.get("/login", include_in_schema=False)
    def serve_login_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "login.html", media_type="text/html")

    @app.get("/", include_in_schema=False)
    def serve_cockpit_index(request: Request) -> Response:
        active_db = getattr(request.app.state, "db", None) or target_db
        if not _has_authenticated_browser_session(request, active_db):
            return RedirectResponse(url="/login", status_code=302)
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html")

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    return app
