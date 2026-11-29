from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field

from brokers.registry import list_available_connectors
from security.password import password_security
from security.step_up import step_up_manager
from storage.audit_repo import AuditRepository
from storage.bi_tokens_repo import BiTokensRepository
from storage.connection import DatabaseConnection
from storage.users_repo import UsersRepository
from storage.wallets_repo import WalletsRepository
from web.dependencies import (
    AuthContext,
    get_db,
    require_luke_admin,
    require_step_up,
)

router = APIRouter(
    prefix="/api/admin",
    tags=["luke_admin"],
    dependencies=[Depends(require_luke_admin)],
)


class AdminCreateUserPayload(BaseModel):
    username: str = Field(..., min_length=3, max_length=32)
    temporary_password: str | None = Field(default=None, max_length=128)
    invite_hours: int | None = Field(default=None, ge=1, le=168)
    create_initial_wallet: bool = False
    wallet_name: str | None = Field(default=None, max_length=64)
    connector_type: str | None = Field(default=None, max_length=32)
    initial_capital: float = Field(default=0.0, ge=0.0)


class AdminToggleActivePayload(BaseModel):
    is_active: bool | None = None


class AdminResetPasswordPayload(BaseModel):
    temporary_password: str | None = Field(default=None, max_length=128)
    invite_hours: int | None = Field(default=None, ge=1, le=168)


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


def _revoke_user_scoped_tokens(
    db: DatabaseConnection,
    target_user_id: int,
    only_mobile: bool = True,
) -> int:
    revoke_fn = getattr(BiTokensRepository(db), "revoke_all_for_user", None)
    if not callable(revoke_fn):
        return 0
    try:
        return int(revoke_fn(target_user_id, only_mobile=only_mobile) or 0)
    except TypeError:
        return int(revoke_fn(target_user_id) or 0)


