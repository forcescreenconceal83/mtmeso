# free signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from security.password import password_security
from security.rate_limit import step_up_limiter
from security.step_up import step_up_manager
from security.totp_mfa import render_qr_svg_offline, totp_manager
from security.wallet_crypto import wallet_crypto
from storage.audit_repo import AuditRepository
from storage.bi_tokens_repo import BiTokensRepository
from storage.users_repo import UsersRepository
from web.dependencies import (
    AuthContext,
    get_current_context,
    get_db,
    require_step_up,
)

router = APIRouter(prefix="/api/security", tags=["security"])
_COMPACT_CODE_RE = re.compile(r"[\s\-]+")


class TotpEnablePayload(BaseModel):
    code: str = Field(default="", max_length=16)
    totp_code: str = Field(default="", max_length=16)


class PasswordChangePayload(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=1, max_length=256)
    confirm_password: str | None = Field(default=None, max_length=256)
    totp_code: str | None = Field(default=None, max_length=16)


class StepUpPayload(BaseModel):
    password: str = Field(..., min_length=1, max_length=256)
    totp_code: str | None = Field(default=None, max_length=16)
    recovery_code: str | None = Field(default=None, max_length=32)


def _validate_pwd_policy(password: str, username: str = "") -> tuple[bool, str]:
    try:
        ok, msg = password_security.validate_password_policy(password, username=username)
    except TypeError:
        return password_security.validate_password_policy(password)
    if ok or not username:
        return ok, msg
    base_ok, base_msg = password_security.validate_password_policy(password)
    if not base_ok:
        return False, base_msg
    uname_clean = username.strip()
    if len(uname_clean) >= 3:
        rem = re.sub(re.escape(uname_clean), "", password or "", flags=re.IGNORECASE).strip()
        rem_cats = sum(
            [
                any(c.islower() for c in rem),
                any(c.isupper() for c in rem),
                any(c.isdigit() for c in rem),
                any(not c.isalnum() for c in rem),
            ]
        )
        if len(rem) >= 8 and rem_cats >= 4:
            return True, "OK"
    return False, msg


@router.post("/totp/setup")
def totp_setup_endpoint(
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    users_repo = UsersRepository(db)
    audit_repo = AuditRepository(db)
    uid = int(ctx.user["id"])

    if bool(ctx.user.get("totp_enabled", 0)):
        require_step_up(request, ctx)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="O 2FA TOTP já está ativo. Desative-o antes de gerar uma nova chave.",
        )

    secret = totp_manager.generate_secret()
    otpauth_uri = totp_manager.build_provisioning_uri(secret, str(ctx.user["username"]))
    qr_svg = render_qr_svg_offline(otpauth_uri)
    recovery_codes, recovery_codes_json = totp_manager.generate_recovery_codes()
    encrypted_secret = wallet_crypto.encrypt_totp_secret(uid, secret)

    users_repo.save_user_totp(
        user_id=uid,
        encrypted_secret=encrypted_secret,
        recovery_codes_json=recovery_codes_json,
        enabled=False,
    )
    audit_repo.record_event(
        event_type="TOTP_SETUP_INITIATED",
        actor_user_id=uid,
        ip_address=ctx.ip_address,
    )
    return {
        "success": True,
        "secret": secret,
        "otpauth_uri": otpauth_uri,
        "qr_svg": qr_svg,
        "recovery_codes": recovery_codes,
    }


