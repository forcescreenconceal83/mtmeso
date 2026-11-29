# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
import importlib
import inspect
import threading
import time
from typing import Any

from brokers.base import BrokerConnector
from brokers.registry import is_connector_ready
from config.settings import OWNER_USER_ID, settings
from domain.b3_rules import (
    format_brl,
    get_brt_now,
    is_b3_near_closing_auction,
    is_b3_pf_20k_exempt_eligible_stock,
    normalize_b3_ticker,
)
from domain.b3_tax_guard import B3TaxGuard
from domain.financial_firewall import FinancialFirewall
from domain.models import (
    GlobalOperationalMode,
    MarketCycleSnapshot,
    OrderSide,
    OrderStatus,
    WalletOperationalMode,
)
from domain.operational_guard import OperationalGuard, parse_iso_brt
from engine.panic_service import PanicService
from notifications.telegram_client import TelegramClient
from observability.logger import get_logger
from quant.decision import DecisionEngine
from quant.risk_manager import WalletRiskManager
from storage.audit_repo import AuditRepository
from storage.connection import DatabaseConnection
from storage.trading_repo import TradingRepository
from storage.wallets_repo import WalletsRepository
from wallets.capital_service import WalletCapitalService
from wallets.portfolio_manager import WalletPortfolioManager
from wallets.runtime_registry import (
    discard_wallet_lock,
    get_wallet_lock,
    resolve_connector_for_wallet,
)

logger = get_logger("engine.wallet_cycle")


def _resolve_corporate_action_guard_cls() -> type[Any] | None:
    for mod_name in (
        "domain.corporate_actions",
        "domain.corporate_action_guard",
        "domain.corporate_events",
        "quant.corporate_actions",
    ):
        try:
            mod = importlib.import_module(mod_name)
            cls = getattr(mod, "CorporateActionGuard", None)
            if cls is not None:
                return cls
        except Exception:
            continue
    return None


def _extract_ticker_atr(snapshot: MarketCycleSnapshot, ticker: str) -> float:
    norm = normalize_b3_ticker(ticker)
    tech = snapshot.technicals.get(ticker) or snapshot.technicals.get(norm)
    if tech is None:
        return 0.0
    if isinstance(tech, dict):
        return max(0.0, float(tech.get("atr", 0.0) or 0.0))
    return max(0.0, float(getattr(tech, "atr", 0.0) or 0.0))


