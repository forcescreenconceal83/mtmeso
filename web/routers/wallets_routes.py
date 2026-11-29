from __future__ import annotations

import re
import threading
import time
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from brokers.registry import is_connector_ready, list_available_connectors
from config.settings import settings
from domain.b3_rules import get_brt_now
from domain.operational_guard import OperationalGuard, parse_iso_brt
from storage.audit_repo import AuditRepository
from storage.connection import DatabaseConnection
from storage.state_repo import StateRepository
from storage.users_repo import UsersRepository
from storage.wallets_repo import WalletsRepository
from wallets.capital_service import WalletCapitalService
from wallets.runtime_registry import discard_wallet_lock, get_wallet_lock, resolve_connector_for_wallet
from web.dependencies import (
    AuthContext,
    get_current_context,
    get_db,
    require_step_up,
    resolve_active_wallet,
    sanitize_wallet,
)

router = APIRouter(prefix="/api/wallets", tags=["wallets"])

_probe_cache_lock = threading.Lock()
_probe_cache: dict[int, tuple[float, dict[str, Any]]] = {}
_autosync_last_ts: dict[int, float] = {}
_BRIDGE_HOST_RE = re.compile(r"^[A-Za-z0-9.\-:]+$")
_AUTOSYNC_COOLDOWN_SEC = 30.0
_CACHE_PRUNE_TTL_SEC = 300.0
_PASSIVE_DISCONNECTED_REFRESH_SEC = 25.0


def _prune_probe_caches_locked(now_m: float) -> None:
    for wid, (ts_val, _payload) in list(_probe_cache.items()):
        if (now_m - ts_val) > _CACHE_PRUNE_TTL_SEC:
            _probe_cache.pop(wid, None)
    for wid, ts_sync in list(_autosync_last_ts.items()):
        if (now_m - ts_sync) > _CACHE_PRUNE_TTL_SEC:
            _autosync_last_ts.pop(wid, None)