@router.get("/users")
def admin_list_users(
    request: Request,
    ctx: AuthContext = Depends(require_luke_admin),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    users = UsersRepository(db).list_all_users_for_luke()
    return {"success": True, "users": users}


@router.post("/users")
def admin_create_user(
    payload: AdminCreateUserPayload,
    request: Request,
    ctx: AuthContext = Depends(require_luke_admin),
    _step_up: AuthContext = Depends(require_step_up),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    users_repo = UsersRepository(db)
    wallets_repo = WalletsRepository(db)
    audit_repo = AuditRepository(db)

    raw_temp = (payload.temporary_password or "").strip()
    if raw_temp:
        ok_pwd, msg_pwd = _validate_pwd_policy(raw_temp, username=payload.username)
        if not ok_pwd:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg_pwd)
        temp_password = raw_temp
    else:
        temp_password = password_security.generate_temporary_password(14)

    try:
        created = users_repo.create_standard_user(
            username=payload.username,
            temporary_password=temp_password,
            invite_hours=payload.invite_hours,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    initial_wallet: dict[str, Any] | None = None
    if payload.create_initial_wallet or payload.connector_type:
        ctype = (payload.connector_type or "clear_mt5").strip().lower()
        catalog_types = {c["connector_type"] for c in list_available_connectors()}
        if ctype not in catalog_types:
            ctype = "clear_mt5"
        w_name = (payload.wallet_name or f"Carteira {created['username']}").strip()
        initial_wallet = wallets_repo.create_wallet(
            user_id=int(created["id"]),
            name=w_name,
            connector_type=ctype,
            connector_config={},
            initial_capital=payload.initial_capital,
            is_ready_connector=False,
            make_default=True,
        )

    audit_repo.record_event(
        event_type="ADMIN_USER_CREATED",
        actor_user_id=int(ctx.user["id"]),
        ip_address=ctx.ip_address,
        details={
            "created_user_id": int(created["id"]),
            "username": str(created["username"]),
            "invite_expires_at": created.get("invite_expires_at"),
            "initial_wallet_created": initial_wallet is not None,
        },
    )
    return {
        "success": True,
        "user": {
            "id": int(created["id"]),
            "username": str(created["username"]),
            "is_active": bool(created.get("is_active", 1)),
            "must_change_password": bool(created.get("must_change_password", 1)),
            "invite_expires_at": created.get("invite_expires_at"),
        },
        "temporary_password": temp_password,
        "invite_expires_at": created.get("invite_expires_at"),
        "initial_wallet": initial_wallet,
    }


@router.post("/users/{target_user_id}/toggle-active")
def admin_toggle_user_active(
    target_user_id: int,
    request: Request,
    payload: AdminToggleActivePayload | None = None,
    ctx: AuthContext = Depends(require_luke_admin),
    _step_up: AuthContext = Depends(require_step_up),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    users_repo = UsersRepository(db)
    audit_repo = AuditRepository(db)

    target = users_repo.get_by_id(target_user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuário não encontrado.")

    desired = (
        (not bool(target.get("is_active", 1)))
        if (payload is None or payload.is_active is None)
        else bool(payload.is_active)
    )
    try:
        users_repo.set_user_active_status(target_user_id, desired)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if not desired:
        users_repo.revoke_all_user_sessions(target_user_id)
        step_up_manager.revoke_for_user(target_user_id)
        _revoke_user_scoped_tokens(db, target_user_id, only_mobile=False)

    audit_repo.record_event(
        event_type="ADMIN_USER_ACTIVE_TOGGLED",
        actor_user_id=int(ctx.user["id"]),
        ip_address=ctx.ip_address,
        details={
            "target_user_id": target_user_id,
            "username": str(target.get("username", "")),
            "is_active": desired,
        },
    )
    return {
        "success": True,
        "user_id": target_user_id,
        "is_active": desired,
    }


@router.post("/users/{target_user_id}/reset-password")
def admin_reset_user_password(
    target_user_id: int,
    request: Request,
    payload: AdminResetPasswordPayload | None = None,
    ctx: AuthContext = Depends(require_luke_admin),
    _step_up: AuthContext = Depends(require_step_up),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    users_repo = UsersRepository(db)
    audit_repo = AuditRepository(db)

    target = users_repo.get_by_id(target_user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuário não encontrado.")

    target_uname = str(target.get("username", ""))
    raw_temp = (payload.temporary_password or "").strip() if payload else ""
    if raw_temp:
        ok_pwd, msg_pwd = _validate_pwd_policy(raw_temp, username=target_uname)
        if not ok_pwd:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg_pwd)
        temp_pwd = raw_temp
    else:
        temp_pwd = password_security.generate_temporary_password(14)

    inv_hours = payload.invite_hours if payload else None
    try:
        invite_exp = users_repo.admin_reset_user_password(
            target_user_id=target_user_id,
            temporary_password=temp_pwd,
            invite_hours=inv_hours,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    users_repo.revoke_all_user_sessions(target_user_id)
    step_up_manager.revoke_for_user(target_user_id)
    revoked_mob = _revoke_user_scoped_tokens(db, target_user_id, only_mobile=True)

    audit_repo.record_event(
        event_type="ADMIN_USER_PASSWORD_RESET",
        actor_user_id=int(ctx.user["id"]),
        ip_address=ctx.ip_address,
        details={
            "target_user_id": target_user_id,
            "username": target_uname,
            "invite_expires_at": invite_exp,
            "mobile_tokens_revoked": revoked_mob,
        },
    )
    return {
        "success": True,
        "user_id": target_user_id,
        "username": target_uname,
        "temporary_password": temp_pwd,
        "invite_expires_at": invite_exp,
    }


@router.post("/users/{target_user_id}/reset-2fa")
def admin_reset_user_2fa(
    target_user_id: int,
    request: Request,
    ctx: AuthContext = Depends(require_luke_admin),
    _step_up: AuthContext = Depends(require_step_up),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    users_repo = UsersRepository(db)
    audit_repo = AuditRepository(db)

    target = users_repo.get_by_id(target_user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuário não encontrado.")

    users_repo.save_user_totp(
        user_id=target_user_id,
        encrypted_secret="",
        recovery_codes_json="[]",
        enabled=False,
    )
    step_up_manager.revoke_for_user(target_user_id)
    if target_user_id != int(ctx.user["id"]):
        users_repo.revoke_all_user_sessions(target_user_id)

    audit_repo.record_event(
        event_type="ADMIN_USER_2FA_RESET",
        actor_user_id=int(ctx.user["id"]),
        ip_address=ctx.ip_address,
        details={
            "target_user_id": target_user_id,
            "username": str(target.get("username", "")),
        },
    )
    return {
        "success": True,
        "user_id": target_user_id,
        "totp_enabled": False,
    }


@router.get("/audit/verify")
def admin_verify_audit_chain(
    request: Request,
    ctx: AuthContext = Depends(require_luke_admin),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    result = AuditRepository(db).verify_integrity()
    return {
        "success": True,
        "integrity": result,
        **result,
    }


@router.get("/audit/events")
def admin_list_audit_events(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    wallet_id: int | None = Query(default=None),
    actor_user_id: int | None = Query(default=None),
    ctx: AuthContext = Depends(require_luke_admin),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    events = AuditRepository(db).list_events(
        limit=limit,
        wallet_id=wallet_id,
        actor_user_id=actor_user_id,
    )
    return {"success": True, "events": events}


@router.get("/audit/export")
def admin_export_audit_events(
    request: Request,
    format: str = Query(default="json", max_length=16),
    limit: int = Query(default=5000, ge=1, le=50000),
    since_iso: str | None = Query(default=None, max_length=64),
    ctx: AuthContext = Depends(require_luke_admin),
) -> Response:
    db = ctx.db or get_db(request)
    audit_repo = AuditRepository(db)
    iter_fn = getattr(audit_repo, "iter_events_for_export", None)
    if callable(iter_fn):
        events = list(iter_fn(limit=limit, since_iso=since_iso))
    else:
        raw_events = audit_repo.list_events(limit=min(limit, 500))
        if since_iso:
            events = [
                ev
                for ev in raw_events
                if str(ev.get("timestamp") or ev.get("created_at") or "") >= since_iso
            ]
        else:
            events = raw_events

    integrity = audit_repo.verify_integrity()
    fmt = (format or "json").strip().lower()
    if fmt == "jsonl":
        lines = [json.dumps(ev, ensure_ascii=False) for ev in events]
        body_bytes = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
        return Response(
            content=body_bytes,
            media_type="application/x-ndjson; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="cortex_security_audit.jsonl"',
                "Cache-Control": "no-store",
            },
        )

    payload = {
        "success": True,
        "exported_count": len(events),
        "integrity": integrity,
        "events": events,
    }
    body_bytes = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return Response(
        content=body_bytes,
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="cortex_security_audit.json"',
            "Cache-Control": "no-store",
        },
    )
