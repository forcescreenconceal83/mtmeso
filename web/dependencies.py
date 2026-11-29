# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

from dataclasses import dataclass, field
import hmac
from typing import Any

from fastapi import Depends, HTTPException, Request, status

import security.bi_tokens as bi_tokens_mod
from security.rate_limit import bi_api_limiter, mutation_api_limiter
from security.session_csrf import (
    derive_csrf_token,
    enforce_csrf_protection,
    extract_session_credentials,
    get_client_ip,
)
from security.step_up import step_up_manager
from storage.audit_repo import AuditRepository
from storage.bi_tokens_repo import BiTokensRepository
from storage.connection import DatabaseConnection
from storage.users_repo import UsersRepository
from storage.wallets_repo import WalletsRepository

MOBILE_ALLOWED_READ_PATHS: frozenset[str] = frozenset(
    {
        "/api/auth/me",
        "/api/wallets",
        "/api/status",
        "/api/capital/summary",
        "/api/trades",
        "/api/equity_curve",
        "/api/decisions",
        "/api/logs",
        "/api/system/state",
    }
)


def is_bi_token(raw_token: str | None) -> bool:
    tok = (raw_token or "").strip()
    if not tok:
        return False
    checker = getattr(bi_tokens_mod, "is_bi_bearer_token", None)
    if callable(checker):
        return bool(checker(tok))
    return tok.startswith("ctx_bi_")


def is_mobile_token(raw_token: str | None) -> bool:
    tok = (raw_token or "").strip()
    if not tok:
        return False
    checker = getattr(bi_tokens_mod, "is_mobile_bearer_token", None)
    if callable(checker):
        return bool(checker(tok))
    return tok.startswith("ctx_mob_")


def is_scoped_token(raw_token: str | None) -> bool:
    tok = (raw_token or "").strip()
    if not tok:
        return False
    checker = getattr(bi_tokens_mod, "is_scoped_read_token", None)
    if callable(checker):
        return bool(checker(tok))
    return is_bi_token(tok) or is_mobile_token(tok)


def is_allowed_mobile_read_request(method: str, path: str) -> bool:
    verb = (method or "").upper()
    if verb not in ("GET", "HEAD"):
        return False
    clean_path = path or ""
    if clean_path.startswith("/api/bi/v1/"):
        return True
    return clean_path in MOBILE_ALLOWED_READ_PATHS


def _safe_lookup_token_owner(
    bi_repo: BiTokensRepository,
    raw_token: str,
) -> tuple[int | None, int | None]:
    try:
        return bi_repo.lookup_owner_for_audit(raw_token)
    except Exception:
        return None, None


@dataclass
class AuthContext:
    user: dict[str, Any]
    session: dict[str, Any]
    csrf_token: str
    active_wallet: dict[str, Any] | None
    is_luke_admin: bool
    ip_address: str
    db: DatabaseConnection | None = field(default=None, repr=False)
    raw_token: str = field(default="", repr=False)
    scoped_wallet_id: int | None = None


def get_db(request: Request) -> DatabaseConnection:
    db_inst = getattr(request.app.state, "db", None)
    if isinstance(db_inst, DatabaseConnection):
        return db_inst
    created = DatabaseConnection()
    request.app.state.db = created
    return created


def sanitize_wallet(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    if "encrypted_connector_config" in out:
        enc_val = out.pop("encrypted_connector_config", "")
        out["has_encrypted_config"] = bool(enc_val)
    elif "has_encrypted_config" not in out:
        out["has_encrypted_config"] = False
    return out


def verify_csrf_header(expected_csrf: str, provided_csrf: str | None) -> None:
    clean_expected = (expected_csrf or "").strip()
    clean_provided = (provided_csrf or "").strip()
    if not clean_expected or not clean_provided or not hmac.compare_digest(clean_expected, clean_provided):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token CSRF obrigatório ausente ou inválido.",
        )