def _sanitize_wallet_response(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    base = dict(row)
    repo_sanitizer = getattr(WalletsRepository, "sanitize_wallet", None)
    if callable(repo_sanitizer):
        base = dict(repo_sanitizer(base) or {})
    cleaned = sanitize_wallet(base) or {}
    cleaned.pop("encrypted_connector_config", None)
    cleaned.pop("connector_config_enc", None)
    return cleaned


def _invalidate_probe_cache(wallet_id: int) -> None:
    wid = int(wallet_id)
    with _probe_cache_lock:
        _probe_cache.pop(wid, None)
        _autosync_last_ts.pop(wid, None)


def _probe_live_broker_status(
    db: DatabaseConnection,
    wallets_repo: WalletsRepository,
    user_id: int,
    wallet_row: dict[str, Any],
    passive: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    if not settings.IS_PRODUCTION:
        return None, wallet_row
    ctype = str(wallet_row.get("connector_type") or "").strip().lower()
    if not is_connector_ready(ctype):
        return None, wallet_row
    op_mode = str(wallet_row.get("operational_mode") or "").upper()
    if op_mode == "PAUSED_UNCONFIGURED":
        return {
            "connected": False,
            "bridge_online": False,
            "login": "",
            "server": "",
            "message": "Carteira aguardando configuração inicial de credenciais.",
        }, wallet_row

    wid = int(wallet_row["id"])
    now_m = time.monotonic()

    with _probe_cache_lock:
        _prune_probe_caches_locked(now_m)
        cached = _probe_cache.get(wid)

    if passive:
        if cached is None:
            allow_passive_refresh = True
        else:
            age_sec = now_m - cached[0]
            was_connected = bool(cached[1].get("connected", False))
            allow_passive_refresh = (not was_connected) and (age_sec > _PASSIVE_DISCONNECTED_REFRESH_SEC)

        if not allow_passive_refresh and cached is not None:
            hc_p = cached[1]
            z_hint_p = (
                "No Portal da Clear, acesse Minha Conta > Controle de Garantia e aloque seu saldo (ex.: R$ 20,00) na garantia do MetaTrader 5. Depois clique em Sincronizar Saldo."
                if (
                    bool(hc_p.get("connected", False))
                    and float(wallet_row.get("free_cash") or 0.0) <= 0.0
                    and float(wallet_row.get("vault_reserve_cash") or 0.0) <= 0.0
                    and float(wallet_row.get("initial_capital") or 0.0) <= 0.0
                )
                else ""
            )
            return {
                "connected": bool(hc_p.get("connected", False)),
                "bridge_online": bool(hc_p.get("bridge_online", False)),
                "login": str(hc_p.get("login", "") or ""),
                "server": str(hc_p.get("server", "") or ""),
                "message": str(hc_p.get("message", "") or ""),
                "zero_balance_hint": z_hint_p,
            }, wallet_row

    hc: dict[str, Any] = {}
    if not passive and cached is not None and (now_m - cached[0]) < 5.0:
        hc = dict(cached[1])

    connector = None
    if not hc:
        connector = resolve_connector_for_wallet(wallet_row, wallets_repo=wallets_repo)
        probe_timeout = 0.8 if passive else 2.5
        try:
            if hasattr(connector, "health_check"):
                try:
                    hc = connector.health_check(timeout=probe_timeout)
                except TypeError:
                    hc = connector.health_check()
            else:
                hc = {"connected": False, "bridge_online": False, "message": "Conector sem diagnóstico."}
        except Exception as exc:
            hc = {"connected": False, "bridge_online": False, "message": str(exc)}
        with _probe_cache_lock:
            _probe_cache[wid] = (now_m, dict(hc))

    updated_wallet = wallet_row
    zero_hint = ""
    if bool(hc.get("connected", False)) and float(wallet_row.get("free_cash") or 0.0) <= 0.0:
        should_sync = False
        with _probe_cache_lock:
            last_sync = _autosync_last_ts.get(wid, 0.0)
            if (now_m - last_sync) >= _AUTOSYNC_COOLDOWN_SEC:
                _autosync_last_ts[wid] = now_m
                should_sync = True
        if should_sync:
            try:
                if connector is None:
                    connector = resolve_connector_for_wallet(wallet_row, wallets_repo=wallets_repo)
                sync_res = WalletCapitalService(db).sync_with_broker(user_id, wid, connector)
                if bool(sync_res.get("synced", False)):
                    updated_wallet = wallets_repo.get_owned_wallet(user_id, wid) or wallet_row
                    zero_hint = str(sync_res.get("zero_balance_hint") or "")
            except Exception:
                pass

    if (
        not zero_hint
        and bool(hc.get("connected", False))
        and float(updated_wallet.get("free_cash") or 0.0) <= 0.0
        and float(updated_wallet.get("vault_reserve_cash") or 0.0) <= 0.0
        and float(updated_wallet.get("initial_capital") or 0.0) <= 0.0
    ):
        zero_hint = (
            "No Portal da Clear, acesse Minha Conta > Controle de Garantia e aloque seu saldo (ex.: R$ 20,00) na garantia do MetaTrader 5. Depois clique em Sincronizar Saldo."
        )

    return {
        "connected": bool(hc.get("connected", False)),
        "bridge_online": bool(hc.get("bridge_online", False)),
        "login": str(hc.get("login", "") or ""),
        "server": str(hc.get("server", "") or ""),
        "message": str(hc.get("message", "") or ""),
        "zero_balance_hint": zero_hint,
    }, updated_wallet


class CreateWalletPayload(BaseModel):
    name: str = Field(..., min_length=2, max_length=64)
    connector_type: str = Field(..., min_length=2, max_length=32)
    connector_config: dict[str, Any] = Field(default_factory=dict)
    initial_capital: float = Field(default=0.0, ge=0.0)
    make_default: bool = False


class WalletModePayload(BaseModel):
    operational_mode: str | None = Field(default=None, max_length=32)
    automation_enabled: bool | None = None


class WalletCredentialsPayload(BaseModel):
    connector_config: dict[str, Any] = Field(default_factory=dict)


def _validate_clear_mt5_bridge_url(raw_url: str, is_luke_admin: bool) -> str:
    candidate = (raw_url or "").strip()
    if not candidate:
        return settings.MT5_BRIDGE_URL.rstrip("/")
    if any(ch.isspace() for ch in candidate) or "@" in candidate:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="bridge_url inválida: credenciais na URL ou espaços não são permitidos.",
        )
    parsed = urlparse(candidate)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="bridge_url inválida: utilize exclusivamente http:// ou https://.",
        )
    if parsed.username or parsed.password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="bridge_url inválida: credenciais embutidas na URL são proibidas.",
        )
    if parsed.query or parsed.fragment or parsed.params:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="bridge_url inválida: query string ou fragmento não são permitidos.",
        )
    if parsed.path not in ("", "/"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="bridge_url inválida: informe apenas protocolo, host e porta.",
        )
    hostname = (parsed.hostname or "").strip()
    if not hostname or ".." in hostname or not _BRIDGE_HOST_RE.fullmatch(hostname):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="bridge_url inválida: hostname malformado.",
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="bridge_url inválida: porta TCP fora do intervalo permitido.",
        ) from exc

    host_fmt = f"[{hostname}]" if ":" in hostname else hostname
    port_suffix = f":{port}" if port is not None else ""
    normalized = f"{scheme}://{host_fmt}{port_suffix}"

    if not is_luke_admin:
        default_norm = settings.MT5_BRIDGE_URL.strip().rstrip("/")
        if normalized.lower() != default_norm.lower():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Apenas o administrador principal Luke pode configurar um bridge_url customizado.",
            )
        return default_norm

    return normalized