@router.post("/totp/enable")
def totp_enable_endpoint(
    payload: TotpEnablePayload,
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    users_repo = UsersRepository(db)
    audit_repo = AuditRepository(db)
    uid = int(ctx.user["id"])

    fresh_user = users_repo.get_by_id(uid)
    if fresh_user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuário não encontrado.")

    enc_secret = str(fresh_user.get("encrypted_totp_secret") or "")
    rec_json = str(fresh_user.get("recovery_codes_json") or "[]")
    if not enc_secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Inicie a configuração do 2FA primeiro em /api/security/totp/setup.",
        )

    clean_code = _COMPACT_CODE_RE.sub("", (payload.code or payload.totp_code or "").strip())
    try:
        secret = wallet_crypto.decrypt_totp_secret(uid, enc_secret)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Chave TOTP pendente inválida. Gere um novo QR Code.",
        ) from exc

    if not totp_manager.verify_code(uid, secret, clean_code):
        audit_repo.record_event(
            event_type="TOTP_ENABLE_FAILED",
            actor_user_id=uid,
            ip_address=ctx.ip_address,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Código TOTP de 6 dígitos inválido. Verifique o relógio do autenticador.",
        )

    users_repo.save_user_totp(
        user_id=uid,
        encrypted_secret=enc_secret,
        recovery_codes_json=rec_json,
        enabled=True,
    )
    audit_repo.record_event(
        event_type="TOTP_ENABLED",
        actor_user_id=uid,
        ip_address=ctx.ip_address,
    )
    return {"success": True, "totp_enabled": True}


@router.post("/totp/disable")
def totp_disable_endpoint(
    request: Request,
    ctx: AuthContext = Depends(require_step_up),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    users_repo = UsersRepository(db)
    audit_repo = AuditRepository(db)
    uid = int(ctx.user["id"])

    users_repo.save_user_totp(
        user_id=uid,
        encrypted_secret="",
        recovery_codes_json="[]",
        enabled=False,
    )
    step_up_manager.revoke_for_user(uid)
    audit_repo.record_event(
        event_type="TOTP_DISABLED",
        actor_user_id=uid,
        ip_address=ctx.ip_address,
    )
    return {"success": True, "totp_enabled": False}


@router.post("/password/change")
def change_password_endpoint(
    payload: PasswordChangePayload,
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    users_repo = UsersRepository(db)
    audit_repo = AuditRepository(db)
    uid = int(ctx.user["id"])
    uname = str(ctx.user.get("username", ""))

    if payload.confirm_password is not None and payload.new_password != payload.confirm_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A confirmação da nova senha não coincide.",
        )

    cur_ok = password_security.verify_password(
        payload.current_password,
        str(ctx.user.get("password_hash", "")),
        str(ctx.user.get("salt", "")),
    )
    if not cur_ok:
        audit_repo.record_event(
            event_type="PASSWORD_CHANGE_FAILED_CURRENT",
            actor_user_id=uid,
            ip_address=ctx.ip_address,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Senha atual incorreta.",
        )

    if bool(ctx.user.get("totp_enabled", 0)):
        step_tok = (request.headers.get("X-Step-Up-Token") or "").strip()
        has_valid_step_up = step_up_manager.verify_token(
            step_tok,
            uid,
            str(ctx.session.get("token_sha256", "")),
        )
        if not has_valid_step_up:
            totp_code = _COMPACT_CODE_RE.sub("", (payload.totp_code or "").strip())
            try:
                secret = wallet_crypto.decrypt_totp_secret(
                    uid,
                    str(ctx.user.get("encrypted_totp_secret", "")),
                )
            except Exception:
                secret = ""
            if not secret or not totp_manager.verify_code(uid, secret, totp_code):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Código 2FA TOTP obrigatório para alterar a senha.",
                )

    if payload.current_password == payload.new_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A nova senha deve ser diferente da senha atual.",
        )

    ok_policy, msg_policy = _validate_pwd_policy(payload.new_password, username=uname)
    if not ok_policy:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg_policy)

    users_repo.complete_first_login_password(uid, payload.new_password)
    revoked = users_repo.revoke_all_user_sessions(
        uid,
        keep_token_hash=str(ctx.session.get("token_sha256", "")),
    )
    step_up_manager.revoke_for_user(uid)

    revoked_mobile = 0
    revoke_mob_fn = getattr(BiTokensRepository(db), "revoke_all_for_user", None)
    if callable(revoke_mob_fn):
        try:
            revoked_mobile = int(revoke_mob_fn(uid, only_mobile=True) or 0)
        except TypeError:
            revoked_mobile = int(revoke_mob_fn(uid) or 0)

    audit_repo.record_event(
        event_type="PASSWORD_CHANGED",
        actor_user_id=uid,
        ip_address=ctx.ip_address,
        details={
            "other_sessions_revoked": revoked,
            "mobile_tokens_revoked": revoked_mobile,
        },
    )
    return {
        "success": True,
        "revoked_other_sessions": revoked,
        "revoked_mobile_tokens": revoked_mobile,
        "message": "Senha atualizada com sucesso.",
    }