class WalletCycleRunner:
    def __init__(
        self,
        db: DatabaseConnection | None = None,
        firewall: FinancialFirewall | None = None,
        tax_guard: B3TaxGuard | None = None,
        panic_service: PanicService | None = None,
        telegram: TelegramClient | None = None,
        max_workers: int = 4,
    ) -> None:
        self.db = db or DatabaseConnection()
        self.wallets_repo = WalletsRepository(self.db)
        self.trading_repo = TradingRepository(self.db)
        self.audit_repo = AuditRepository(self.db)
        self.portfolio_manager = WalletPortfolioManager(self.db)
        self.capital_service = WalletCapitalService(self.db)
        self.decision_engine = DecisionEngine()
        self.risk_manager = WalletRiskManager()
        self.firewall = firewall or FinancialFirewall(
            max_single_order_notional=settings.MAX_SINGLE_ORDER_NOTIONAL,
            max_orders_per_minute=settings.MAX_ORDERS_PER_MINUTE,
        )
        self.tax_guard = tax_guard or B3TaxGuard(
            exemption_limit=settings.B3_SWING_EXEMPTION_LIMIT,
            guard_buffer=settings.B3_SWING_EXEMPTION_GUARD_BUFFER,
        )
        self.telegram = telegram or TelegramClient()
        self.panic_service = panic_service or PanicService(db=self.db, telegram=self.telegram)

        self._snapshot_throttle_lock = threading.Lock()
        self._last_snapshot_mono: dict[int, float] = {}
        self._last_recorded_snapshot: dict[int, tuple[str, float]] = {}

        self._alert_dedup_lock = threading.Lock()
        self._alert_dedup_mono: dict[str, float] = {}

        self._executor_lock = threading.Lock()
        self._max_workers = max(1, int(max_workers))
        self._executor: ThreadPoolExecutor | None = ThreadPoolExecutor(
            max_workers=self._max_workers,
            thread_name_prefix="cortex-wallet",
        )

    def _get_executor(self) -> ThreadPoolExecutor:
        with self._executor_lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=self._max_workers,
                    thread_name_prefix="cortex-wallet",
                )
            return self._executor

    def shutdown(self) -> None:
        with self._executor_lock:
            ex = self._executor
            self._executor = None
        if ex is not None:
            ex.shutdown(wait=False, cancel_futures=True)

    def prune_deleted_wallet_state(self, active_wallet_ids: set[int]) -> None:
        stale_ids: list[int] = []
        with self._snapshot_throttle_lock:
            for wid in list(self._last_snapshot_mono.keys()):
                if wid not in active_wallet_ids:
                    self._last_snapshot_mono.pop(wid, None)
                    self._last_recorded_snapshot.pop(wid, None)
                    stale_ids.append(wid)
            for wid in list(self._last_recorded_snapshot.keys()):
                if wid not in active_wallet_ids:
                    self._last_recorded_snapshot.pop(wid, None)
                    if wid not in stale_ids:
                        stale_ids.append(wid)
        for wid in stale_ids:
            discard_wallet_lock(wid)

    def _should_record_equity_snapshot(
        self,
        user_id: int,
        wallet_id: int,
        today_str: str,
        total_equity: float,
        market_open: bool,
        min_interval_sec: float = 60.0,
    ) -> bool:
        now_m = time.monotonic()
        with self._snapshot_throttle_lock:
            prev_mono = self._last_snapshot_mono.get(wallet_id)
            if prev_mono is not None and (now_m - prev_mono) < min_interval_sec:
                return False
            cached_prev = self._last_recorded_snapshot.get(wallet_id)

        if cached_prev is None:
            db_last = self.trading_repo.get_latest_equity_snapshot(user_id, wallet_id)
            if db_last is not None:
                cached_prev = (
                    str(db_last.get("snapshot_date") or ""),
                    float(db_last.get("total_equity") or 0.0),
                )
                with self._snapshot_throttle_lock:
                    self._last_recorded_snapshot.setdefault(wallet_id, cached_prev)

        has_today_snapshot = cached_prev is not None and cached_prev[0] == today_str
        equity_changed = (
            cached_prev is None or abs(float(total_equity) - float(cached_prev[1])) >= 0.01
        )
        if not (bool(market_open) or (not has_today_snapshot) or equity_changed):
            return False

        with self._snapshot_throttle_lock:
            if len(self._last_snapshot_mono) >= 512 and wallet_id not in self._last_snapshot_mono:
                oldest = sorted(self._last_snapshot_mono.items(), key=lambda kv: kv[1])[:128]
                for k, _ in oldest:
                    self._last_snapshot_mono.pop(k, None)
                    self._last_recorded_snapshot.pop(k, None)
            self._last_snapshot_mono[wallet_id] = now_m
            self._last_recorded_snapshot[wallet_id] = (today_str, round(float(total_equity), 2))
        return True

    def _should_emit_proactive_alert(self, dedup_key: str, cooldown_sec: float) -> bool:
        now_m = time.monotonic()
        with self._alert_dedup_lock:
            prev = self._alert_dedup_mono.get(dedup_key)
            if prev is not None and (now_m - prev) < max(1.0, float(cooldown_sec)):
                return False
            if len(self._alert_dedup_mono) >= 512 and dedup_key not in self._alert_dedup_mono:
                oldest = sorted(self._alert_dedup_mono.items(), key=lambda kv: kv[1])[:128]
                for k, _ in oldest:
                    self._alert_dedup_mono.pop(k, None)
            self._alert_dedup_mono[dedup_key] = now_m
            return True

    def _notify_trade(
        self,
        user_id: int,
        wallet_row: dict[str, Any],
        message: str,
    ) -> None:
        chat_id = str(wallet_row.get("telegram_chat_id") or "").strip()
        if chat_id:
            self.telegram.send_wallet_notification(chat_id, message)
        elif int(user_id) == OWNER_USER_ID:
            self.telegram.send_admin_alert(message)

    def _run_corporate_action_guard(
        self,
        user_id: int,
        wallet_id: int,
        wallet_row: dict[str, Any],
        positions: list[Any],
        snapshot: MarketCycleSnapshot,
        connector: BrokerConnector | None,
    ) -> set[str]:
        cls = _resolve_corporate_action_guard_cls()
        if cls is None or not positions:
            return set()
        try:
            init_sig = inspect.signature(cls.__init__)
            if "db" in init_sig.parameters or len(init_sig.parameters) > 1:
                guard = cls(self.db)
            else:
                guard = cls()
            fn = getattr(guard, "inspect_and_apply", None)
            if fn is None:
                return set()
            sig = inspect.signature(fn)
            candidate_kwargs: dict[str, Any] = {
                "user_id": user_id,
                "wallet_id": wallet_id,
                "wallet_row": wallet_row,
                "positions": positions,
                "quotes": snapshot.quotes,
                "corporate_events": getattr(snapshot, "corporate_events", {}),
                "events": getattr(snapshot, "corporate_events", {}),
                "snapshot": snapshot,
                "connector": connector,
                "trading_repo": self.trading_repo,
                "audit_repo": self.audit_repo,
            }
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if has_var_kw:
                bound_kwargs = {
                    k: v
                    for k, v in candidate_kwargs.items()
                    if k in ("user_id", "wallet_id", "positions", "quotes", "corporate_events", "connector")
                }
            else:
                bound_kwargs = {
                    name: candidate_kwargs[name]
                    for name in sig.parameters
                    if name in candidate_kwargs
                }
            out = fn(**bound_kwargs)
            raw_holds: Any = None
            if isinstance(out, dict):
                raw_holds = out.get("split_holds") or out.get("held_tickers") or []
            elif hasattr(out, "split_holds"):
                raw_holds = getattr(out, "split_holds", None) or []
            elif isinstance(out, (set, list, tuple)):
                raw_holds = out
            if not raw_holds:
                return set()
            return {normalize_b3_ticker(str(t)) for t in raw_holds if str(t).strip()}
        except Exception as exc:
            logger.warning(
                "Falha ao inspecionar eventos corporativos na carteira %d: %s",
                wallet_id,
                exc,
            )
            return set()

    def _call_evaluate_open_position_exit(
        self,
        pos: Any,
        current_price: float,
        wallet_row: dict[str, Any],
        bought_same_day: bool,
        atr: float,
    ) -> tuple[str | None, int, float, bool, str]:
        sig = inspect.signature(self.risk_manager.evaluate_open_position_exit)
        params = sig.parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs: dict[str, Any] = {
            "pos": pos,
            "current_price": current_price,
            "wallet_row": wallet_row,
            "bought_same_day": bought_same_day,
        }
        if "atr" in params or has_var_kw:
            kwargs["atr"] = atr
        elif "atr_value" in params:
            kwargs["atr_value"] = atr
        return self.risk_manager.evaluate_open_position_exit(**kwargs)

    def _execute_sell_order(
        self,
        user_id: int,
        wallet_id: int,
        wallet_row: dict[str, Any],
        connector: BrokerConnector,
        cycle_id: str,
        ticker: str,
        quantity: int,
        ref_price: float,
        reasoning: str,
        bought_same_day: bool,
        is_emergency: bool = False,
        cancel_event: threading.Event | None = None,
        pending_notifications: list[tuple[int, dict[str, Any], str]] | None = None,
    ) -> tuple[bool, float, float]:
        if cancel_event is not None and cancel_event.is_set():
            return False, 0.0, 0.0

        coid = self.firewall.generate_client_order_id(
            wallet_id=wallet_id,
            cycle_id=cycle_id,
            symbol=ticker,
            side=OrderSide.SELL.value,
            quantity=quantity,
        )
        if (
            self.firewall.get_cached_execution(coid) is not None
            or self.trading_repo.find_trade_by_client_order_id(user_id, wallet_id, coid) is not None
        ):
            return False, 0.0, 0.0

        verdict = self.firewall.validate_order(
            symbol=ticker,
            side=OrderSide.SELL.value,
            quantity=quantity,
            price=ref_price,
            wallet_id=wallet_id,
            is_emergency_liquidation=is_emergency,
        )
        if not verdict.allowed:
            logger.warning(
                "Firewall bloqueou venda em %s (carteira %d): %s",
                ticker,
                wallet_id,
                verdict.reason,
            )
            return False, 0.0, 0.0

        if cancel_event is not None and cancel_event.is_set():
            return False, 0.0, 0.0

        order = connector.place_order(
            symbol=ticker,
            side=OrderSide.SELL,
            quantity=quantity,
            expected_price=ref_price,
            stop_loss=0.0,
            client_order_id=coid,
            bypass_guards=is_emergency,
        )
        if order.status not in (OrderStatus.FILLED, OrderStatus.PARTIAL) or order.quantity <= 0:
            logger.warning(
                "Venda rejeitada na corretora para %s (carteira %d): %s",
                ticker,
                wallet_id,
                order.message,
            )
            return False, 0.0, 0.0

        order.client_order_id = order.client_order_id or coid
        self.firewall.record_execution(
            coid,
            {
                "order_id": order.order_id,
                "status": order.status.value,
                "quantity": order.quantity,
                "price": order.price,
            },
        )
        pnl = self.portfolio_manager.apply_filled_sell(
            user_id=user_id,
            wallet_id=wallet_id,
            order=order,
            reasoning=reasoning,
            is_day_trade=bought_same_day,
        )
        notif_msg = (
            f"[{settings.ENVIRONMENT_LABEL}] VENDA EXECUTADA — {ticker}\n"
            f"Carteira: {wallet_row.get('name')}\n"
            f"Qtd: {order.quantity} @ {format_brl(order.price)}\n"
            f"Resultado líquido: {format_brl(pnl)}\n"
            f"Motivo: {reasoning[:180]}"
        )
        if pending_notifications is not None:
            pending_notifications.append((user_id, dict(wallet_row), notif_msg))
        else:
            self._notify_trade(user_id, wallet_row, notif_msg)
        return True, round(order.quantity * order.price, 2), round(pnl, 2)

    def _run_wallet_step_inner(
        self,
        wallet_row: dict[str, Any],
        snapshot: MarketCycleSnapshot,
        global_state: dict[str, Any],
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        user_id = int(wallet_row["user_id"])
        wallet_id = int(wallet_row["id"])
        actor_name = str(wallet_row.get("username") or f"user_{user_id}")
        auto_panic_reason: str | None = None
        pending_notifications: list[tuple[int, dict[str, Any], str]] = []

        if cancel_event is not None and cancel_event.is_set():
            return {
                "ok": False,
                "wallet_id": wallet_id,
                "user_id": user_id,
                "username": actor_name,
                "error": "Ciclo cancelado antes da aquisição do lock.",
            }

        w_lock = get_wallet_lock(wallet_id)
        acquired = w_lock.acquire(timeout=max(1.5, settings.WALLET_EXECUTION_TIMEOUT_SECONDS - 0.5))
        if not acquired:
            raise TimeoutError(
                f"Não foi possível adquirir o lock da carteira {wallet_id} dentro do tempo limite."
            )

        buys_executed = 0
        sells_executed = 0
        decisions_logged = 0

        try:
            fresh_wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id) or dict(
                wallet_row
            )
            if "username" not in fresh_wallet and "username" in wallet_row:
                fresh_wallet["username"] = wallet_row["username"]

            if (
                str(fresh_wallet.get("operational_mode") or "").upper()
                == WalletOperationalMode.PANIC.value
            ):
                until_dt = parse_iso_brt(fresh_wallet.get("panic_until"))
                if until_dt is not None and get_brt_now() >= until_dt:
                    restored_w = self.wallets_repo.clear_wallet_panic(
                        user_id, wallet_id, restore_mode=None
                    )
                    self.audit_repo.record_event(
                        event_type="WALLET_PANIC_AUTO_EXPIRED",
                        actor_user_id=user_id,
                        target_wallet_id=wallet_id,
                        ip_address="system",
                        details={
                            "expired_at": get_brt_now().isoformat(),
                            "restored_mode": restored_w.get("operational_mode"),
                        },
                    )
                    fresh_wallet = (
                        self.wallets_repo.get_owned_wallet(user_id, wallet_id) or fresh_wallet
                    )

            gate = OperationalGuard.evaluate_wallet(global_state, fresh_wallet)

            ctype = str(fresh_wallet.get("connector_type") or "")
            is_sim_wallet = ctype.strip().lower() == "paper_b3"
            connector: BrokerConnector | None = None
            if is_connector_ready(ctype):
                connector = resolve_connector_for_wallet(
                    fresh_wallet, wallets_repo=self.wallets_repo
                )

            today_str = get_brt_now().date().isoformat()

            if (
                settings.IS_PRODUCTION
                and connector is not None
                and not (cancel_event is not None and cancel_event.is_set())
            ):
                try:
                    sync_res = self.capital_service.sync_with_broker(
                        user_id=user_id,
                        wallet_id=wallet_id,
                        connector=connector,
                    )
                    if bool(sync_res.get("synced", False)):
                        fresh_wallet = (
                            self.wallets_repo.get_owned_wallet(user_id, wallet_id) or fresh_wallet
                        )
                        gate = OperationalGuard.evaluate_wallet(global_state, fresh_wallet)
                    elif snapshot.market_open and self._should_emit_proactive_alert(
                        f"bridge_offline:{wallet_id}:{today_str}",
                        cooldown_sec=1800.0,
                    ):
                        offline_msg = (
                            f"[{settings.ENVIRONMENT_LABEL}] ALERTA MT5 BRIDGE / CORRETORA OFFLINE\n"
                            f"Carteira: {fresh_wallet.get('name')} (#{wallet_id})\n"
                            f"Pregão B3 em andamento, porém a conexão com a corretora reportou falha: "
                            f"{sync_res.get('message', 'indisponível')}"
                        )
                        pending_notifications.append((user_id, dict(fresh_wallet), offline_msg))
                except Exception as exc:
                    logger.warning(
                        "Sincronização preventiva de caixa/custódia indisponível na carteira %d: %s",
                        wallet_id,
                        exc,
                    )
                    if snapshot.market_open and self._should_emit_proactive_alert(
                        f"bridge_offline:{wallet_id}:{today_str}",
                        cooldown_sec=1800.0,
                    ):
                        offline_msg = (
                            f"[{settings.ENVIRONMENT_LABEL}] ALERTA MT5 BRIDGE OFFLINE\n"
                            f"Carteira: {fresh_wallet.get('name')} (#{wallet_id})\n"
                            f"Pregão B3 aberto e falha de comunicação com MT5 Bridge: {str(exc)[:180]}"
                        )
                        pending_notifications.append((user_id, dict(fresh_wallet), offline_msg))

            portfolio_snap = self.portfolio_manager.get_portfolio_snapshot(
                user_id=user_id,
                wallet_id=wallet_id,
                quotes=snapshot.quotes,
            )

            daily_loss_limit_pct = -abs(
                float(getattr(settings, "MAX_DAILY_LOSS_PERCENT", 0.05)) * 100.0
            )
            cur_daily_pnl = float(portfolio_snap.get("daily_pnl_percent", 0.0) or 0.0)
            if cur_daily_pnl <= daily_loss_limit_pct and self._should_emit_proactive_alert(
                f"circuit_breaker:{wallet_id}:{today_str}",
                cooldown_sec=14400.0,
            ):
                cb_msg = (
                    f"[{settings.ENVIRONMENT_LABEL}] CIRCUIT BREAKER DIÁRIO ACIONADO\n"
                    f"Carteira: {fresh_wallet.get('name')} (#{wallet_id})\n"
                    f"Variação diária operacional: {cur_daily_pnl:.2f}% "
                    f"(limite: {daily_loss_limit_pct:.2f}%).\n"
                    "Novas compras automáticas estão bloqueadas pelo restante do pregão."
                )
                pending_notifications.append((user_id, dict(fresh_wallet), cb_msg))

            if (
                connector is not None
                and gate.can_execute_orders
                and snapshot.market_open
                and not (cancel_event is not None and cancel_event.is_set())
            ):
                self.capital_service.check_and_trigger_profit_goal(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    current_equity=float(portfolio_snap["operational_equity"]),
                    connector=connector,
                )

            if self._should_record_equity_snapshot(
                user_id=user_id,
                wallet_id=wallet_id,
                today_str=today_str,
                total_equity=float(portfolio_snap["total_equity"]),
                market_open=bool(snapshot.market_open),
            ):
                self.trading_repo.record_equity_snapshot(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    total_equity=float(portfolio_snap["total_equity"]),
                    operational_equity=float(portfolio_snap["operational_equity"]),
                    free_cash=float(portfolio_snap["free_cash"]),
                    allocated_capital=float(portfolio_snap["allocated_capital"]),
                    vault_reserve_cash=float(portfolio_snap["vault_reserve_cash"]),
                    pnl_percent=float(portfolio_snap["pnl_percent"]),
                    daily_pnl_percent=float(portfolio_snap["daily_pnl_percent"]),
                )

            positions = self.trading_repo.list_positions(user_id, wallet_id)
            split_holds = self._run_corporate_action_guard(
                user_id=user_id,
                wallet_id=wallet_id,
                wallet_row=fresh_wallet,
                positions=positions,
                snapshot=snapshot,
                connector=connector,
            )
            if positions:
                positions = self.trading_repo.list_positions(user_id, wallet_id)

            month_sells = self.trading_repo.get_month_sell_trades(user_id, wallet_id)
            cpf_exempt_sales, cpf_exempt_profit = (
                self.trading_repo.get_user_month_exempt_stock_totals(
                    user_id,
                    real_wallets_only=not is_sim_wallet,
                )
            )
            month_summary = self.tax_guard.summarize_month(
                month_sells,
                cpf_total_exempt_sales=cpf_exempt_sales,
            )
            running_month_eligible_sales = month_summary.cpf_consolidated_exempt_sales
            running_month_exempt_profit = cpf_exempt_profit

            protect_20k = bool(
                fresh_wallet.get("protect_20k_exemption", settings.PROTECT_B3_20K_EXEMPTION)
            )
            exemption_limit_val = float(settings.B3_SWING_EXEMPTION_LIMIT)
            if (
                exemption_limit_val > 0.0
                and running_month_eligible_sales >= (0.80 * exemption_limit_val)
                and self._should_emit_proactive_alert(
                    f"tax20k_80pct:{user_id}:{today_str[:7]}",
                    cooldown_sec=86400.0 * 7,
                )
            ):
                used_pct = (running_month_eligible_sales / exemption_limit_val) * 100.0
                tax_msg = (
                    f"[{settings.ENVIRONMENT_LABEL}] ALERTA FISCAL B3 — COTA R$ 20 MIL ({used_pct:.1f}%)\n"
                    f"Vendas mensais elegíveis acumuladas no CPF: {format_brl(running_month_eligible_sales)} "
                    f"de {format_brl(exemption_limit_val)}.\n"
                    "O Guardião Fiscal está ativo para preservar a isenção mensal de Swing Trade PF."
                )
                pending_notifications.append((user_id, dict(fresh_wallet), tax_msg))

            avoid_day_trade = bool(
                fresh_wallet.get("avoid_day_trade_tax", settings.AVOID_DAY_TRADE_TAX)
            )
            wallet_sl_pct = float(
                fresh_wallet.get("stop_loss_pct") or settings.STOP_LOSS_PERCENT
            )
            if wallet_sl_pct <= 0.0 or wallet_sl_pct >= 0.90:
                wallet_sl_pct = float(settings.STOP_LOSS_PERCENT)

            global_mode_up = str(global_state.get("global_mode") or "ACTIVE").strip().upper()

            for pos in list(positions):
                if cancel_event is not None and cancel_event.is_set():
                    break
                norm_pos_tk = normalize_b3_ticker(pos.ticker)
                if norm_pos_tk in split_holds:
                    continue

                quote_obj = snapshot.quotes.get(pos.ticker) or snapshot.quotes.get(norm_pos_tk)
                curr_px = (
                    float(quote_obj.price)
                    if (quote_obj is not None and quote_obj.price > 0.0)
                    else float(pos.current_price)
                )
                if curr_px <= 0.0:
                    continue

                bought_same_day = (
                    pos.opened_at[:10] == today_str
                ) or self.trading_repo.has_same_day_action(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    ticker=pos.ticker,
                    action="BUY",
                    day_iso_prefix=today_str,
                )

                pos_atr = _extract_ticker_atr(snapshot, pos.ticker)
                prev_stop = float(pos.stop_loss)
                (
                    exit_action,
                    sell_qty,
                    new_stop,
                    next_partial_tp_taken,
                    exit_reason,
                ) = self._call_evaluate_open_position_exit(
                    pos=pos,
                    current_price=curr_px,
                    wallet_row=fresh_wallet,
                    bought_same_day=bought_same_day,
                    atr=pos_atr,
                )

                if new_stop > (prev_stop + 1e-6) and exit_action is None:
                    self.trading_repo.update_position_stop(
                        user_id=user_id,
                        wallet_id=wallet_id,
                        ticker=pos.ticker,
                        new_stop_loss=new_stop,
                        highest_price=max(pos.highest_price, curr_px),
                        current_price=curr_px,
                    )
                    pos.stop_loss = new_stop
                    if connector is not None and gate.can_execute_orders:
                        try:
                            connector.update_position_stop_loss(pos.ticker, pos.ticket, new_stop)
                        except Exception as exc:
                            logger.warning(
                                "Falha ao atualizar stop nativo de %s na carteira %d: %s",
                                pos.ticker,
                                wallet_id,
                                exc,
                            )

                wallet_mode_up = str(fresh_wallet.get("operational_mode") or "ACTIVE").strip().upper()
                can_defensive_software_sl = (
                    snapshot.market_open
                    and connector is not None
                    and bool(fresh_wallet.get("automation_enabled", 0))
                    and global_mode_up not in ("MAINTENANCE", "PANIC")
                    and wallet_mode_up == WalletOperationalMode.OBSERVE_ONLY.value
                    and (is_sim_wallet or int(pos.ticket) <= 0)
                )

                if not (gate.can_execute_orders and snapshot.market_open and connector is not None):
                    if (
                        exit_action == "STOP_LOSS"
                        and sell_qty > 0
                        and not pos.do_not_touch
                        and can_defensive_software_sl
                    ):
                        ok_def_sl, gross_def_sl, pnl_def_sl = self._execute_sell_order(
                            user_id=user_id,
                            wallet_id=wallet_id,
                            wallet_row=fresh_wallet,
                            connector=connector,
                            cycle_id=f"{snapshot.cycle_id}_dsl",
                            ticker=pos.ticker,
                            quantity=sell_qty,
                            ref_price=curr_px,
                            reasoning=f"[STOP DEFENSIVO SOFTWARE] {exit_reason}",
                            bought_same_day=bought_same_day,
                            is_emergency=True,
                            cancel_event=cancel_event,
                            pending_notifications=pending_notifications,
                        )
                        if ok_def_sl:
                            sells_executed += 1
                            if not bought_same_day and is_b3_pf_20k_exempt_eligible_stock(pos.ticker):
                                running_month_eligible_sales += gross_def_sl
                                running_month_exempt_profit += pnl_def_sl
                        continue
                    if exit_action == "PARTIAL_TP" and new_stop > (prev_stop + 1e-6):
                        self.trading_repo.update_position_stop(
                            user_id=user_id,
                            wallet_id=wallet_id,
                            ticker=pos.ticker,
                            new_stop_loss=new_stop,
                            highest_price=max(pos.highest_price, curr_px),
                            current_price=curr_px,
                        )
                    continue

                latest_w = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
                if latest_w is not None:
                    gate = OperationalGuard.evaluate_wallet(global_state, latest_w)
                    if not gate.can_execute_orders:
                        break

                if exit_action == "STOP_LOSS" and sell_qty > 0 and not pos.do_not_touch:
                    ok_sl, gross_sl, pnl_sl = self._execute_sell_order(
                        user_id=user_id,
                        wallet_id=wallet_id,
                        wallet_row=fresh_wallet,
                        connector=connector,
                        cycle_id=f"{snapshot.cycle_id}_sl",
                        ticker=pos.ticker,
                        quantity=sell_qty,
                        ref_price=curr_px,
                        reasoning=exit_reason,
                        bought_same_day=bought_same_day,
                        is_emergency=True,
                        cancel_event=cancel_event,
                        pending_notifications=pending_notifications,
                    )
                    if ok_sl:
                        sells_executed += 1
                        if not bought_same_day and is_b3_pf_20k_exempt_eligible_stock(pos.ticker):
                            running_month_eligible_sales += gross_sl
                            running_month_exempt_profit += pnl_sl

                elif exit_action == "PARTIAL_TP" and sell_qty > 0 and not pos.do_not_touch:
                    projected_gross = round(sell_qty * curr_px, 2)
                    est_fee = round(projected_gross * settings.B3_FEE_RATE, 4)
                    fiscal_basis = (
                        pos.fiscal_avg_price if pos.fiscal_avg_price > 0.0 else pos.entry_price
                    )
                    est_pnl = round((curr_px - fiscal_basis) * sell_qty - est_fee, 2)
                    proj_exempt_profit = running_month_exempt_profit + (
                        est_pnl
                        if (not bought_same_day and is_b3_pf_20k_exempt_eligible_stock(pos.ticker))
                        else 0.0
                    )
                    defer, defer_reason = self.tax_guard.should_defer_discretionary_profit_sell(
                        ticker=pos.ticker,
                        projected_sale_gross=projected_gross,
                        current_month_eligible_sales=running_month_eligible_sales,
                        protect_enabled=protect_20k,
                        is_stop_loss_or_emergency=False,
                        projected_month_exempt_profit=proj_exempt_profit,
                    )
                    if defer:
                        if new_stop > (prev_stop + 1e-6):
                            self.trading_repo.update_position_stop(
                                user_id=user_id,
                                wallet_id=wallet_id,
                                ticker=pos.ticker,
                                new_stop_loss=new_stop,
                                highest_price=max(pos.highest_price, curr_px),
                                current_price=curr_px,
                            )
                            pos.stop_loss = new_stop
                            try:
                                connector.update_position_stop_loss(
                                    pos.ticker, pos.ticket, new_stop
                                )
                            except Exception as exc:
                                logger.warning(
                                    "Falha ao atualizar stop nativo de %s na carteira %d: %s",
                                    pos.ticker,
                                    wallet_id,
                                    exc,
                                )
                        self.trading_repo.record_decision(
                            user_id=user_id,
                            wallet_id=wallet_id,
                            ticker=pos.ticker,
                            action="HOLD",
                            confidence=0.80,
                            trend_signal="NEUTRAL",
                            sentiment_score=0.0,
                            reasoning=defer_reason,
                        )
                        decisions_logged += 1
                    else:
                        ok_tp, gross_tp, pnl_tp = self._execute_sell_order(
                            user_id=user_id,
                            wallet_id=wallet_id,
                            wallet_row=fresh_wallet,
                            connector=connector,
                            cycle_id=f"{snapshot.cycle_id}_ptp",
                            ticker=pos.ticker,
                            quantity=sell_qty,
                            ref_price=curr_px,
                            reasoning=exit_reason,
                            bought_same_day=bought_same_day,
                            is_emergency=False,
                            cancel_event=cancel_event,
                            pending_notifications=pending_notifications,
                        )
                        if ok_tp:
                            sells_executed += 1
                            if not bought_same_day and is_b3_pf_20k_exempt_eligible_stock(
                                pos.ticker
                            ):
                                running_month_eligible_sales += gross_tp
                                running_month_exempt_profit += pnl_tp
                            rem_pos = self.trading_repo.get_position(user_id, wallet_id, pos.ticker)
                            if rem_pos is not None:
                                rem_pos.partial_tp_taken = bool(next_partial_tp_taken or True)
                                rem_pos.stop_loss = max(rem_pos.stop_loss, new_stop)
                                self.trading_repo.upsert_position(user_id, wallet_id, rem_pos)
                                try:
                                    connector.update_position_stop_loss(
                                        rem_pos.ticker,
                                        rem_pos.ticket,
                                        rem_pos.stop_loss,
                                    )
                                except Exception:
                                    pass

            positions = self.trading_repo.list_positions(user_id, wallet_id)
            owned_map = {p.ticker: p for p in positions}
            candidates = self.decision_engine.evaluate_universe(
                snapshot=snapshot,
                owned_tickers=set(owned_map.keys()),
                stop_loss_pct=wallet_sl_pct,
            )

            if gate.can_observe_signals:
                actionable = [c for c in candidates if c.action in ("BUY", "SELL")]
                to_log = actionable[:6] if actionable else candidates[:2]
                mode_tag = ""
                if not gate.can_execute_orders:
                    mode_tag = (
                        "[MANUTENÇÃO] "
                        if gate.effective_mode == GlobalOperationalMode.MAINTENANCE.value
                        else "[MODO OBSERVAÇÃO] "
                    )
                for cand in to_log:
                    self.trading_repo.record_decision(
                        user_id=user_id,
                        wallet_id=wallet_id,
                        ticker=cand.ticker,
                        action=cand.action,
                        confidence=cand.confidence,
                        trend_signal=cand.trend_signal,
                        sentiment_score=cand.sentiment_score,
                        reasoning=f"{mode_tag}{cand.reasoning}",
                    )
                    decisions_logged += 1

            if (
                gate.can_execute_orders
                and snapshot.market_open
                and connector is not None
                and not (cancel_event is not None and cancel_event.is_set())
            ):
                for cand in candidates:
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    if cand.action != "SELL":
                        continue
                    if normalize_b3_ticker(cand.ticker) in split_holds:
                        continue
                    held = owned_map.get(cand.ticker)
                    if held is None or held.do_not_touch or held.quantity <= 0:
                        continue

                    bought_same_day = (
                        held.opened_at[:10] == today_str
                    ) or self.trading_repo.has_same_day_action(
                        user_id=user_id,
                        wallet_id=wallet_id,
                        ticker=held.ticker,
                        action="BUY",
                        day_iso_prefix=today_str,
                    )
                    if avoid_day_trade and bought_same_day:
                        continue

                    q_sell = snapshot.quotes.get(held.ticker)
                    sell_px = (
                        float(q_sell.bid if q_sell.bid > 0.0 else q_sell.price)
                        if q_sell is not None and q_sell.price > 0.0
                        else float(cand.price)
                    )
                    if sell_px <= 0.0:
                        continue

                    proj_gross = round(held.quantity * sell_px, 2)
                    est_fee = round(proj_gross * settings.B3_FEE_RATE, 4)
                    fiscal_basis = (
                        held.fiscal_avg_price if held.fiscal_avg_price > 0.0 else held.entry_price
                    )
                    est_pnl = round((sell_px - fiscal_basis) * held.quantity - est_fee, 2)
                    proj_exempt_profit = running_month_exempt_profit + (
                        est_pnl
                        if (
                            not bought_same_day
                            and is_b3_pf_20k_exempt_eligible_stock(held.ticker)
                        )
                        else 0.0
                    )
                    defer, _ = self.tax_guard.should_defer_discretionary_profit_sell(
                        ticker=held.ticker,
                        projected_sale_gross=proj_gross,
                        current_month_eligible_sales=running_month_eligible_sales,
                        protect_enabled=protect_20k,
                        is_stop_loss_or_emergency=False,
                        projected_month_exempt_profit=proj_exempt_profit,
                    )
                    if defer:
                        continue

                    ok_sig_sell, gross_sig_sell, pnl_sig_sell = self._execute_sell_order(
                        user_id=user_id,
                        wallet_id=wallet_id,
                        wallet_row=fresh_wallet,
                        connector=connector,
                        cycle_id=snapshot.cycle_id,
                        ticker=held.ticker,
                        quantity=held.quantity,
                        ref_price=sell_px,
                        reasoning=cand.reasoning,
                        bought_same_day=bought_same_day,
                        is_emergency=False,
                        cancel_event=cancel_event,
                        pending_notifications=pending_notifications,
                    )
                    if ok_sig_sell:
                        sells_executed += 1
                        owned_map.pop(held.ticker, None)
                        if not bought_same_day and is_b3_pf_20k_exempt_eligible_stock(held.ticker):
                            running_month_eligible_sales += gross_sig_sell
                            running_month_exempt_profit += pnl_sig_sell

                fresh_wallet = self.wallets_repo.get_owned_wallet(user_id, wallet_id) or fresh_wallet
                gate = OperationalGuard.evaluate_wallet(global_state, fresh_wallet)
                portfolio_snap = self.portfolio_manager.get_portfolio_snapshot(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    quotes=snapshot.quotes,
                )
                positions = self.trading_repo.list_positions(user_id, wallet_id)

                max_new_buys = max(1, int(getattr(settings, "MAX_NEW_POSITIONS_PER_CYCLE", 2)))
                if gate.can_execute_orders and not is_b3_near_closing_auction(minutes_before=5):
                    for cand in candidates:
                        if buys_executed >= max_new_buys:
                            break
                        if cancel_event is not None and cancel_event.is_set():
                            break
                        if is_b3_near_closing_auction(minutes_before=5):
                            break
                        if cand.action != "BUY":
                            continue
                        if normalize_b3_ticker(cand.ticker) in split_holds:
                            continue
                        q_buy = snapshot.quotes.get(cand.ticker)
                        if q_buy is not None and q_buy.is_stale:
                            continue

                        if avoid_day_trade and self.trading_repo.has_same_day_action(
                            user_id=user_id,
                            wallet_id=wallet_id,
                            ticker=cand.ticker,
                            action="SELL",
                            day_iso_prefix=today_str,
                        ):
                            continue

                        buy_px = (
                            float(q_buy.ask if q_buy.ask > 0.0 else q_buy.price)
                            if q_buy is not None and q_buy.price > 0.0
                            else float(cand.price)
                        )
                        if buy_px <= 0.0:
                            continue

                        available_ai_cash = float(
                            portfolio_snap.get("available_for_ai", 0.0) or 0.0
                        )
                        operational_eq = float(
                            portfolio_snap.get("operational_equity", 0.0) or 0.0
                        )
                        daily_pnl_pct = float(
                            portfolio_snap.get("daily_pnl_percent", 0.0) or 0.0
                        )

                        max_sl_dist = buy_px * wallet_sl_pct
                        min_sl_dist = buy_px * 0.005
                        if cand.suggested_stop_loss > 0.0 and cand.suggested_stop_loss < buy_px:
                            cand_dist = buy_px - float(cand.suggested_stop_loss)
                            eff_dist = max(min_sl_dist, min(cand_dist, max_sl_dist))
                        else:
                            eff_dist = max(min_sl_dist, max_sl_dist)
                        stop_loss = max(0.01, round(buy_px - eff_dist, 2))

                        qty, _ = self.risk_manager.compute_buy_quantity(
                            ticker=cand.ticker,
                            price=buy_px,
                            stop_loss=stop_loss,
                            operational_equity=operational_eq,
                            available_ai_cash=available_ai_cash,
                            positions=positions,
                            wallet_row=fresh_wallet,
                            daily_pnl_pct=daily_pnl_pct,
                        )
                        if qty <= 0:
                            continue

                        coid = self.firewall.generate_client_order_id(
                            wallet_id=wallet_id,
                            cycle_id=snapshot.cycle_id,
                            symbol=cand.ticker,
                            side=OrderSide.BUY.value,
                            quantity=qty,
                        )
                        if (
                            self.firewall.get_cached_execution(coid) is not None
                            or self.trading_repo.find_trade_by_client_order_id(
                                user_id, wallet_id, coid
                            )
                            is not None
                        ):
                            continue

                        verdict = self.firewall.validate_order(
                            symbol=cand.ticker,
                            side=OrderSide.BUY.value,
                            quantity=qty,
                            price=buy_px,
                            wallet_id=wallet_id,
                            wallet_ceiling=available_ai_cash,
                            is_emergency_liquidation=False,
                        )
                        if not verdict.allowed:
                            self.audit_repo.record_event(
                                event_type="FIREWALL_ORDER_BLOCKED",
                                actor_user_id=user_id,
                                target_wallet_id=wallet_id,
                                ip_address="engine",
                                details={
                                    "ticker": cand.ticker,
                                    "quantity": qty,
                                    "price": buy_px,
                                    "reason": verdict.reason,
                                    "trigger_panic": verdict.trigger_panic,
                                },
                            )
                            if verdict.trigger_panic:
                                auto_panic_reason = verdict.reason
                                break
                            continue

                        latest_w = self.wallets_repo.get_owned_wallet(user_id, wallet_id)
                        if latest_w is not None:
                            gate = OperationalGuard.evaluate_wallet(global_state, latest_w)
                            if not gate.can_execute_orders:
                                break

                        if cancel_event is not None and cancel_event.is_set():
                            break

                        order = connector.place_order(
                            symbol=cand.ticker,
                            side=OrderSide.BUY,
                            quantity=qty,
                            expected_price=buy_px,
                            stop_loss=stop_loss,
                            client_order_id=coid,
                            bypass_guards=False,
                        )
                        if (
                            order.status in (OrderStatus.FILLED, OrderStatus.PARTIAL)
                            and order.quantity > 0
                        ):
                            order.client_order_id = order.client_order_id or coid
                            self.firewall.record_execution(
                                coid,
                                {
                                    "order_id": order.order_id,
                                    "status": order.status.value,
                                    "quantity": order.quantity,
                                    "price": order.price,
                                },
                            )
                            self.portfolio_manager.apply_filled_buy(
                                user_id=user_id,
                                wallet_id=wallet_id,
                                order=order,
                                stop_loss=stop_loss,
                                reasoning=cand.reasoning,
                            )
                            buys_executed += 1
                            buy_notif = (
                                f"[{settings.ENVIRONMENT_LABEL}] COMPRA EXECUTADA — {cand.ticker}\n"
                                f"Carteira: {fresh_wallet.get('name')}\n"
                                f"Qtd: {order.quantity} @ {format_brl(order.price)} (Stop: {format_brl(stop_loss)})\n"
                                f"Motivo: {cand.reasoning[:180]}"
                            )
                            pending_notifications.append(
                                (user_id, dict(fresh_wallet), buy_notif)
                            )
                            fresh_wallet = (
                                self.wallets_repo.get_owned_wallet(user_id, wallet_id)
                                or fresh_wallet
                            )
                            portfolio_snap = self.portfolio_manager.get_portfolio_snapshot(
                                user_id=user_id,
                                wallet_id=wallet_id,
                                quotes=snapshot.quotes,
                            )
                            positions = self.trading_repo.list_positions(user_id, wallet_id)
        finally:
            w_lock.release()

        for n_uid, n_wallet, n_msg in pending_notifications:
            try:
                self._notify_trade(n_uid, n_wallet, n_msg)
            except Exception as exc:
                logger.warning("Falha ao enviar notificação pós-ciclo: %s", exc)

        if auto_panic_reason:
            self.panic_service.activate_wallet_panic(
                user_id=user_id,
                wallet_id=wallet_id,
                actor_username="FinancialFirewall",
                duration_preset="1h",
                reason=auto_panic_reason,
                liquidate_positions=False,
                ip_address="firewall",
            )

        return {
            "ok": True,
            "wallet_id": wallet_id,
            "user_id": user_id,
            "username": actor_name,
            "effective_mode": "PANIC" if auto_panic_reason else gate.effective_mode,
            "buys_executed": buys_executed,
            "sells_executed": sells_executed,
            "decisions_logged": decisions_logged,
            "auto_panic_triggered": bool(auto_panic_reason),
        }

    def execute_wallet_cycle(
        self,
        wallet_row: dict[str, Any],
        snapshot: MarketCycleSnapshot,
        global_state: dict[str, Any],
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        return self.run_wallet_cycle(
            wallet_row=wallet_row,
            snapshot=snapshot,
            global_state=global_state,
            cancel_event=cancel_event,
        )

    def run_wallet_cycle(
        self,
        wallet_row: dict[str, Any],
        snapshot: MarketCycleSnapshot,
        global_state: dict[str, Any],
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        user_id = int(wallet_row["user_id"])
        wallet_id = int(wallet_row["id"])
        timeout_sec = max(2.0, float(settings.WALLET_EXECUTION_TIMEOUT_SECONDS))
        step_cancel = cancel_event if cancel_event is not None else threading.Event()

        try:
            executor = self._get_executor()
            future = executor.submit(
                self._run_wallet_step_inner,
                wallet_row,
                snapshot,
                global_state,
                step_cancel,
            )
            try:
                res = future.result(timeout=timeout_sec)
            except FuturesTimeoutError as t_err:
                step_cancel.set()
                raise TimeoutError(
                    f"Bulkhead timeout ({timeout_sec:.1f}s) excedido na carteira {wallet_id}."
                ) from t_err

            self.wallets_repo.reset_wallet_error_strikes(user_id, wallet_id)
            return res
        except Exception as exc:
            strikes = self.wallets_repo.record_wallet_error_strike(user_id, wallet_id)
            logger.error(
                "Erro isolado pelo Bulkhead na carteira %d (strike %d): %s",
                wallet_id,
                strikes,
                exc,
            )
            if strikes >= 3:
                self.audit_repo.record_event(
                    event_type="WALLET_PAUSED_BROKER_ERRORS",
                    actor_user_id=user_id,
                    target_wallet_id=wallet_id,
                    ip_address="engine",
                    details={"consecutive_errors": strikes, "last_error": str(exc)[:240]},
                )
                if self._should_emit_proactive_alert(
                    f"strikes3:{wallet_id}",
                    cooldown_sec=3600.0,
                ):
                    pause_msg = (
                        f"[{settings.ENVIRONMENT_LABEL}] CARTEIRA PAUSADA POR ERROS CONSECUTIVOS\n"
                        f"Carteira: {wallet_row.get('name')} (#{wallet_id})\n"
                        f"Modo alterado automaticamente para PAUSED_BROKER_ERROR após {strikes} falhas.\n"
                        f"Último erro: {str(exc)[:180]}"
                    )
                    try:
                        self._notify_trade(user_id, wallet_row, pause_msg)
                    except Exception:
                        pass
            return {
                "ok": False,
                "wallet_id": wallet_id,
                "user_id": user_id,
                "error": str(exc),
                "consecutive_errors": strikes,
            }