def _build_encrypted_connector_payload(
    raw: dict[str, Any],
    connector_type: str,
    is_luke_admin: bool,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for k, v in (raw or {}).items():
        key = str(k).strip()[:64]
        if not key:
            continue
        if key == "use_server_clear_bridge" and not is_luke_admin:
            continue
        if isinstance(v, (bool, int, float)):
            cleaned[key] = v
        elif isinstance(v, str):
            cleaned[key] = v.strip()[:512]

    ctype = (connector_type or "").strip().lower()
    merged: dict[str, Any] = dict(existing or {})
    for k, v in cleaned.items():
        if existing is not None and isinstance(v, str) and v == "" and k in merged:
            continue
        merged[k] = v

    if ctype == "clear_mt5":
        if "bridge_url" in cleaned and str(cleaned.get("bridge_url") or "") != "":
            merged["bridge_url"] = _validate_clear_mt5_bridge_url(
                str(cleaned["bridge_url"]),
                is_luke_admin=is_luke_admin,
            )
        elif "bridge_url" in merged and str(merged.get("bridge_url") or "") != "":
            merged["bridge_url"] = _validate_clear_mt5_bridge_url(
                str(merged["bridge_url"]),
                is_luke_admin=is_luke_admin,
            )
        elif not is_luke_admin:
            merged["bridge_url"] = settings.MT5_BRIDGE_URL.strip().rstrip("/")

    return merged


def _build_public_connector_info(
    wallets_repo: WalletsRepository,
    user_id: int,
    wallet_row: dict[str, Any],
    catalog_by_type: dict[str, dict[str, Any]],
    is_luke_admin: bool,
) -> dict[str, Any]:
    wid = int(wallet_row.get("id") or 0)
    ctype = str(wallet_row.get("connector_type") or "").strip().lower()
    spec = catalog_by_type.get(ctype)
    if not spec or wid <= 0:
        return {"fields": {}, "configured_secrets": []}

    try:
        cfg = wallets_repo.decrypt_connector_config(user_id, wid)
    except Exception:
        cfg = {}

    allow_env_defaults = bool(is_luke_admin and settings.IS_PRODUCTION)
    pub_fields: dict[str, Any] = {}
    configured_secrets: list[str] = []

    for field_spec in spec.get("fields", []):
        fname = str(field_spec.get("name") or "").strip()
        ftype = str(field_spec.get("type") or "text").strip().lower()
        if not fname:
            continue
        if ftype == "password":
            has_val = bool(str(cfg.get(fname) or "").strip())
            if not has_val and allow_env_defaults and fname == "bridge_api_key":
                has_val = bool(settings.BRIDGE_API_KEY)
            elif not has_val and allow_env_defaults and fname == "mt5_password":
                has_val = bool(settings.MT5_PASSWORD)
            if has_val:
                configured_secrets.append(fname)
            continue

        raw_val = cfg.get(fname)
        if not raw_val and fname == "mt5_login":
            raw_val = cfg.get("account_login") or cfg.get("login")
            if not raw_val and allow_env_defaults:
                raw_val = settings.MT5_LOGIN
        elif not raw_val and fname == "mt5_server":
            raw_val = cfg.get("server")
            if not raw_val and allow_env_defaults:
                raw_val = settings.MT5_SERVER
        elif not raw_val and fname == "bridge_url" and allow_env_defaults:
            raw_val = settings.MT5_BRIDGE_URL

        if raw_val is not None and str(raw_val).strip() != "":
            pub_fields[fname] = str(raw_val).strip() if isinstance(raw_val, str) else raw_val

    return {
        "fields": pub_fields,
        "configured_secrets": configured_secrets,
    }


@router.get("/catalog")
def get_wallets_catalog(
    _ctx: AuthContext = Depends(get_current_context),
) -> dict[str, Any]:
    return {
        "success": True,
        "connectors": list_available_connectors(),
        "environment": settings.ENVIRONMENT_ID,
        "is_simulation": settings.IS_SIMULATION,
    }


@router.get("")
def list_user_wallets(
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    uid = int(ctx.user["id"])
    wallets_repo = WalletsRepository(db)
    wallets = wallets_repo.list_for_user(uid)
    if ctx.scoped_wallet_id is not None:
        wallets = [w for w in wallets if int(w["id"]) == int(ctx.scoped_wallet_id)]

    now_brt = get_brt_now()
    global_state = StateRepository(db).get_state(auto_expire_panic=True)
    active_wid = int(ctx.active_wallet["id"]) if ctx.active_wallet is not None else None
    catalog_map = {
        str(c.get("connector_type") or "").strip().lower(): c
        for c in list_available_connectors()
    }

    is_passive = str(request.query_params.get("passive") or "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    enriched: list[dict[str, Any]] = []
    for w in wallets:
        if str(w.get("operational_mode") or "").upper() == "PANIC":
            until_dt = parse_iso_brt(w.get("panic_until"))
            if until_dt is not None and now_brt >= until_dt:
                restore_to = str(w.get("pre_panic_mode") or "ACTIVE").strip().upper()
                if restore_to not in ("ACTIVE", "OBSERVE_ONLY"):
                    restore_to = "ACTIVE"
                w = wallets_repo.clear_wallet_panic(uid, int(w["id"]), restore_mode=restore_to)

        broker_status, fresh_w = _probe_live_broker_status(
            db=db,
            wallets_repo=wallets_repo,
            user_id=uid,
            wallet_row=w,
            passive=is_passive,
        )
        gate = OperationalGuard.evaluate_wallet(global_state, fresh_w, now=now_brt)
        item = dict(_sanitize_wallet_response(fresh_w) or {})
        item["is_selected"] = active_wid == int(fresh_w["id"])
        item["connector_ready"] = is_connector_ready(str(fresh_w.get("connector_type", "")))
        item["broker_status"] = broker_status
        item["public_connector_info"] = _build_public_connector_info(
            wallets_repo=wallets_repo,
            user_id=uid,
            wallet_row=fresh_w,
            catalog_by_type=catalog_map,
            is_luke_admin=ctx.is_luke_admin,
        )
        item["gate"] = {
            "can_execute_orders": gate.can_execute_orders,
            "can_observe_signals": gate.can_observe_signals,
            "effective_mode": gate.effective_mode,
            "block_reason": gate.block_reason,
            "remaining_seconds": gate.remaining_seconds,
        }
        enriched.append(item)

    return {
        "success": True,
        "wallets": enriched,
        "active_wallet_id": active_wid,
    }


@router.post("")
def create_user_wallet(
    payload: CreateWalletPayload,
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    uid = int(ctx.user["id"])
    ctype = payload.connector_type.strip().lower()

    catalog = list_available_connectors()
    known_types = {str(c["connector_type"]).lower() for c in catalog}
    if ctype not in known_types:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Conector de corretora inválido ou não suportado no catálogo.",
        )

    clean_cfg = _build_encrypted_connector_payload(
        payload.connector_config,
        connector_type=ctype,
        is_luke_admin=ctx.is_luke_admin,
    )
    ready_in_catalog = is_connector_ready(ctype)
    has_creds = bool(
        ctx.is_luke_admin
        or clean_cfg.get("mt5_login")
        or settings.IS_SIMULATION
    )

    wallets_repo = WalletsRepository(db)
    try:
        created = wallets_repo.create_wallet(
            user_id=uid,
            name=payload.name,
            connector_type=ctype,
            connector_config=clean_cfg,
            initial_capital=payload.initial_capital,
            is_ready_connector=bool(ready_in_catalog and has_creds),
            make_default=payload.make_default,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    sess_hash = str(ctx.session.get("token_sha256", ""))
    if sess_hash and (payload.make_default or ctx.active_wallet is None):
        UsersRepository(db).set_session_active_wallet(
            sess_hash,
            uid,
            int(created["id"]),
        )

    AuditRepository(db).record_event(
        event_type="WALLET_CREATED",
        actor_user_id=uid,
        target_wallet_id=int(created["id"]),
        ip_address=ctx.ip_address,
        details={
            "name": created["name"],
            "connector_type": created["connector_type"],
            "operational_mode": created["operational_mode"],
        },
    )
    return {"success": True, "wallet": _sanitize_wallet_response(created)}


@router.post("/{wallet_id}/select")
def select_active_wallet(
    wallet_id: int,
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    wallet = resolve_active_wallet(ctx, wallet_id, db=db)
    assert wallet is not None
    uid = int(ctx.user["id"])
    wid = int(wallet["id"])

    sess_hash = str(ctx.session.get("token_sha256", ""))
    if sess_hash:
        UsersRepository(db).set_session_active_wallet(
            sess_hash,
            uid,
            wid,
        )
    AuditRepository(db).record_event(
        event_type="WALLET_SELECTED",
        actor_user_id=uid,
        target_wallet_id=wid,
        ip_address=ctx.ip_address,
    )
    return {
        "success": True,
        "active_wallet_id": wid,
        "wallet": _sanitize_wallet_response(wallet),
    }


@router.post("/{wallet_id}/mode")
def update_wallet_mode(
    wallet_id: int,
    payload: WalletModePayload,
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    wallet = resolve_active_wallet(ctx, wallet_id, db=db)
    assert wallet is not None
    uid = int(ctx.user["id"])
    wid = int(wallet["id"])

    current_mode = str(wallet.get("operational_mode") or "").upper()
    if current_mode == "PANIC":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Carteira em Modo Pânico. Utilize /api/system/panic/clear para retomar com segurança.",
        )

    ctype = str(wallet.get("connector_type") or "")
    ready = is_connector_ready(ctype)
    target_mode: str | None = None
    if payload.operational_mode is not None:
        target_mode = payload.operational_mode.strip().upper()
        if target_mode not in ("ACTIVE", "OBSERVE_ONLY"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Modo operacional inválido. Use ACTIVE ou OBSERVE_ONLY.",
            )
        if target_mode == "ACTIVE" and not ready:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Este conector está em desenvolvimento (WIP) e suporta apenas OBSERVE_ONLY.",
            )

    if payload.automation_enabled is True and not ready:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Automação indisponível para conectores de corretora em desenvolvimento (WIP).",
        )

    updated = WalletsRepository(db).update_risk_and_preferences(
        user_id=uid,
        wallet_id=wid,
        automation_enabled=payload.automation_enabled,
        operational_mode=target_mode,
    )
    AuditRepository(db).record_event(
        event_type="WALLET_MODE_UPDATED",
        actor_user_id=uid,
        target_wallet_id=wid,
        ip_address=ctx.ip_address,
        details={
            "operational_mode": updated["operational_mode"],
            "automation_enabled": bool(updated["automation_enabled"]),
        },
    )
    return {"success": True, "wallet": _sanitize_wallet_response(updated)}


@router.post("/{wallet_id}/credentials")
def update_wallet_credentials(
    wallet_id: int,
    payload: WalletCredentialsPayload,
    request: Request,
    ctx: AuthContext = Depends(require_step_up),
) -> dict[str, Any]:
    db = ctx.db or get_db(request)
    wallet = resolve_active_wallet(ctx, wallet_id, db=db)
    assert wallet is not None
    uid = int(ctx.user["id"])
    wid = int(wallet["id"])
    wallets_repo = WalletsRepository(db)
    ctype = str(wallet.get("connector_type") or "").strip().lower()

    existing = wallets_repo.decrypt_connector_config(uid, wid)
    incoming_keys = sorted(
        str(k).strip()[:64]
        for k in (payload.connector_config or {}).keys()
        if str(k).strip()
    )
    merged = _build_encrypted_connector_payload(
        payload.connector_config,
        connector_type=ctype,
        is_luke_admin=ctx.is_luke_admin,
        existing=existing,
    )

    wallets_repo.update_connector_config(uid, wid, merged)
    wallets_repo.reset_wallet_error_strikes(uid, wid)
    _invalidate_probe_cache(wid)

    cur_mode = str(wallet.get("operational_mode") or "").upper()
    if cur_mode in ("PAUSED_UNCONFIGURED", "PAUSED_BROKER_ERROR") and is_connector_ready(ctype):
        wallets_repo.update_risk_and_preferences(
            user_id=uid,
            wallet_id=wid,
            operational_mode="OBSERVE_ONLY",
        )

    bridge_reconfig: dict[str, Any] | None = None
    status_message = "Credenciais da carteira atualizadas com sucesso."
    if settings.IS_PRODUCTION and is_connector_ready(ctype):
        fresh_for_conn = wallets_repo.get_owned_wallet(uid, wid) or wallet
        connector = resolve_connector_for_wallet(fresh_for_conn, wallets_repo=wallets_repo)
        has_mt5_cred_change = any(
            k in incoming_keys for k in ("mt5_login", "mt5_password", "mt5_server")
        )
        if has_mt5_cred_change and hasattr(connector, "reconfigure_terminal_session"):
            allow_env = bool(ctx.is_luke_admin and settings.IS_PRODUCTION)
            eff_login = str(
                merged.get("mt5_login")
                or merged.get("account_login")
                or merged.get("login")
                or (settings.MT5_LOGIN if allow_env else "")
            ).strip()
            eff_pass = str(
                merged.get("mt5_password")
                or (settings.MT5_PASSWORD if allow_env else "")
            )
            eff_srv = str(
                merged.get("mt5_server")
                or merged.get("server")
                or (settings.MT5_SERVER if allow_env else "ClearInvestimentos-CLEAR")
            ).strip()
            if eff_login and eff_pass:
                bridge_reconfig = connector.reconfigure_terminal_session(
                    login=eff_login,
                    password=eff_pass,
                    server=eff_srv,
                )

        is_restarting = bool(bridge_reconfig and bridge_reconfig.get("restarting"))
        if is_restarting:
            connected_after_wait = False
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                time.sleep(0.3)
                if hasattr(connector, "health_check"):
                    try:
                        try:
                            hc_after = connector.health_check(timeout=0.5)
                        except TypeError:
                            hc_after = connector.health_check()
                        if bool(hc_after.get("connected", False)):
                            connected_after_wait = True
                            break
                    except Exception:
                        pass
            if connected_after_wait:
                try:
                    WalletCapitalService(db).sync_with_broker(uid, wid, connector)
                except Exception:
                    pass
                _invalidate_probe_cache(wid)
            else:
                status_message = (
                    "Terminal MT5 reiniciando para autenticar na corretora; "
                    "o status e o saldo atualizarão automaticamente nos próximos segundos."
                )
                if isinstance(bridge_reconfig, dict):
                    bridge_reconfig["message"] = status_message
                _invalidate_probe_cache(wid)
        else:
            try:
                WalletCapitalService(db).sync_with_broker(uid, wid, connector)
            except Exception:
                pass
            _invalidate_probe_cache(wid)

    AuditRepository(db).record_event(
        event_type="WALLET_CREDENTIALS_UPDATED",
        actor_user_id=uid,
        target_wallet_id=wid,
        ip_address=ctx.ip_address,
        details={
            "updated_keys": incoming_keys,
            "terminal_reconfigured": bool(bridge_reconfig and bridge_reconfig.get("ok")),
        },
    )
    refreshed = wallets_repo.get_owned_wallet(uid, wid) or wallet
    return {
        "success": True,
        "wallet": _sanitize_wallet_response(refreshed),
        "bridge_reconfig": bridge_reconfig,
        "message": status_message,
    }


@router.delete("/{wallet_id}")
@router.post("/{wallet_id}/delete")
def delete_simulated_user_wallet(
    wallet_id: int,
    request: Request,
    ctx: AuthContext = Depends(require_step_up),
) -> dict[str, Any]:
    if not settings.IS_SIMULATION:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="A remoção de carteiras está disponível apenas no ambiente de Homologação.",
        )

    db = ctx.db or get_db(request)
    uid = int(ctx.user["id"])
    wid = int(wallet_id)
    wallets_repo = WalletsRepository(db)

    with get_wallet_lock(wid):
        try:
            del_res = wallets_repo.delete_simulated_wallet(uid, wid)
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    discard_wallet_lock(wid)
    _invalidate_probe_cache(wid)
    AuditRepository(db).record_event(
        event_type="SIM_WALLET_DELETED",
        actor_user_id=uid,
        target_wallet_id=wid,
        ip_address=ctx.ip_address,
        details=del_res,
    )
    return {"success": True, **del_res}