@router.post("/step-up")
def step_up_endpoint(
    payload: StepUpPayload,
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    users_repo = UsersRepository(db)
    audit_repo = AuditRepository(db)
    uid = int(ctx.user["id"])
    lim_key = f"stepup:{uid}:{ctx.ip_address}"

    locked, retry_s = step_up_limiter.check(lim_key)
    if locked:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Confirmação Step-Up bloqueada temporariamente. Aguarde {retry_s}s.",
        )

    pwd_ok = password_security.verify_password(
        payload.password,
        str(ctx.user.get("password_hash", "")),
        str(ctx.user.get("salt", "")),
    )
    if not pwd_ok:
        step_up_limiter.hit(lim_key)
        audit_repo.record_event(
            event_type="STEP_UP_FAILED_PASSWORD",
            actor_user_id=uid,
            ip_address=ctx.ip_address,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Senha incorreta na confirmação Step-Up.",
        )

    if bool(ctx.user.get("totp_enabled", 0)):
        raw_totp = (payload.totp_code or "").strip()
        totp_code = _COMPACT_CODE_RE.sub("", raw_totp) if raw_totp else ""
        rec_code = (payload.recovery_code or "").strip()
        verified_2fa = False
        if totp_code:
            try:
                secret = wallet_crypto.decrypt_totp_secret(
                    uid,
                    str(ctx.user.get("encrypted_totp_secret", "")),
                )
            except Exception:
                secret = ""
            verified_2fa = bool(secret and totp_manager.verify_code(uid, secret, totp_code))
        elif rec_code:
            if users_repo.consume_user_recovery_code(uid, rec_code):
                verified_2fa = True

        if not verified_2fa:
            step_up_limiter.hit(lim_key)
            audit_repo.record_event(
                event_type="STEP_UP_FAILED_2FA",
                actor_user_id=uid,
                ip_address=ctx.ip_address,
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Código 2FA obrigatório ou inválido na confirmação Step-Up.",
            )

    step_up_limiter.reset(lim_key)
    grant = step_up_manager.issue_token(
        user_id=uid,
        session_token_hash=str(ctx.session.get("token_sha256", "")),
    )
    audit_repo.record_event(
        event_type="STEP_UP_GRANTED",
        actor_user_id=uid,
        ip_address=ctx.ip_address,
        details={"expires_in": grant["expires_in"]},
    )
    return {
        "success": True,
        "step_up_token": grant["step_up_token"],
        "expires_in": grant["expires_in"],
    }


@router.get("/sessions")
def list_sessions_endpoint(
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    sessions = UsersRepository(db).list_user_sessions(
        user_id=int(ctx.user["id"]),
        current_token_hash=str(ctx.session.get("token_sha256", "")),
    )
    return {"success": True, "sessions": sessions}


@router.post("/sessions/revoke-others")
def revoke_other_sessions_endpoint(
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    uid = int(ctx.user["id"])
    revoked = UsersRepository(db).revoke_all_user_sessions(
        user_id=uid,
        keep_token_hash=str(ctx.session.get("token_sha256", "")),
    )
    AuditRepository(db).record_event(
        event_type="OTHER_SESSIONS_REVOKED",
        actor_user_id=uid,
        ip_address=ctx.ip_address,
        details={"revoked_count": revoked},
    )
    return {"success": True, "revoked_count": revoked}
