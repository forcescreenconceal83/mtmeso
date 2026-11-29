# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

from contextlib import nullcontext
import math
import time
from typing import Any

from brokers.base import BrokerConnector
from brokers.registry import is_connector_ready
from config.settings import settings
from domain.b3_rules import (
    get_brt_now,
    is_b3_market_open,
    is_b3_pf_20k_exempt_eligible_stock,
    normalize_b3_ticker,
)
from domain.b3_tax_guard import B3TaxGuard
from domain.models import OrderSide, OrderStatus, WalletOperationalMode
from domain.operational_guard import OperationalGuard
from storage.audit_repo import AuditRepository
from storage.capital_repo import CapitalRepository
from storage.connection import DatabaseConnection
from storage.state_repo import StateRepository
from storage.trading_repo import TradingRepository
from storage.wallets_repo import WalletsRepository
from wallets.portfolio_manager import WalletPortfolioManager
from wallets.runtime_registry import get_wallet_lock, resolve_connector_for_wallet


class WalletCapitalService:
    def __init__(self, db: DatabaseConnection | None = None) -> None:
        self.db = db or DatabaseConnection()
        self.wallets_repo = WalletsRepository(self.db)
        self.trading_repo = TradingRepository(self.db)
        self.capital_repo = CapitalRepository(self.db)
        self.audit_repo = AuditRepository(self.db)
        self.portfolio_manager = WalletPortfolioManager(self.db)
        self.tax_guard = B3TaxGuard(
            exemption_limit=settings.B3_SWING_EXEMPTION_LIMIT,
            guard_buffer=settings.B3_SWING_EXEMPTION_GUARD_BUFFER,
        )

    def sync_with_broker(
        self,
        user_id: int,
        wallet_id: int,
        connector: BrokerConnector,
    ) -> dict[str, Any]:
        with get_wallet_lock(wallet_id):
            wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
            if wallet is None:
                raise PermissionError("Carteira não pertence ao usuário autenticado.")

            if hasattr(connector, "_db") and getattr(connector, "_db", None) is None:
                connector._db = self.db

            acc = connector.get_account_summary()
            if not bool(acc.get("connected", False)):
                return {
                    "connected": False,
                    "synced": False,
                    "message": str(acc.get("message") or "Corretora desconectada no momento."),
                }

            positions_fetch_ok = False
            positions_error = ""
            broker_positions = []
            try:
                broker_positions = connector.get_broker_positions()
                positions_fetch_ok = True
            except Exception as exc:
                positions_error = str(exc)

            if positions_fetch_ok:
                pos_sync = self.portfolio_manager.reconcile_positions_with_broker(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    broker_positions=broker_positions,
                    default_stop_loss_pct=float(
                        wallet.get("stop_loss_pct") or settings.STOP_LOSS_PERCENT
                    ),
                )
            else:
                pos_sync = {"synced_count": 0, "removed_ghosts": 0}

            invested_val = round(
                sum(p.market_value for p in self.trading_repo.list_positions(user_id, wallet_id)),
                2,
            )

            balance = max(0.0, float(acc.get("balance", 0.0) or 0.0))
            free_margin = max(0.0, float(acc.get("free_margin", 0.0) or 0.0))
            margin_used = max(0.0, float(acc.get("margin", 0.0) or 0.0))
            credit = max(0.0, float(acc.get("credit", 0.0) or 0.0))
            assets = max(0.0, float(acc.get("assets", 0.0) or 0.0))

            if free_margin > 0.0 or margin_used > 0.0:
                raw_cash = free_margin
            elif invested_val > 0.0 and assets <= 0.0 and balance >= invested_val:
                raw_cash = max(0.0, balance + credit - invested_val)
            else:
                raw_cash = max(0.0, balance + credit)

            vault_cash = round(max(0.0, float(wallet.get("vault_reserve_cash") or 0.0)), 2)
            new_free_cash = round(max(0.0, raw_cash - vault_cash), 2)
            vault_margin_warning = ""
            if raw_cash + 0.01 < vault_cash:
                shortfall = round(vault_cash - raw_cash, 2)
                vault_margin_warning = (
                    f"Saldo livre na corretora (R$ {raw_cash:,.2f}) inferior ao Cofre de Reserva "
                    f"(R$ {vault_cash:,.2f}, déficit de R$ {shortfall:,.2f}). "
                    "O Cofre permanece protegido no banco de dados e novas compras estão bloqueadas."
                )

            init_cap = round(float(wallet.get("initial_capital") or 0.0), 2)
            ai_cap = round(float(wallet.get("ai_allocated_capital") or 0.0), 2)
            real_total = round(raw_cash + invested_val, 2)

            if init_cap <= 0.0 and (balance > 0.0 or real_total > 0.0):
                init_cap = real_total if real_total > 0.0 else round(balance, 2)
                if settings.IS_SIMULATION and ai_cap <= 0.0:
                    ai_cap = init_cap
                self.wallets_repo.update_wallet_balances(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    free_cash=new_free_cash,
                    ai_allocated_capital=ai_cap,
                    vault_reserve_cash=vault_cash,
                    initial_capital=init_cap,
                )
            else:
                self.wallets_repo.update_wallet_balances(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    free_cash=new_free_cash,
                    ai_allocated_capital=ai_cap,
                    vault_reserve_cash=vault_cash,
                )

            self.wallets_repo.reset_wallet_error_strikes(user_id, wallet_id)
            zero_hint = ""
            if settings.IS_PRODUCTION and new_free_cash <= 0.0 and invested_val <= 0.0 and vault_cash <= 0.0:
                zero_hint = (
                    "Conectado à Clear MT5, porém a garantia alocada no MetaTrader 5 está R$ 0,00. "
                    "No Portal da Clear, acesse Minha Conta > Controle de Garantia e aloque seu saldo (ex.: R$ 20,00) na plataforma MetaTrader 5."
                )
            return {
                "connected": True,
                "synced": True,
                "positions_fetch_ok": positions_fetch_ok,
                "positions_error": positions_error,
                "broker_balance": round(balance, 2),
                "broker_free_margin": round(free_margin, 2),
                "free_cash": new_free_cash,
                "vault_reserve_cash": vault_cash,
                "vault_margin_warning": vault_margin_warning,
                "ai_allocated_capital": ai_cap,
                "initial_capital": init_cap,
                "positions_synced": pos_sync["synced_count"],
                "removed_ghosts": pos_sync["removed_ghosts"],
                "server": str(acc.get("server", "") or ""),
                "login": str(acc.get("login", "") or ""),
                "zero_balance_hint": zero_hint,
            }

    def sync_wallet_with_broker(
        self,
        user_id: int,
        wallet_id: int,
        connector: BrokerConnector,
    ) -> dict[str, Any]:
        return self.sync_with_broker(user_id=user_id, wallet_id=wallet_id, connector=connector)

    def set_ai_allocation_ceiling(
        self,
        user_id: int,
        wallet_id: int,
        ceiling_brl: float,
        rebalance_excess: bool = True,
        connector: BrokerConnector | None = None,
        ip_address: str = "",
    ) -> dict[str, Any]:
        if not math.isfinite(ceiling_brl) or float(ceiling_brl) < 0.0:
            raise ValueError("Informe um teto operacional válido (maior ou igual a zero).")

        with get_wallet_lock(wallet_id):
            wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
            if wallet is None:
                raise PermissionError("Carteira não pertence ao usuário autenticado.")

            new_ceiling = round(float(ceiling_brl), 2)
            all_positions = self.trading_repo.list_positions(user_id, wallet_id)
            current_invested = round(sum(p.market_value for p in all_positions), 2)
            sold_orders: list[dict[str, Any]] = []
            liquidated_net = 0.0
            deferred_reason = ""

            if rebalance_excess and current_invested > new_ceiling + 0.01:
                sellable = sorted(
                    [p for p in all_positions if not p.do_not_touch and p.quantity > 0],
                    key=lambda x: (x.market_value, x.pnl_percent),
                    reverse=True,
                )
                if not sellable:
                    deferred_reason = (
                        "Custódia atual excede o novo teto, mas todas as posições abertas estão marcadas como Protegidas."
                    )
                else:
                    global_gate = OperationalGuard.evaluate_global(StateRepository(self.db).get_state())
                    if not global_gate.can_execute_orders:
                        deferred_reason = (
                            f"Servidor em modo {global_gate.effective_mode}: teto salvo e compras bloqueadas, "
                            "mas vendas automáticas de excesso aguardam desbloqueio operacional."
                        )
                    elif not is_b3_market_open():
                        deferred_reason = (
                            "Pregão B3 fechado no momento: teto salvo e compras bloqueadas (sem envio de ordens fora do horário regular)."
                        )
                    else:
                        eff_conn = connector or resolve_connector_for_wallet(wallet, self.wallets_repo)
                        if not bool(eff_conn.health_check().get("connected", False)):
                            deferred_reason = (
                                "Corretora desconectada no momento: teto salvo e compras bloqueadas; reconecte o MT5 para rebalancear a custódia."
                            )
                        else:
                            remaining_invested = current_invested
                            ts_seed = int(time.time())
                            for idx, pos in enumerate(sellable):
                                excess = round(remaining_invested - new_ceiling, 2)
                                if excess <= 0.01:
                                    break
                                est_px = pos.current_price if pos.current_price > 0.0 else pos.entry_price
                                if est_px <= 0.0:
                                    continue
                                sell_qty = min(
                                    pos.quantity,
                                    max(1, int(math.ceil((excess - 1e-6) / est_px))),
                                )
                                cid = f"ceil_{wallet_id}_{ts_seed}_{pos.ticker}_{idx}"
                                order = eff_conn.place_order(
                                    symbol=pos.ticker,
                                    side=OrderSide.SELL,
                                    quantity=sell_qty,
                                    expected_price=est_px,
                                    client_order_id=cid,
                                    bypass_guards=False,
                                )
                                if order.status in (OrderStatus.FILLED, OrderStatus.PARTIAL) and order.quantity > 0:
                                    pnl = self.portfolio_manager.apply_filled_sell(
                                        user_id=user_id,
                                        wallet_id=wallet_id,
                                        order=order,
                                        reasoning=(
                                            f"Rebalanceamento automático para enquadrar custódia no novo Teto IA de R$ {new_ceiling:,.2f}."
                                        ),
                                    )
                                    remaining_invested = max(
                                        0.0,
                                        round(remaining_invested - (order.quantity * est_px), 2),
                                    )
                                    net_got = max(0.0, round(order.total_value - order.fee, 2))
                                    liquidated_net = round(liquidated_net + net_got, 2)
                                    sold_orders.append(
                                        {
                                            "ticker": pos.ticker,
                                            "quantity": order.quantity,
                                            "price": order.price,
                                            "realized_pnl": pnl,
                                        }
                                    )

            fresh_wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id) or wallet
            free_cash = round(float(fresh_wallet.get("free_cash") or 0.0), 2)
            vault_cash = round(float(fresh_wallet.get("vault_reserve_cash") or 0.0), 2)
            init_cap = float(fresh_wallet.get("initial_capital") or 0.0)

            if init_cap <= 0.0 and (free_cash + vault_cash) > 0.0:
                self.wallets_repo.update_wallet_balances(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    free_cash=free_cash,
                    ai_allocated_capital=new_ceiling,
                    vault_reserve_cash=vault_cash,
                    initial_capital=round(free_cash + vault_cash, 2),
                )
            else:
                self.wallets_repo.update_wallet_balances(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    free_cash=free_cash,
                    ai_allocated_capital=new_ceiling,
                    vault_reserve_cash=vault_cash,
                )

            tx_detail = f"Teto de capital da IA definido em R$ {new_ceiling:,.2f}."
            if sold_orders:
                tx_detail += (
                    f" Rebalanceadas {len(sold_orders)} posição(ões) excedente(s), "
                    f"retornando R$ {liquidated_net:,.2f} ao Caixa Livre."
                )
            elif deferred_reason:
                tx_detail += f" ({deferred_reason})"

            self.capital_repo.record_transaction(
                user_id=user_id,
                wallet_id=wallet_id,
                tx_type="SET_AI_CEILING",
                amount=new_ceiling,
                resulting_ai_capital=new_ceiling,
                resulting_vault=vault_cash,
                details=tx_detail,
            )
            self.audit_repo.record_event(
                event_type="SET_AI_CEILING",
                actor_user_id=user_id,
                target_wallet_id=wallet_id,
                ip_address=ip_address,
                details={
                    "ceiling_brl": new_ceiling,
                    "rebalance_excess": bool(rebalance_excess),
                    "rebalanced_positions": len(sold_orders),
                    "liquidated_excess_brl": liquidated_net,
                },
            )
            summary = self.get_capital_summary(user_id, wallet_id, connector=connector)
            summary["rebalanced_positions"] = len(sold_orders)
            summary["liquidated_excess_brl"] = liquidated_net
            summary["sold_orders"] = sold_orders
            summary["rebalance_deferred_reason"] = deferred_reason
            return summary

    def deposit_to_vault(
        self,
        user_id: int,
        wallet_id: int,
        amount: float,
        ip_address: str = "",
    ) -> dict[str, Any]:
        if not math.isfinite(amount) or float(amount) <= 0.0:
            raise ValueError("Informe um valor positivo para proteger no Cofre de Reserva.")

        with get_wallet_lock(wallet_id):
            wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
            if wallet is None:
                raise PermissionError("Carteira não pertence ao usuário autenticado.")

            free_cash = round(float(wallet.get("free_cash") or 0.0), 2)
            req_amt = round(float(amount), 2)
            if req_amt > (free_cash + 1e-6):
                raise ValueError(
                    f"Saldo livre insuficiente na carteira (disponível: R$ {free_cash:,.2f})."
                )

            actual = min(req_amt, free_cash)
            new_free = round(max(0.0, free_cash - actual), 2)
            new_vault = round(float(wallet.get("vault_reserve_cash") or 0.0) + actual, 2)
            ai_cap = round(float(wallet.get("ai_allocated_capital") or 0.0), 2)

            self.wallets_repo.update_wallet_balances(
                user_id=user_id,
                wallet_id=wallet_id,
                free_cash=new_free,
                ai_allocated_capital=ai_cap,
                vault_reserve_cash=new_vault,
            )
            self.capital_repo.record_transaction(
                user_id=user_id,
                wallet_id=wallet_id,
                tx_type="VAULT_LOCK",
                amount=actual,
                resulting_ai_capital=ai_cap,
                resulting_vault=new_vault,
                details=f"Caixa real blindado no Cofre de Reserva: R$ {actual:,.2f}.",
            )
            self.audit_repo.record_event(
                event_type="VAULT_LOCK",
                actor_user_id=user_id,
                target_wallet_id=wallet_id,
                ip_address=ip_address,
                details={"amount": actual, "vault_reserve_cash": new_vault},
            )
            return self.get_capital_summary(user_id, wallet_id)

    def release_from_vault(
        self,
        user_id: int,
        wallet_id: int,
        amount: float,
        ip_address: str = "",
    ) -> dict[str, Any]:
        if not math.isfinite(amount) or float(amount) <= 0.0:
            raise ValueError("Informe um valor positivo para liberar do Cofre de Reserva.")

        with get_wallet_lock(wallet_id):
            wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
            if wallet is None:
                raise PermissionError("Carteira não pertence ao usuário autenticado.")

            vault_cash = round(float(wallet.get("vault_reserve_cash") or 0.0), 2)
            req_amt = round(float(amount), 2)
            if req_amt > (vault_cash + 1e-6):
                raise ValueError(
                    f"Saldo insuficiente no Cofre de Reserva (disponível: R$ {vault_cash:,.2f})."
                )

            actual = min(req_amt, vault_cash)
            new_vault = round(max(0.0, vault_cash - actual), 2)
            new_free = round(float(wallet.get("free_cash") or 0.0) + actual, 2)
            ai_cap = round(float(wallet.get("ai_allocated_capital") or 0.0), 2)

            self.wallets_repo.update_wallet_balances(
                user_id=user_id,
                wallet_id=wallet_id,
                free_cash=new_free,
                ai_allocated_capital=ai_cap,
                vault_reserve_cash=new_vault,
            )
            self.capital_repo.record_transaction(
                user_id=user_id,
                wallet_id=wallet_id,
                tx_type="VAULT_RELEASE",
                amount=actual,
                resulting_ai_capital=ai_cap,
                resulting_vault=new_vault,
                details=f"Saldo liberado do Cofre para Caixa Livre: R$ {actual:,.2f}.",
            )
            self.audit_repo.record_event(
                event_type="VAULT_RELEASE",
                actor_user_id=user_id,
                target_wallet_id=wallet_id,
                ip_address=ip_address,
                details={"amount": actual, "vault_reserve_cash": new_vault},
            )
            return self.get_capital_summary(user_id, wallet_id)

    def set_ai_allocated_capital(
        self,
        user_id: int,
        wallet_id: int,
        ceiling_brl: float,
        rebalance_excess: bool = True,
        connector: BrokerConnector | None = None,
        ip_address: str = "",
    ) -> dict[str, Any]:
        return self.set_ai_allocation_ceiling(
            user_id=user_id,
            wallet_id=wallet_id,
            ceiling_brl=ceiling_brl,
            rebalance_excess=rebalance_excess,
            connector=connector,
            ip_address=ip_address,
        )

    def simulate_deposit(
        self,
        user_id: int,
        wallet_id: int,
        amount: float,
        ip_address: str = "",
    ) -> dict[str, Any]:
        if not settings.IS_SIMULATION:
            raise PermissionError("Operação exclusiva do ambiente de Homologação Simulada.")
        if not math.isfinite(amount) or float(amount) <= 0.0:
            raise ValueError("Informe um valor positivo para aporte simulado.")
        if float(amount) > 100_000_000.0:
            raise ValueError("Valor máximo por aporte simulado excedido.")

        with get_wallet_lock(wallet_id):
            wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
            if wallet is None:
                raise PermissionError("Carteira não pertence ao usuário autenticado.")

            dep_amt = round(float(amount), 2)
            prev_free = round(float(wallet.get("free_cash") or 0.0), 2)
            vault_cash = round(float(wallet.get("vault_reserve_cash") or 0.0), 2)
            prev_init = round(float(wallet.get("initial_capital") or 0.0), 2)
            prev_ai_cap = round(float(wallet.get("ai_allocated_capital") or 0.0), 2)
            invested_val = round(
                sum(p.market_value for p in self.trading_repo.list_positions(user_id, wallet_id)),
                2,
            )
            prev_op_eq = round(prev_free + invested_val, 2)

            new_free = round(prev_free + dep_amt, 2)
            new_init = round(prev_init + dep_amt, 2)
            if prev_ai_cap <= 0.0 or prev_ai_cap >= (prev_op_eq - 0.01):
                new_ai_cap = round(prev_ai_cap + dep_amt, 2)
            else:
                new_ai_cap = prev_ai_cap

            self.wallets_repo.update_wallet_balances(
                user_id=user_id,
                wallet_id=wallet_id,
                free_cash=new_free,
                ai_allocated_capital=new_ai_cap,
                vault_reserve_cash=vault_cash,
                initial_capital=new_init,
            )
            self.capital_repo.record_transaction(
                user_id=user_id,
                wallet_id=wallet_id,
                tx_type="SIM_DEPOSIT",
                amount=dep_amt,
                resulting_ai_capital=new_ai_cap,
                resulting_vault=vault_cash,
                details=f"Aporte simulado creditado: R$ {dep_amt:,.2f}.",
            )
            self.audit_repo.record_event(
                event_type="SIM_DEPOSIT",
                actor_user_id=user_id,
                target_wallet_id=wallet_id,
                ip_address=ip_address,
                details={
                    "amount": dep_amt,
                    "free_cash": new_free,
                    "ai_allocated_capital": new_ai_cap,
                    "initial_capital": new_init,
                },
            )
            return self.get_capital_summary(user_id, wallet_id)

    def simulate_withdraw(
        self,
        user_id: int,
        wallet_id: int,
        amount: float,
        ip_address: str = "",
    ) -> dict[str, Any]:
        if not settings.IS_SIMULATION:
            raise PermissionError("Operação exclusiva do ambiente de Homologação Simulada.")
        if not math.isfinite(amount) or float(amount) <= 0.0:
            raise ValueError("Informe um valor positivo para saque simulado.")
        with get_wallet_lock(wallet_id):
            wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
            if wallet is None:
                raise PermissionError("Carteira não pertence ao usuário autenticado.")
            req_amt = round(float(amount), 2)
            free_cash = round(float(wallet.get("free_cash") or 0.0), 2)
            vault_cash = round(float(wallet.get("vault_reserve_cash") or 0.0), 2)
            d2 = self.capital_repo.get_d2_summary(user_id, wallet_id)
            d2_pending = round(float(d2.get("pending_d2_receivable") or 0.0), 2)
            settled_available = round(max(0.0, free_cash + vault_cash - d2_pending), 2)
            if req_amt > (settled_available + 1e-6):
                raise ValueError(
                    f"Saldo liquidado insuficiente para saque (disponível: R$ {settled_available:,.2f})."
                )
            invested_val = round(
                sum(p.market_value for p in self.trading_repo.list_positions(user_id, wallet_id)),
                2,
            )
            from_vault = min(req_amt, vault_cash)
            from_free = round(max(0.0, req_amt - from_vault), 2)
            new_vault = round(max(0.0, vault_cash - from_vault), 2)
            new_free = round(max(0.0, free_cash - from_free), 2)
            init_cap = round(max(0.0, float(wallet.get("initial_capital") or 0.0) - req_amt), 2)
            ai_cap = round(float(wallet.get("ai_allocated_capital") or 0.0), 2)
            if from_free > 0.0 and ai_cap > 0.0:
                excess_free = max(0.0, free_cash - max(0.0, ai_cap - invested_val))
                ai_reduction = max(0.0, from_free - excess_free)
                ai_cap = round(max(0.0, ai_cap - ai_reduction), 2)
            self.wallets_repo.update_wallet_balances(
                user_id=user_id,
                wallet_id=wallet_id,
                free_cash=new_free,
                ai_allocated_capital=ai_cap,
                vault_reserve_cash=new_vault,
                initial_capital=init_cap,
            )
            self.capital_repo.record_transaction(
                user_id=user_id,
                wallet_id=wallet_id,
                tx_type="SIM_WITHDRAW",
                amount=req_amt,
                resulting_ai_capital=ai_cap,
                resulting_vault=new_vault,
                details=f"Saque simulado efetuado: R$ {req_amt:,.2f}.",
            )
            self.audit_repo.record_event(
                event_type="SIM_WITHDRAW",
                actor_user_id=user_id,
                target_wallet_id=wallet_id,
                ip_address=ip_address,
                details={
                    "amount": req_amt,
                    "free_cash": new_free,
                    "vault_reserve_cash": new_vault,
                    "ai_allocated_capital": ai_cap,
                },
            )
            return self.get_capital_summary(user_id, wallet_id)

    def reset_simulated_wallet(
        self,
        user_id: int,
        wallet_id: int,
        initial_capital: float = 100000.0,
        ip_address: str = "",
    ) -> dict[str, Any]:
        if not settings.IS_SIMULATION:
            raise PermissionError("Operação exclusiva do ambiente de Homologação Simulada.")
        if not math.isfinite(initial_capital) or float(initial_capital) <= 0.0:
            raise ValueError("Informe um capital inicial positivo para resetar a carteira simulada.")
        if float(initial_capital) > 100_000_000.0:
            raise ValueError("Capital inicial excede o limite máximo permitido.")

        cap = round(float(initial_capital), 2)
        with get_wallet_lock(wallet_id):
            wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
            if wallet is None:
                raise PermissionError("Carteira não pertence ao usuário autenticado.")

            now_iso = get_brt_now().isoformat()
            with self.db.transaction() as conn:
                for tbl in (
                    "positions",
                    "trades",
                    "ai_decisions",
                    "equity_snapshots",
                    "d2_settlements",
                    "withdrawal_goals",
                    "capital_transactions",
                ):
                    conn.execute(
                        f"DELETE FROM {tbl} WHERE user_id = ? AND wallet_id = ?",
                        (int(user_id), int(wallet_id)),
                    )
                curr_mode = str(wallet.get("operational_mode") or "").strip().upper()
                restored_mode = (
                    WalletOperationalMode.ACTIVE.value
                    if curr_mode in ("PANIC", "PAUSED_BROKER_ERROR", "")
                    else curr_mode
                )
                conn.execute(
                    """
                    UPDATE user_wallets
                    SET initial_capital = ?, free_cash = ?, ai_allocated_capital = ?,
                        vault_reserve_cash = 0.0, consecutive_errors = 0,
                        operational_mode = ?, pre_panic_mode = '',
                        panic_started_at = NULL, panic_until = NULL, panic_reason = NULL,
                        updated_at = ?
                    WHERE id = ? AND user_id = ?
                    """,
                    (cap, cap, cap, restored_mode, now_iso, int(wallet_id), int(user_id)),
                )

            self.trading_repo.record_equity_snapshot(
                user_id=user_id,
                wallet_id=wallet_id,
                total_equity=cap,
                operational_equity=cap,
                free_cash=cap,
                allocated_capital=0.0,
                vault_reserve_cash=0.0,
                pnl_percent=0.0,
                daily_pnl_percent=0.0,
            )
            self.capital_repo.record_transaction(
                user_id=user_id,
                wallet_id=wallet_id,
                tx_type="SIM_RESET",
                amount=cap,
                resulting_ai_capital=cap,
                resulting_vault=0.0,
                details=f"Carteira simulada resetada com capital inicial de R$ {cap:,.2f}.",
            )
            self.audit_repo.record_event(
                event_type="SIM_WALLET_RESET",
                actor_user_id=user_id,
                target_wallet_id=wallet_id,
                ip_address=ip_address,
                details={"initial_capital": cap},
            )
            return self.get_capital_summary(user_id, wallet_id)

    def manual_close_position(
        self,
        user_id: int,
        wallet_id: int,
        ticker: str,
        quantity: int | None = None,
        allow_protected: bool = False,
        connector: BrokerConnector | None = None,
        ip_address: str = "",
    ) -> dict[str, Any]:
        clean_tk = normalize_b3_ticker(ticker)
        if not clean_tk:
            raise ValueError("Informe um ticker B3 válido.")

        with get_wallet_lock(wallet_id):
            wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
            if wallet is None:
                raise PermissionError("Carteira não pertence ao usuário autenticado.")

            pos = self.trading_repo.get_position(user_id, wallet_id, clean_tk)
            if pos is None or int(pos.quantity) <= 0:
                raise ValueError(f"Posição aberta não encontrada para {clean_tk}.")

            if pos.do_not_touch and not allow_protected:
                raise PermissionError(
                    f"A posição {clean_tk} está marcada como Protegida (Do-Not-Touch). "
                    "Habilite allow_protected para confirmar o encerramento manual."
                )

            sell_qty = int(pos.quantity) if quantity is None else int(quantity)
            if sell_qty <= 0 or sell_qty > int(pos.quantity):
                raise ValueError(
                    f"Quantidade inválida para venda manual em {clean_tk} "
                    f"(disponível: {pos.quantity})."
                )

            today_str = get_brt_now().date().isoformat()
            bought_same_day = (
                pos.opened_at[:10] == today_str
            ) or self.trading_repo.has_same_day_action(
                user_id=user_id,
                wallet_id=wallet_id,
                ticker=clean_tk,
                action="BUY",
                day_iso_prefix=today_str,
            )

            eff_conn = connector or resolve_connector_for_wallet(wallet, self.wallets_repo)
            est_px = pos.current_price if pos.current_price > 0.0 else pos.entry_price
            if est_px <= 0.0:
                raise ValueError(f"Preço de referência inválido para {clean_tk}.")

            cid = f"mclose_{wallet_id}_{int(time.time() * 1000)}_{clean_tk}_{sell_qty}"
            order = eff_conn.place_order(
                symbol=clean_tk,
                side=OrderSide.SELL,
                quantity=sell_qty,
                expected_price=est_px,
                stop_loss=0.0,
                client_order_id=cid,
                bypass_guards=False,
            )
            if order.status not in (OrderStatus.FILLED, OrderStatus.PARTIAL) or int(order.quantity) <= 0:
                raise RuntimeError(
                    order.message or f"Ordem de encerramento manual rejeitada para {clean_tk}."
                )

            order.client_order_id = order.client_order_id or cid
            pnl = self.portfolio_manager.apply_filled_sell(
                user_id=user_id,
                wallet_id=wallet_id,
                order=order,
                reasoning=(
                    f"Encerramento tático manual pelo titular ({order.quantity}/{pos.quantity} ações)."
                ),
                is_day_trade=bought_same_day,
            )

            is_sim_wallet = str(wallet.get("connector_type") or "").strip().lower() == "paper_b3"
            cpf_exempt_sales = self.trading_repo.get_user_month_exempt_stock_sales_total(
                user_id,
                real_wallets_only=not is_sim_wallet,
            )
            tax_warning = ""
            if bought_same_day:
                tax_warning = (
                    "Operação classificada como Day-Trade (compra e venda no mesmo pregão): "
                    "alíquota de 20% sobre lucro líquido, sem isenção mensal de R$ 20 mil."
                )
            elif (
                is_b3_pf_20k_exempt_eligible_stock(clean_tk)
                and cpf_exempt_sales > float(settings.B3_SWING_EXEMPTION_LIMIT)
            ):
                tax_warning = (
                    f"Atenção Fiscal: vendas mensais de ações no CPF atingiram R$ {cpf_exempt_sales:,.2f}, "
                    f"acima da faixa de isenção PF de R$ {settings.B3_SWING_EXEMPTION_LIMIT:,.2f}."
                )

            self.audit_repo.record_event(
                event_type="MANUAL_POSITION_CLOSED",
                actor_user_id=user_id,
                target_wallet_id=wallet_id,
                ip_address=ip_address,
                details={
                    "ticker": clean_tk,
                    "requested_quantity": sell_qty,
                    "sold_quantity": int(order.quantity),
                    "fill_price": round(float(order.price), 4),
                    "realized_pnl": round(float(pnl), 2),
                    "allow_protected": bool(allow_protected),
                    "is_day_trade": bool(bought_same_day),
                },
            )

            return {
                "ticker": clean_tk,
                "sold_quantity": int(order.quantity),
                "remaining_quantity": max(0, int(pos.quantity) - int(order.quantity)),
                "fill_price": round(float(order.price), 4),
                "realized_pnl": round(float(pnl), 2),
                "is_day_trade": bool(bought_same_day),
                "tax_warning": tax_warning,
                "summary": self.get_capital_summary(user_id, wallet_id, connector=connector),
            }

    def manual_update_position_stop_loss(
        self,
        user_id: int,
        wallet_id: int,
        ticker: str,
        new_stop_loss: float,
        connector: BrokerConnector | None = None,
        ip_address: str = "",
    ) -> dict[str, Any]:
        clean_tk = normalize_b3_ticker(ticker)
        if not clean_tk:
            raise ValueError("Informe um ticker B3 válido.")
        if not math.isfinite(new_stop_loss):
            raise ValueError("Informe um valor numérico válido para o Stop-Loss.")

        with get_wallet_lock(wallet_id):
            wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
            if wallet is None:
                raise PermissionError("Carteira não pertence ao usuário autenticado.")

            pos = self.trading_repo.get_position(user_id, wallet_id, clean_tk)
            if pos is None or int(pos.quantity) <= 0:
                raise ValueError(f"Posição aberta não encontrada para {clean_tk}.")

            ref_px = float(pos.current_price if pos.current_price > 0.0 else pos.entry_price)
            max_allowed_sl = round(ref_px * 1.05, 4)
            clean_sl = round(float(new_stop_loss), 2)
            if clean_sl <= 0.0 or clean_sl >= max_allowed_sl:
                raise ValueError(
                    f"Stop-Loss inválido para {clean_tk}: informe um valor maior que zero e "
                    f"inferior a R$ {max_allowed_sl:,.2f} (105% da cotação atual)."
                )

            prev_sl = round(float(pos.stop_loss), 4)
            self.trading_repo.update_position_stop(
                user_id=user_id,
                wallet_id=wallet_id,
                ticker=clean_tk,
                new_stop_loss=clean_sl,
            )

            broker_sl_synced = False
            eff_conn = connector
            ctype = str(wallet.get("connector_type") or "")
            if eff_conn is None and is_connector_ready(ctype):
                try:
                    eff_conn = resolve_connector_for_wallet(wallet, self.wallets_repo)
                except Exception:
                    eff_conn = None
            if eff_conn is not None and hasattr(eff_conn, "update_position_stop_loss"):
                try:
                    broker_sl_synced = bool(
                        eff_conn.update_position_stop_loss(clean_tk, int(pos.ticket), clean_sl)
                    )
                except Exception:
                    broker_sl_synced = False

            self.audit_repo.record_event(
                event_type="MANUAL_STOP_LOSS_UPDATED",
                actor_user_id=user_id,
                target_wallet_id=wallet_id,
                ip_address=ip_address,
                details={
                    "ticker": clean_tk,
                    "previous_stop_loss": prev_sl,
                    "new_stop_loss": clean_sl,
                    "broker_sl_synced": broker_sl_synced,
                },
            )

            updated_pos = self.trading_repo.get_position(user_id, wallet_id, clean_tk)
            return {
                "ticker": clean_tk,
                "previous_stop_loss": prev_sl,
                "new_stop_loss": clean_sl,
                "broker_sl_synced": broker_sl_synced,
                "position": updated_pos.to_dict() if updated_pos is not None else None,
            }

    def request_withdrawal_liquidation(
        self,
        user_id: int,
        wallet_id: int,
        amount: float,
        mode: str,
        connector: BrokerConnector | None = None,
        ip_address: str = "",
    ) -> dict[str, Any]:
        if not math.isfinite(amount) or float(amount) <= 0.0:
            raise ValueError("Informe um valor positivo para liquidação de resgate.")
        clean_mode = (mode or "instant").strip().lower()
        if clean_mode not in ("instant", "on_profit"):
            raise ValueError("Modo inválido. Escolha 'instant' ou 'on_profit'.")

        req_amt = round(float(amount), 2)
        with get_wallet_lock(wallet_id):
            snap = self.portfolio_manager.get_portfolio_snapshot(user_id, wallet_id)

            if clean_mode == "on_profit":
                target_eq = round(float(snap["operational_equity"]) + req_amt, 2)
                goal = self.capital_repo.create_withdrawal_goal(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    amount=req_amt,
                    mode="on_profit",
                    target_equity=target_eq,
                )
                self.capital_repo.record_transaction(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    tx_type="WITHDRAWAL_GOAL_SET",
                    amount=req_amt,
                    resulting_ai_capital=float(snap["ai_allocated_capital"]),
                    resulting_vault=float(snap["vault_reserve_cash"]),
                    details=(
                        f"Meta de resgate no lucro agendada: R$ {req_amt:,.2f} "
                        f"ao atingir R$ {target_eq:,.2f}."
                    ),
                )
                self.audit_repo.record_event(
                    event_type="WITHDRAWAL_GOAL_SET",
                    actor_user_id=user_id,
                    target_wallet_id=wallet_id,
                    ip_address=ip_address,
                    details={"amount": req_amt, "target_equity": target_eq},
                )
                return {
                    "mode": "on_profit",
                    "goal": goal,
                    "summary": self.get_capital_summary(user_id, wallet_id, connector=connector),
                }

            wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
            if wallet is None:
                raise PermissionError("Carteira não pertence ao usuário autenticado.")

            eff_conn = connector or resolve_connector_for_wallet(wallet, self.wallets_repo)
            free_cash = float(wallet.get("free_cash") or 0.0)
            needed_from_positions = max(0.0, round(req_amt - free_cash, 2))
            sold_orders: list[dict[str, Any]] = []
            liquidation_deferred_reason = ""

            if needed_from_positions > 0.01:
                positions = [
                    p
                    for p in self.trading_repo.list_positions(user_id, wallet_id)
                    if not p.do_not_touch and p.quantity > 0
                ]
                liq_total = sum(p.market_value for p in positions if p.market_value > 0.0)
                if liq_total > 0.0:
                    global_state = StateRepository(self.db).get_state(auto_expire_panic=True)
                    global_gate = OperationalGuard.evaluate_global(global_state)
                    w_mode = str(wallet.get("operational_mode") or "").strip().upper()
                    if not global_gate.can_execute_orders:
                        liquidation_deferred_reason = (
                            f"Servidor em modo {global_gate.effective_mode}: venda imediata bloqueada."
                        )
                    elif w_mode in (
                        "MAINTENANCE",
                        "PANIC",
                        "PAUSED_UNCONFIGURED",
                        "PAUSED_BROKER_ERROR",
                    ):
                        liquidation_deferred_reason = (
                            f"Carteira em modo {w_mode}: venda imediata bloqueada."
                        )
                    elif not is_b3_market_open():
                        liquidation_deferred_reason = (
                            "Pregão B3 fechado no momento: liquidação de ativos aguarda abertura regular."
                        )
                    elif not bool(eff_conn.health_check().get("connected", False)):
                        liquidation_deferred_reason = (
                            "Corretora desconectada no momento: liquidação de ativos bloqueada."
                        )
                    else:
                        fee_slippage_buffer = (
                            1.0
                            + max(0.0, float(settings.B3_FEE_RATE))
                            + max(0.0, float(settings.MAX_SLIPPAGE_PERCENT))
                            + 0.002
                        )
                        gross_needed = needed_from_positions * fee_slippage_buffer
                        ratio = min(1.0, gross_needed / liq_total)
                        rem_needed = needed_from_positions
                        ts_seed = int(time.time())
                        for idx, pos in enumerate(positions):
                            if rem_needed <= 0.01:
                                break
                            est_px = (
                                pos.current_price if pos.current_price > 0.0 else pos.entry_price
                            )
                            if est_px <= 0.0:
                                continue
                            prop_qty = int(math.ceil((pos.market_value * ratio) / est_px))
                            min_cover_qty = int(
                                math.ceil((rem_needed * fee_slippage_buffer) / est_px)
                            )
                            target_qty = (
                                max(prop_qty, min_cover_qty)
                                if idx == len(positions) - 1
                                else min(max(1, prop_qty), max(1, min_cover_qty))
                            )
                            sell_qty = max(1, min(pos.quantity, target_qty))
                            cid = f"wd_{wallet_id}_{ts_seed}_{pos.ticker}_{idx}"
                            order = eff_conn.place_order(
                                symbol=pos.ticker,
                                side=OrderSide.SELL,
                                quantity=sell_qty,
                                expected_price=est_px,
                                client_order_id=cid,
                                bypass_guards=False,
                            )
                            if (
                                order.status in (OrderStatus.FILLED, OrderStatus.PARTIAL)
                                and order.quantity > 0
                            ):
                                pnl = self.portfolio_manager.apply_filled_sell(
                                    user_id=user_id,
                                    wallet_id=wallet_id,
                                    order=order,
                                    reasoning=(
                                        f"Liquidação de custódia para resgate de R$ {req_amt:,.2f}."
                                    ),
                                )
                                net_got = max(0.0, order.total_value - order.fee)
                                rem_needed = max(0.0, rem_needed - net_got)
                                sold_orders.append(
                                    {
                                        "ticker": pos.ticker,
                                        "quantity": order.quantity,
                                        "price": order.price,
                                        "realized_pnl": pnl,
                                    }
                                )

            fresh_wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
            if fresh_wallet is None:
                raise RuntimeError("Carteira indisponível após liquidação.")

            post_invested = round(
                sum(p.market_value for p in self.trading_repo.list_positions(user_id, wallet_id)),
                2,
            )
            updated_free = float(fresh_wallet.get("free_cash") or 0.0)
            shielded = round(min(req_amt, updated_free), 2)
            final_free = round(max(0.0, updated_free - shielded), 2)
            final_vault = round(float(fresh_wallet.get("vault_reserve_cash") or 0.0) + shielded, 2)
            prev_ai_cap = float(fresh_wallet.get("ai_allocated_capital") or 0.0)
            if prev_ai_cap > 0.0 and shielded > 0.0:
                excess_free = max(0.0, updated_free - max(0.0, prev_ai_cap - post_invested))
                ai_reduction = max(0.0, shielded - excess_free)
                final_ai_cap = round(max(0.0, prev_ai_cap - ai_reduction), 2)
            else:
                final_ai_cap = round(prev_ai_cap, 2) if prev_ai_cap > 0.0 else 0.0

            if shielded > 0.0:
                self.wallets_repo.update_wallet_balances(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    free_cash=final_free,
                    ai_allocated_capital=final_ai_cap,
                    vault_reserve_cash=final_vault,
                )

            d2_after = self.capital_repo.get_d2_summary(user_id, wallet_id)
            d2_pending_after = round(float(d2_after.get("pending_d2_receivable") or 0.0), 2)
            settled_after = round(max(0.0, final_free + final_vault - d2_pending_after), 2)
            has_unsettled_d2 = bool(sold_orders) or (
                shielded > 0.0 and settled_after + 0.01 < final_vault
            )

            if shielded <= 0.0:
                settlement_status = "DEFERRED"
            elif has_unsettled_d2:
                settlement_status = "PENDING_SETTLEMENT"
            else:
                settlement_status = "COMPLETED"

            if shielded > 0.0 and settlement_status == "PENDING_SETTLEMENT":
                existing_active = self.capital_repo.get_active_withdrawal_goal(user_id, wallet_id)
                if existing_active is None:
                    created_goal = self.capital_repo.create_withdrawal_goal(
                        user_id=user_id,
                        wallet_id=wallet_id,
                        amount=shielded,
                        mode="instant",
                        target_equity=None,
                    )
                    if created_goal and created_goal.get("id"):
                        self.capital_repo.complete_withdrawal_goal(
                            user_id=user_id,
                            wallet_id=wallet_id,
                            goal_id=int(created_goal["id"]),
                            status="PENDING_SETTLEMENT",
                        )

            tx_note = (
                f"Resgate preparado: R$ {shielded:,.2f} isolados no Cofre "
                f"(status: {settlement_status})."
            )
            if liquidation_deferred_reason:
                tx_note += f" {liquidation_deferred_reason}"

            self.capital_repo.record_transaction(
                user_id=user_id,
                wallet_id=wallet_id,
                tx_type="WITHDRAWAL_LIQUIDATION",
                amount=shielded,
                resulting_ai_capital=final_ai_cap,
                resulting_vault=final_vault,
                details=tx_note,
            )
            self.audit_repo.record_event(
                event_type="WITHDRAWAL_LIQUIDATION",
                actor_user_id=user_id,
                target_wallet_id=wallet_id,
                ip_address=ip_address,
                details={
                    "requested": req_amt,
                    "shielded": shielded,
                    "sold_positions": len(sold_orders),
                    "settlement_status": settlement_status,
                    "deferred_reason": liquidation_deferred_reason,
                },
            )
            return {
                "mode": "instant",
                "requested_amount": req_amt,
                "shielded_amount": shielded,
                "settlement_status": settlement_status,
                "liquidation_deferred_reason": liquidation_deferred_reason,
                "sold_orders": sold_orders,
                "summary": self.get_capital_summary(user_id, wallet_id, connector=connector),
            }

    def check_and_trigger_profit_goal(
        self,
        user_id: int,
        wallet_id: int,
        current_equity: float,
        connector: BrokerConnector,
    ) -> bool:
        with get_wallet_lock(wallet_id):
            goal = self.capital_repo.get_active_withdrawal_goal(user_id, wallet_id)
            if goal is None or str(goal.get("mode") or "") != "on_profit":
                return False
            target_eq = float(goal.get("target_equity") or 0.0)
            amt = float(goal.get("amount") or 0.0)
            if target_eq <= 0.0 or amt <= 0.0 or float(current_equity) < target_eq:
                return False

            wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
            if wallet is None:
                return False
            free_cash = float(wallet.get("free_cash") or 0.0)
            if free_cash + 0.01 < amt:
                global_state = StateRepository(self.db).get_state(auto_expire_panic=True)
                global_gate = OperationalGuard.evaluate_global(global_state)
                w_mode = str(wallet.get("operational_mode") or "").strip().upper()
                if (
                    not global_gate.can_execute_orders
                    or w_mode
                    in ("MAINTENANCE", "PANIC", "PAUSED_UNCONFIGURED", "PAUSED_BROKER_ERROR")
                    or not is_b3_market_open()
                    or not bool(connector.health_check().get("connected", False))
                ):
                    return False

            goal_id = int(goal["id"])
            res = self.request_withdrawal_liquidation(
                user_id=user_id,
                wallet_id=wallet_id,
                amount=amt,
                mode="instant",
                connector=connector,
                ip_address="engine",
            )
            shielded = float(res.get("shielded_amount") or 0.0)
            if shielded <= 0.0:
                return False

            final_status = (
                "PENDING_SETTLEMENT"
                if str(res.get("settlement_status") or "") == "PENDING_SETTLEMENT"
                else "COMPLETED"
            )
            self.capital_repo.complete_withdrawal_goal(
                user_id=user_id,
                wallet_id=wallet_id,
                goal_id=goal_id,
                status=final_status,
            )
            return True

    def cancel_withdrawal_goal(
        self,
        user_id: int,
        wallet_id: int,
        goal_id: int,
        ip_address: str = "",
    ) -> None:
        with get_wallet_lock(wallet_id):
            wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
            if wallet is None:
                raise PermissionError("Carteira não pertence ao usuário autenticado.")
            self.capital_repo.complete_withdrawal_goal(
                user_id=user_id,
                wallet_id=wallet_id,
                goal_id=int(goal_id),
                status="CANCELLED",
            )
            self.audit_repo.record_event(
                event_type="WITHDRAWAL_GOAL_CANCELLED",
                actor_user_id=user_id,
                target_wallet_id=wallet_id,
                ip_address=ip_address,
                details={"goal_id": int(goal_id)},
            )

    def get_capital_summary(
        self,
        user_id: int,
        wallet_id: int,
        connector: BrokerConnector | None = None,
        passive: bool = False,
    ) -> dict[str, Any]:
        ctx = nullcontext() if passive else get_wallet_lock(wallet_id)
        with ctx:
            snap = self.portfolio_manager.get_portfolio_snapshot(
                user_id,
                wallet_id,
                passive=passive,
            )
            d2 = self.capital_repo.get_d2_summary(
                user_id,
                wallet_id,
                passive=passive,
            )
            d2_pending = round(float(d2["pending_d2_receivable"]), 2)

            if not passive and d2_pending <= 0.0:
                with self.db.readonly() as conn:
                    pending_goals = conn.execute(
                        """
                        SELECT id FROM withdrawal_goals
                        WHERE user_id = ? AND wallet_id = ? AND status = 'PENDING_SETTLEMENT'
                        """,
                        (int(user_id), int(wallet_id)),
                    ).fetchall()
                for pg in pending_goals:
                    self.capital_repo.complete_withdrawal_goal(
                        user_id=user_id,
                        wallet_id=wallet_id,
                        goal_id=int(pg["id"]),
                        status="COMPLETED",
                    )

            active_goal = self.capital_repo.get_active_withdrawal_goal(user_id, wallet_id)
            is_sim_wallet = str(snap.get("connector_type") or "").strip().lower() == "paper_b3"
            month_sells = self.trading_repo.get_month_sell_trades(user_id, wallet_id)
            cpf_exempt_sales = self.trading_repo.get_user_month_exempt_stock_sales_total(
                user_id,
                real_wallets_only=not is_sim_wallet,
            )
            tax_20k = self.tax_guard.summarize_month(
                month_sells,
                cpf_total_exempt_sales=cpf_exempt_sales,
            ).to_dict()
            txs = self.capital_repo.list_transactions(user_id, wallet_id, limit=40)

            total_liquid_cash = round(float(snap["free_cash"]) + float(snap["vault_reserve_cash"]), 2)
            withdrawable_now = round(max(0.0, total_liquid_cash - d2_pending), 2)
            next_d2_date = next(
                (
                    str(item["settlement_date"])
                    for item in d2["schedule"]
                    if float(item.get("net_sell_amount") or 0.0) > 0.0
                ),
                None,
            )

            broker_connected: bool | None = None
            if connector is not None and not passive:
                broker_connected = bool(connector.health_check().get("connected", False))

            return {
                "wallet_id": int(wallet_id),
                "free_cash": snap["free_cash"],
                "allocated_capital": snap["invested_value"],
                "invested_value": snap["invested_value"],
                "excess_over_ai_ceiling": snap["excess_over_ai_ceiling"],
                "ai_allocated_capital": snap["ai_allocated_capital"],
                "available_for_ai": snap["available_for_ai"],
                "buying_power": snap["available_for_ai"],
                "vault_reserve_cash": snap["vault_reserve_cash"],
                "initial_capital": snap["initial_capital"],
                "total_equity": snap["total_equity"],
                "operational_equity": snap["operational_equity"],
                "unrealized_pnl": snap["unrealized_pnl"],
                "cumulative_realized_pnl": snap["realized_pnl_total"],
                "realized_pnl_total": snap["realized_pnl_total"],
                "withdrawable_now": withdrawable_now,
                "settled_withdrawable_cash": withdrawable_now,
                "d2_pending_total": d2_pending,
                "unsettled_d2_cash": d2_pending,
                "next_d2_settlement_date": next_d2_date,
                "d2_schedule": d2["schedule"],
                "active_goal": active_goal,
                "tax_20k": tax_20k,
                "transactions": txs,
                "broker_connected": broker_connected,
                "is_simulation": bool(settings.IS_SIMULATION or is_sim_wallet),
            }

    def get_capital_overview(
        self,
        user_id: int,
        wallet_id: int,
        connector: BrokerConnector | None = None,
        passive: bool = False,
    ) -> dict[str, Any]:
        return self.get_capital_summary(
            user_id=user_id,
            wallet_id=wallet_id,
            connector=connector,
            passive=passive,
        )