def _authenticate_mobile_read_context(
    request: Request,
    db: DatabaseConnection,
    mob_token: str,
    ip_address: str,
    enforce_password_gate: bool,
) -> AuthContext:
    method = request.method.upper()
    path = request.url.path
    bi_repo = BiTokensRepository(db)
    audit_repo = AuditRepository(db)
    wallets_repo = WalletsRepository(db)

    if not is_allowed_mobile_read_request(method, path):
        locked_viol, _ = bi_api_limiter.hit(f"mob_viol:{ip_address}")
        if not locked_viol:
            actor_uid, target_wid = _safe_lookup_token_owner(bi_repo, mob_token)
            audit_repo.record_event(
                event_type="BI_TOKEN_SCOPE_VIOLATION",
                actor_user_id=actor_uid,
                target_wallet_id=target_wid,
                ip_address=ip_address,
                details={
                    "path": path,
                    "method": method,
                    "token_prefix": mob_token[:14],
                    "scope": "mobile_read_only",
                },
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tokens Mobile possuem acesso estritamente somente-leitura nas rotas de monitoramento.",
        )

    locked_rate, retry_sec = bi_api_limiter.hit(f"mob_tok:{mob_token[:14]}:{ip_address}")
    if locked_rate:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Limite de consultas Mobile atingido. Aguarde {retry_sec}s.",
        )

    auth_res = bi_repo.authenticate_key(mob_token, ip_address)
    if isinstance(auth_res, tuple):
        key_row, reason = auth_res
    else:
        key_row = auth_res
        reason = "ok" if key_row is not None else "invalid"

    if key_row is None:
        locked_fail, _ = bi_api_limiter.hit(f"mob_fail:{ip_address}")
        if not locked_fail:
            actor_uid, target_wid = _safe_lookup_token_owner(bi_repo, mob_token)
            audit_repo.record_event(
                event_type="BI_TOKEN_AUTH_FAILED",
                actor_user_id=actor_uid,
                target_wallet_id=target_wid,
                ip_address=ip_address,
                details={
                    "path": path,
                    "reason": str(reason),
                    "token_prefix": mob_token[:14],
                },
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token Mobile inválido, revogado ou expirado.",
        )

    user = key_row.get("user")
    if not isinstance(user, dict):
        user = UsersRepository(db).get_by_id(int(key_row["user_id"]))
    if user is None or not bool(user.get("is_active", 1)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Conta inativa ou revogada.",
        )

    if enforce_password_gate and bool(user.get("must_change_password", 0)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "MUST_CHANGE_PASSWORD",
                "message": "Alteração obrigatória de senha pendente no primeiro acesso.",
            },
        )

    uid = int(user["id"])
    raw_scoped_wid = key_row.get("wallet_id")
    scoped_wid = int(raw_scoped_wid) if raw_scoped_wid is not None else None
    active_wallet = (
        wallets_repo.get_owned_wallet(uid, scoped_wid)
        if scoped_wid is not None
        else wallets_repo.get_default_or_first_wallet(uid)
    )
    eff_wid = int(active_wallet["id"]) if active_wallet is not None else scoped_wid

    return AuthContext(
        user=user,
        session={
            "active_wallet_id": eff_wid,
            "token_sha256": "",
            "expires_at": key_row.get("expires_at"),
            "is_mobile_read_token": True,
        },
        csrf_token="",
        active_wallet=sanitize_wallet(active_wallet),
        is_luke_admin=UsersRepository.is_luke_owner(user),
        ip_address=ip_address,
        db=db,
        raw_token=mob_token,
        scoped_wallet_id=scoped_wid,
    )


