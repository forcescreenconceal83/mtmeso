# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import time
from typing import Any

from brokers.registry import is_connector_ready
from config.settings import OWNER_USER_ID, settings
from domain.b3_rules import get_brt_now
from domain.financial_firewall import FinancialFirewall
from domain.models import OrderSide, OrderStatus
from domain.operational_guard import parse_iso_brt, resolve_panic_until
from notifications.telegram_client import TelegramClient
from observability.logger import get_logger
from storage.audit_repo import AuditRepository
from storage.connection import DatabaseConnection
from storage.state_repo import StateRepository
from storage.trading_repo import TradingRepository
from storage.wallets_repo import WalletsRepository
from wallets.portfolio_manager import WalletPortfolioManager
from wallets.runtime_registry import get_wallet_lock, resolve_connector_for_wallet

logger = get_logger("engine.panic")


class PanicService:
    def __init__(
        self,
        db: DatabaseConnection | None = None,
        telegram: TelegramClient | None = None,
    ) -> None:
        self.db = db or DatabaseConnection()
        self.state_repo = StateRepository(self.db)
        self.wallets_repo = WalletsRepository(self.db)
        self.trading_repo = TradingRepository(self.db)
        self.audit_repo = AuditRepository(self.db)
        self.portfolio_manager = WalletPortfolioManager(self.db)
        self.telegram = telegram or TelegramClient()

    def _liquidate_non_protected_positions(
        self,
        user_id: int,
        wallet_id: int,
        wallet_row: dict[str, Any],
        reason: str,
        ip_address: str,
    ) -> tuple[int, list[str], list[str], list[dict[str, str]]]:
        cancelled_orders = 0
        liquidated_tickers: list[str] = []
        skipped_protected: list[str] = []
        failures: list[dict[str, str]] = []

        ctype = str(wallet_row.get("connector_type") or "")
        if not is_connector_ready(ctype):
            return cancelled_orders, liquidated_tickers, skipped_protected, failures

        try:
            connector = resolve_connector_for_wallet(wallet_row, wallets_repo=self.wallets_repo)
        except Exception as exc:
            logger.error("Falha ao resolver conector da carteira %d no pânico: %s", wallet_id, exc)
            return cancelled_orders, liquidated_tickers, skipped_protected, failures

        try:
            cancelled_orders = int(connector.cancel_all_pending_orders() or 0)
        except Exception as exc:
            logger.warning("Falha ao cancelar ordens pendentes na carteira %d: %s", wallet_id, exc)

        positions = self.trading_repo.list_positions(user_id, wallet_id)
        today_str = get_brt_now().date().isoformat()
        cycle_tag = f"panic_{int(time.time() * 1000)}"

        for pos in positions:
            if pos.do_not_touch:
                skipped_protected.append(pos.ticker)
                continue
            if pos.quantity <= 0:
                continue

            requested_qty = int(pos.quantity)
            coid = FinancialFirewall.generate_client_order_id(
                wallet_id=wallet_id,
                cycle_id=cycle_tag,
                symbol=pos.ticker,
                side=OrderSide.SELL.value,
                quantity=requested_qty,
            )
            ref_px = pos.current_price if pos.current_price > 0.0 else pos.entry_price
            try:
                order = connector.place_order(
                    symbol=pos.ticker,
                    side=OrderSide.SELL,
                    quantity=requested_qty,
                    expected_price=ref_px,
                    stop_loss=0.0,
                    client_order_id=coid,
                    bypass_guards=True,
                )
            except Exception as exc:
                failures.append(
                    {
                        "wallet_id": str(wallet_id),
                        "ticker": pos.ticker,
                        "error": str(exc),
                    }
                )
                continue

            if order.status in (OrderStatus.FILLED, OrderStatus.PARTIAL) and order.quantity > 0:
                order.client_order_id = order.client_order_id or coid
                same_day = (pos.opened_at[:10] == today_str) or self.trading_repo.has_same_day_action(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    ticker=pos.ticker,
                    action="BUY",
                    day_iso_prefix=today_str,
                )
                pnl = self.portfolio_manager.apply_filled_sell(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    order=order,
                    reasoning=f"Liquidação de emergência por Botão de Pânico: {reason}",
                    is_day_trade=same_day,
                )
                liquidated_tickers.append(pos.ticker)
                rem_shares = max(0, requested_qty - int(order.quantity))
                self.audit_repo.record_event(
                    event_type="WALLET_PANIC_LIQUIDATION",
                    actor_user_id=user_id,
                    target_wallet_id=wallet_id,
                    ip_address=ip_address,
                    details={
                        "ticker": pos.ticker,
                        "quantity": order.quantity,
                        "requested_quantity": requested_qty,
                        "remaining_quantity": rem_shares,
                        "status": order.status.value,
                        "price": order.price,
                        "realized_pnl": pnl,
                        "order_id": order.order_id,
                    },
                )
                if order.status == OrderStatus.PARTIAL or rem_shares > 0:
                    failures.append(
                        {
                            "wallet_id": str(wallet_id),
                            "ticker": pos.ticker,
                            "remaining_quantity": str(rem_shares),
                            "error": (
                                f"Execução parcial ({order.quantity}/{requested_qty} ações); "
                                f"restam {rem_shares} ações em aberto."
                            ),
                        }
                    )
            else:
                failures.append(
                    {
                        "wallet_id": str(wallet_id),
                        "ticker": pos.ticker,
                        "error": order.message or "Ordem de liquidação não executada.",
                    }
                )

        return cancelled_orders, liquidated_tickers, skipped_protected, failures

    def activate_wallet_panic(
        self,
        user_id: int,
        wallet_id: int,
        actor_username: str,
        duration_preset: str = "indefinite",
        custom_minutes: int | None = None,
        reason: str = "",
        liquidate_positions: bool = False,
        ip_address: str = "",
    ) -> dict[str, Any]:
        wallet_row = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
        if wallet_row is None:
            raise PermissionError("Carteira não pertence ao usuário autenticado.")

        curr_mode = str(wallet_row.get("operational_mode") or "").strip().upper()
        existing_pre = str(wallet_row.get("pre_panic_mode") or "").strip().upper()
        pre_mode = (
            curr_mode
            if (curr_mode and curr_mode != "PANIC")
            else (existing_pre if (existing_pre and existing_pre != "PANIC") else "OBSERVE_ONLY")
        )

        panic_until = resolve_panic_until(
            duration_preset=duration_preset, custom_minutes=custom_minutes
        )
        clean_reason = (reason or f"Botão de Pânico acionado por {actor_username}.").strip()[:240]

        updated_wallet = self.wallets_repo.set_wallet_panic(
            user_id=user_id,
            wallet_id=wallet_id,
            panic_until=panic_until,
            reason=clean_reason,
            pre_panic_mode=pre_mode,
        )

        cancelled_orders = 0
        liquidated_tickers: list[str] = []
        skipped_protected: list[str] = []
        failures: list[dict[str, str]] = []

        w_lock = get_wallet_lock(wallet_id)
        acquired = w_lock.acquire(timeout=30.0)
        if not acquired:
            failures.append(
                {
                    "wallet_id": str(wallet_id),
                    "ticker": "ALL",
                    "error": (
                        "Lock ocupado pelo ciclo em andamento; carteira travada em PANIC "
                        "para zeragem segura no próximo ciclo"
                    ),
                }
            )
        else:
            try:
                if liquidate_positions:
                    (
                        cancelled_orders,
                        liquidated_tickers,
                        skipped_protected,
                        liq_fail,
                    ) = self._liquidate_non_protected_positions(
                        user_id=user_id,
                        wallet_id=wallet_id,
                        wallet_row=wallet_row,
                        reason=clean_reason,
                        ip_address=ip_address,
                    )
                    failures.extend(liq_fail)
                else:
                    ctype = str(wallet_row.get("connector_type") or "")
                    if is_connector_ready(ctype):
                        try:
                            connector = resolve_connector_for_wallet(
                                wallet_row,
                                wallets_repo=self.wallets_repo,
                            )
                            cancelled_orders = int(connector.cancel_all_pending_orders() or 0)
                        except Exception as exc:
                            logger.warning(
                                "Falha ao cancelar ordens pendentes no pânico da carteira %d: %s",
                                wallet_id,
                                exc,
                            )
            finally:
                w_lock.release()

        self.audit_repo.record_event(
            event_type="WALLET_PANIC_ACTIVATED",
            actor_user_id=user_id,
            target_wallet_id=wallet_id,
            ip_address=ip_address,
            details={
                "actor": actor_username,
                "duration_preset": duration_preset,
                "panic_until": panic_until or "indefinite",
                "pre_panic_mode": pre_mode,
                "reason": clean_reason,
                "liquidate_positions": bool(liquidate_positions),
                "cancelled_orders": cancelled_orders,
                "liquidated_tickers": liquidated_tickers,
                "skipped_protected": skipped_protected,
                "liquidation_failures_count": len(failures),
                "liquidation_failures": failures,
            },
        )

        alert_msg = (
            f"[{settings.ENVIRONMENT_LABEL}] PÂNICO DE CARTEIRA ATIVADO\n"
            f"Carteira: {wallet_row.get('name')} (#{wallet_id})\n"
            f"Acionado por: {actor_username}\n"
            f"Até: {panic_until or 'indefinido'}\n"
            f"Motivo: {clean_reason}"
        )
        if liquidate_positions:
            alert_msg += (
                f"\nLiquidadas: {', '.join(liquidated_tickers) if liquidated_tickers else 'nenhuma'}"
            )
        if failures:
            fail_details = "; ".join(
                f"{f.get('ticker', '?')}: {f.get('error', '')}" for f in failures[:5]
            )
            alert_msg += f"\nFalhas de liquidação ({len(failures)}): {fail_details}"

        self.telegram.send_wallet_notification(
            str(wallet_row.get("telegram_chat_id") or ""), alert_msg
        )
        if int(user_id) == OWNER_USER_ID:
            self.telegram.send_admin_alert(alert_msg)

        return {
            "wallet": updated_wallet,
            "panic_until": panic_until,
            "pre_panic_mode": pre_mode,
            "cancelled_orders": cancelled_orders,
            "liquidated_tickers": liquidated_tickers,
            "skipped_protected": skipped_protected,
            "liquidation_failures_count": len(failures),
            "liquidation_failures": failures,
        }

    def check_and_clear_expired_panics(self) -> list[dict[str, Any]]:
        now = get_brt_now()
        restored: list[dict[str, Any]] = []
        all_wallets = self.wallets_repo.list_all_executable_wallets_ordered()
        for w in all_wallets:
            if str(w.get("operational_mode") or "").strip().upper() != "PANIC":
                continue
            until_dt = parse_iso_brt(w.get("panic_until"))
            if until_dt is None or now < until_dt:
                continue
            uid = int(w["user_id"])
            wid = int(w["id"])
            w_lock = get_wallet_lock(wid)
            acquired = w_lock.acquire(timeout=5.0)
            if not acquired:
                continue
            try:
                updated = self.wallets_repo.clear_wallet_panic(
                    user_id=uid,
                    wallet_id=wid,
                    restore_mode=None,
                )
            finally:
                w_lock.release()
            self.audit_repo.record_event(
                event_type="WALLET_PANIC_AUTO_EXPIRED",
                actor_user_id=uid,
                target_wallet_id=wid,
                ip_address="system",
                details={
                    "expired_at": now.isoformat(),
                    "restored_mode": updated.get("operational_mode"),
                },
            )
            restored.append(updated)
        return restored

    def clear_wallet_panic(
        self,
        user_id: int,
        wallet_id: int,
        actor_username: str,
        restore_mode: str | None = None,
        ip_address: str = "",
    ) -> dict[str, Any]:
        existing_w = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
        if existing_w is None:
            raise PermissionError("Carteira não pertence ao usuário autenticado.")
        saved_pre = str(existing_w.get("pre_panic_mode") or "").strip().upper()
        if saved_pre in ("MAINTENANCE", "PAUSED_UNCONFIGURED"):
            eff_restore: str | None = saved_pre
        else:
            eff_restore = restore_mode

        lock = get_wallet_lock(wallet_id)
        acquired = lock.acquire(timeout=30.0)
        try:
            updated_wallet = self.wallets_repo.clear_wallet_panic(
                user_id=user_id,
                wallet_id=wallet_id,
                restore_mode=eff_restore,
            )
        finally:
            if acquired:
                lock.release()

        restored = str(updated_wallet.get("operational_mode") or "OBSERVE_ONLY")
        self.audit_repo.record_event(
            event_type="WALLET_PANIC_CLEARED",
            actor_user_id=user_id,
            target_wallet_id=wallet_id,
            ip_address=ip_address,
            details={
                "actor": actor_username,
                "restore_mode": restored,
            },
        )

        msg = (
            f"[{settings.ENVIRONMENT_LABEL}] Pânico encerrado na carteira "
            f"{updated_wallet.get('name')} (#{wallet_id}) por {actor_username}. "
            f"Modo restaurado: {restored}."
        )
        self.telegram.send_wallet_notification(
            str(updated_wallet.get("telegram_chat_id") or ""), msg
        )
        if int(user_id) == OWNER_USER_ID:
            self.telegram.send_admin_alert(msg)

        return {
            "wallet": updated_wallet,
            "restored_mode": restored,
        }

    def activate_global_panic(
        self,
        actor_user_id: int,
        actor_username: str,
        duration_preset: str = "indefinite",
        custom_minutes: int | None = None,
        reason: str = "",
        liquidate_positions: bool = False,
        ip_address: str = "",
    ) -> dict[str, Any]:
        panic_until = resolve_panic_until(
            duration_preset=duration_preset, custom_minutes=custom_minutes
        )
        clean_reason = (reason or f"Pânico Global acionado por {actor_username}.").strip()[:240]

        global_state = self.state_repo.set_global_panic(
            panic_until=panic_until,
            reason=clean_reason,
            actor_username=actor_username,
            actor_user_id=actor_user_id,
            ip_address=ip_address,
        )

        all_wallets = self.wallets_repo.list_all_executable_wallets_ordered()
        total_cancelled = 0
        liquidated_tickers: list[str] = []
        skipped_protected: list[str] = []
        failures: list[dict[str, str]] = []

        for w in all_wallets:
            uid = int(w["user_id"])
            wid = int(w["id"])
            ctype = str(w.get("connector_type") or "")
            if not is_connector_ready(ctype):
                continue

            w_lock = get_wallet_lock(wid)
            got_lock = w_lock.acquire(timeout=30.0)
            if not got_lock:
                failures.append(
                    {
                        "wallet_id": str(wid),
                        "ticker": "ALL",
                        "error": (
                            "Lock ocupado pelo ciclo em andamento; carteira travada em PANIC "
                            "para zeragem segura no próximo ciclo"
                        ),
                    }
                )
                continue

            try:
                if liquidate_positions:
                    canc, liq, prot, fail = self._liquidate_non_protected_positions(
                        user_id=uid,
                        wallet_id=wid,
                        wallet_row=w,
                        reason=clean_reason,
                        ip_address=ip_address,
                    )
                    total_cancelled += canc
                    liquidated_tickers.extend(liq)
                    skipped_protected.extend(prot)
                    failures.extend(fail)
                    w_chat = str(w.get("telegram_chat_id") or "").strip()
                    if w_chat and uid != OWNER_USER_ID and (liq or fail):
                        self.telegram.send_wallet_notification(
                            w_chat,
                            (
                                f"[{settings.ENVIRONMENT_LABEL}] PÂNICO GLOBAL ATIVADO\n"
                                f"Carteira: {w.get('name')} (#{wid})\n"
                                f"Liquidadas: {', '.join(liq) if liq else 'nenhuma'}"
                            ),
                        )
                else:
                    try:
                        conn = resolve_connector_for_wallet(w, wallets_repo=self.wallets_repo)
                        total_cancelled += int(conn.cancel_all_pending_orders() or 0)
                    except Exception as exc:
                        logger.warning(
                            "Falha ao cancelar ordens na carteira %d durante pânico global: %s",
                            wid,
                            exc,
                        )
            finally:
                w_lock.release()

        urgent_msg = (
            f"ALERTA CRÍTICO — PÂNICO GLOBAL ATIVADO ({settings.ENVIRONMENT_LABEL})\n"
            f"Autor: {actor_username}\n"
            f"Vigência: {panic_until or 'indefinido'}\n"
            f"Motivo: {clean_reason}\n"
            f"Ordens pendentes canceladas: {total_cancelled}"
        )
        if liquidate_positions:
            urgent_msg += (
                f"\nPosições liquidadas: "
                f"{', '.join(liquidated_tickers) if liquidated_tickers else 'nenhuma'}"
            )
        if failures:
            fail_details = "; ".join(
                f"#{f.get('wallet_id', '?')}/{f.get('ticker', '?')}: {f.get('error', '')}"
                for f in failures[:5]
            )
            urgent_msg += f"\nFalhas de liquidação ({len(failures)}): {fail_details}"
        self.telegram.send_admin_alert(urgent_msg)

        return {
            "global_state": global_state,
            "panic_until": panic_until,
            "cancelled_orders": total_cancelled,
            "liquidated_tickers": liquidated_tickers,
            "skipped_protected": skipped_protected,
            "liquidation_failures_count": len(failures),
            "liquidation_failures": failures,
        }

    def clear_global_panic(
        self,
        actor_user_id: int,
        actor_username: str,
        ip_address: str = "",
    ) -> dict[str, Any]:
        state = self.state_repo.clear_global_panic(
            actor_username=actor_username,
            actor_user_id=actor_user_id,
            ip_address=ip_address,
        )
        self.telegram.send_admin_alert(
            f"[{settings.ENVIRONMENT_LABEL}] Pânico Global encerrado por {actor_username}. "
            f"Estado atual: {state.get('global_mode')}."
        )
        return {"global_state": state}
