# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from config.settings import settings
from domain.b3_rules import normalize_b3_ticker
from storage.audit_repo import AuditRepository
from storage.trading_repo import TradingRepository
from storage.wallets_repo import WalletsRepository
from wallets.capital_service import WalletCapitalService
from wallets.runtime_registry import resolve_connector_for_wallet
from web.dependencies import (
    AuthContext,
    get_db,
    require_step_up,
    resolve_active_wallet,
)

router = APIRouter(prefix="/api/positions", tags=["positions"])


class ManualClosePositionPayload(BaseModel):
    wallet_id: int | None = None
    quantity: int | None = Field(default=None, ge=1)
    allow_protected: bool = False


class ManualStopLossPayload(BaseModel):
    wallet_id: int | None = None
    stop_loss: float = Field(..., gt=0.0)


@router.post("/{ticker}/close")
def manual_close_position_endpoint(
    ticker: str,
    request: Request,
    payload: ManualClosePositionPayload | None = None,
    ctx: AuthContext = Depends(require_step_up),
) -> dict[str, Any]:
    clean_tk = normalize_b3_ticker(ticker)
    if not clean_tk:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ticker B3 inválido.",
        )

    db = ctx.db or get_db(request)
    wid_arg = payload.wallet_id if payload is not None else None
    wallet = resolve_active_wallet(ctx, wid_arg, db=db)
    assert wallet is not None

    uid = int(ctx.user["id"])
    wid = int(wallet["id"])
    qty = payload.quantity if payload is not None else None
    allow_prot = bool(payload.allow_protected) if payload is not None else False

    connector = resolve_connector_for_wallet(wallet, WalletsRepository(db))
    service = WalletCapitalService(db)
    close_fn = getattr(service, "manual_close_position", None)
    if not callable(close_fn):
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Serviço de encerramento tático manual indisponível.",
        )

    try:
        try:
            result = close_fn(
                user_id=uid,
                wallet_id=wid,
                ticker=clean_tk,
                quantity=qty,
                allow_protected=allow_prot,
                connector=connector,
                ip_address=ctx.ip_address,
            )
        except TypeError:
            result = close_fn(
                uid,
                wid,
                clean_tk,
                quantity=qty,
                allow_protected=allow_prot,
                connector=connector,
            )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    summary = result.get("summary") if isinstance(result, dict) else None
    if summary is None:
        summary = service.get_capital_summary(uid, wid, connector=connector)

    out_dict = dict(result) if isinstance(result, dict) else {}
    return {
        "success": True,
        "ticker": clean_tk,
        "wallet_id": wid,
        **out_dict,
        "capital": summary,
        "environment": settings.ENVIRONMENT_ID,
        "is_simulation": settings.IS_SIMULATION,
    }


@router.post("/{ticker}/stop-loss")
def manual_update_stop_loss_endpoint(
    ticker: str,
    payload: ManualStopLossPayload,
    request: Request,
    ctx: AuthContext = Depends(require_step_up),
) -> dict[str, Any]:
    clean_tk = normalize_b3_ticker(ticker)
    if not clean_tk:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ticker B3 inválido.",
        )

    db = ctx.db or get_db(request)
    wallet = resolve_active_wallet(ctx, payload.wallet_id, db=db)
    assert wallet is not None

    uid = int(ctx.user["id"])
    wid = int(wallet["id"])
    connector = None
    try:
        connector = resolve_connector_for_wallet(wallet, WalletsRepository(db))
    except Exception:
        connector = None

    service = WalletCapitalService(db)
    update_fn = getattr(service, "manual_update_position_stop_loss", None)

    try:
        if callable(update_fn):
            try:
                result = update_fn(
                    user_id=uid,
                    wallet_id=wid,
                    ticker=clean_tk,
                    new_stop_loss=float(payload.stop_loss),
                    connector=connector,
                    ip_address=ctx.ip_address,
                )
            except TypeError:
                result = update_fn(
                    uid,
                    wid,
                    clean_tk,
                    float(payload.stop_loss),
                    connector=connector,
                )
        else:
            trading_repo = TradingRepository(db)
            pos = trading_repo.get_position(uid, wid, clean_tk)
            if pos is None:
                raise LookupError("Posição não encontrada nesta carteira.")
            ref_px = float(pos.current_price or pos.entry_price or 0.0)
            if ref_px > 0.0 and float(payload.stop_loss) >= ref_px:
                raise ValueError("O novo Stop-Loss deve ser menor que a cotação atual do ativo.")
            trading_repo.update_position_stop(uid, wid, clean_tk, float(payload.stop_loss))
            AuditRepository(db).record_event(
                event_type="POSITION_STOP_LOSS_UPDATED",
                actor_user_id=uid,
                target_wallet_id=wid,
                ip_address=ctx.ip_address,
                details={"ticker": clean_tk, "new_stop_loss": round(float(payload.stop_loss), 2)},
            )
            result = {
                "ticker": clean_tk,
                "stop_loss": round(float(payload.stop_loss), 2),
            }
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    out_dict = dict(result) if isinstance(result, dict) else {}
    return {
        "success": True,
        "ticker": clean_tk,
        "wallet_id": wid,
        **out_dict,
    }