def _build_auth_context(request: Request, enforce_password_gate: bool = True) -> AuthContext:
    db = get_db(request)
    users_repo = UsersRepository(db)
    wallets_repo = WalletsRepository(db)
    audit_repo = AuditRepository(db)

    ip_address = get_client_ip(request)
    user_agent = request.headers.get("User-Agent", "")
    auth_hdr = (request.headers.get("Authorization") or "").strip()
    bearer_tok = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
    raw_token, _is_bearer = extract_session_credentials(request)

    if is_bi_token(bearer_tok) or is_bi_token(raw_token):
        offending_tok = bearer_tok if is_bi_token(bearer_tok) else (raw_token or "")
        locked_viol, _ = bi_api_limiter.hit(f"bi_viol:{ip_address}")
        if not locked_viol:
            actor_uid, target_wid = _safe_lookup_token_owner(BiTokensRepository(db), offending_tok)
            audit_repo.record_event(
                event_type="BI_TOKEN_SCOPE_VIOLATION",
                actor_user_id=actor_uid,
                target_wallet_id=target_wid,
                ip_address=ip_address,
                details={
                    "path": request.url.path,
                    "method": request.method.upper(),
                    "token_prefix": offending_tok[:14],
                },
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tokens BI possuem acesso estritamente somente-leitura em /api/bi/v1/*.",
        )

    if is_mobile_token(bearer_tok) or is_mobile_token(raw_token):
        mob_tok = bearer_tok if is_mobile_token(bearer_tok) else (raw_token or "")
        return _authenticate_mobile_read_context(
            request=request,
            db=db,
            mob_token=mob_tok,
            ip_address=ip_address,
            enforce_password_gate=enforce_password_gate,
        )

    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Autenticação necessária.",
        )

    is_passive = str(request.query_params.get("passive") or "").strip().lower() in ("1", "true", "yes")
    if request.url.path == "/api/auth/heartbeat":
        is_active = str(request.query_params.get("active") or "").strip().lower() in ("1", "true", "yes")
        touch = is_active and not is_passive
    else:
        touch = not is_passive

    session, reason = users_repo.validate_session(raw_token, user_agent, touch=touch)
    if session is None:
        if reason == "fingerprint_mismatch":
            audit_repo.record_event(
                event_type="SESSION_FINGERPRINT_MISMATCH",
                ip_address=ip_address,
                details={
                    "path": request.url.path,
                    "user_agent": user_agent[:120],
                },
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Sessão invalidada por divergência de dispositivo ou navegador.",
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sessão inválida ou expirada.",
        )

    uid = int(session["user_id"])
    user = users_repo.get_by_id(uid)
    if user is None or not bool(user.get("is_active", 1)):
        users_repo.revoke_session_by_raw_token(raw_token)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Conta inativa ou revogada.",
        )

    if users_repo.is_invite_expired(user):
        users_repo.revoke_session_by_raw_token(raw_token)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Senha temporária expirada. Solicite novo convite ao administrador Luke.",
        )

    csrf_token = derive_csrf_token(
        str(session.get("token_sha256", "")),
        str(session.get("csrf_token", "")),
    )

    if request.method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
        enforce_csrf_protection(request, session, is_bearer_auth=False)
        verify_csrf_header(csrf_token, request.headers.get("X-CSRF-Token"))
        locked, retry_sec = mutation_api_limiter.hit(f"mut:{uid}:{ip_address}")
        if locked:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Limite de requisições de escrita atingido. Aguarde {retry_sec}s.",
            )

    if enforce_password_gate and bool(user.get("must_change_password", 0)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "MUST_CHANGE_PASSWORD",
                "message": "Alteração obrigatória de senha pendente no primeiro acesso.",
            },
        )

    sess_wid = session.get("active_wallet_id")
    active_wallet = wallets_repo.get_owned_wallet(uid, int(sess_wid)) if sess_wid is not None else None
    if active_wallet is None:
        active_wallet = wallets_repo.get_default_or_first_wallet(uid)
        if active_wallet is not None:
            users_repo.set_session_active_wallet(
                str(session["token_sha256"]),
                uid,
                int(active_wallet["id"]),
            )
            session["active_wallet_id"] = int(active_wallet["id"])

    return AuthContext(
        user=user,
        session=session,
        csrf_token=csrf_token,
        active_wallet=sanitize_wallet(active_wallet),
        is_luke_admin=UsersRepository.is_luke_owner(user),
        ip_address=ip_address,
        db=db,
        raw_token=raw_token,
        scoped_wallet_id=None,
    )


def get_auth_context_allow_first_login(request: Request) -> AuthContext:
    return _build_auth_context(request, enforce_password_gate=False)


def get_current_context(request: Request) -> AuthContext:
    return _build_auth_context(request, enforce_password_gate=True)


def require_luke_admin(
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
) -> AuthContext:
    if not UsersRepository.is_luke_owner(ctx.user):
        db = ctx.db or get_db(request)
        AuditRepository(db).record_event(
            event_type="UNAUTHORIZED_ADMIN_ATTEMPT",
            actor_user_id=int(ctx.user["id"]),
            ip_address=ctx.ip_address,
            details={
                "path": request.url.path,
                "method": request.method.upper(),
                "username": str(ctx.user.get("username", "")),
            },
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acesso exclusivo da conta administrativa Luke.",
        )
    return ctx


def require_step_up(
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
) -> AuthContext:
    sess_hash = str(ctx.session.get("token_sha256", ""))
    token = (request.headers.get("X-Step-Up-Token") or "").strip()
    valid = bool(
        sess_hash
        and step_up_manager.verify_token(
            token=token,
            user_id=int(ctx.user["id"]),
            session_token_hash=sess_hash,
        )
    )
    if not valid:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "STEP_UP_REQUIRED",
                "message": "Confirmação de segurança Step-Up necessária.",
            },
        )
    return ctx


def resolve_active_wallet(
    ctx: AuthContext,
    wallet_id: int | None = None,
    db: DatabaseConnection | None = None,
    require_exists: bool = True,
) -> dict[str, Any] | None:
    target_db = db or ctx.db or DatabaseConnection()
    wallets_repo = WalletsRepository(target_db)
    uid = int(ctx.user["id"])

    if ctx.scoped_wallet_id is not None and wallet_id is not None and int(wallet_id) != int(ctx.scoped_wallet_id):
        AuditRepository(target_db).record_event(
            event_type="BI_TOKEN_WALLET_IDOR_BLOCKED",
            actor_user_id=uid,
            target_wallet_id=int(wallet_id),
            ip_address=ctx.ip_address,
            details={
                "scoped_wallet_id": int(ctx.scoped_wallet_id),
                "requested_wallet_id": int(wallet_id),
            },
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Este token está restrito a outra carteira específica (Anti-IDOR).",
        )

    eff_wallet_id = wallet_id if wallet_id is not None else ctx.scoped_wallet_id
    if eff_wallet_id is not None:
        owned = wallets_repo.get_owned_wallet(uid, int(eff_wallet_id))
        if owned is None:
            AuditRepository(target_db).record_event(
                event_type="IDOR_BLOCKED",
                actor_user_id=uid,
                target_wallet_id=int(eff_wallet_id),
                ip_address=ctx.ip_address,
                details={"requested_wallet_id": int(eff_wallet_id)},
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Acesso negado à carteira solicitada (Anti-IDOR).",
            )
        return owned

    if ctx.active_wallet is not None:
        owned = wallets_repo.get_owned_wallet(uid, int(ctx.active_wallet["id"]))
        if owned is not None:
            return owned

    fallback = wallets_repo.get_default_or_first_wallet(uid)
    if fallback is None and require_exists:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Nenhuma carteira configurada para este usuário.",
        )
    return fallback
