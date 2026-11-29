# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import math
from typing import Any

from config.settings import settings
from domain.b3_rules import clamp, normalize_b3_ticker
from domain.models import Position


def _safe_float(val: object, default: float) -> float:
    try:
        num = float(val)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


class WalletRiskManager:
    def compute_buy_quantity(
        self,
        ticker: str,
        price: float,
        stop_loss: float,
        operational_equity: float,
        available_ai_cash: float,
        positions: list[Position],
        wallet_row: dict[str, Any],
        daily_pnl_pct: float = 0.0,
    ) -> tuple[int, str]:
        norm_tk = normalize_b3_ticker(ticker)
        if not norm_tk or not math.isfinite(price) or price <= 0.0:
            return (0, "Preço inválido para dimensionamento de compra.")

        if not math.isfinite(operational_equity) or operational_equity <= 0.0:
            return (0, "Patrimônio operacional insuficiente para novas alocações.")

        if not math.isfinite(available_ai_cash) or available_ai_cash <= 0.0:
            return (0, "Caixa alocado à IA esgotado.")

        circuit_limit = -(settings.MAX_DAILY_LOSS_PERCENT * 100.0)
        if _safe_float(daily_pnl_pct, 0.0) <= circuit_limit:
            return (
                0,
                f"Circuit breaker diário ativo ({daily_pnl_pct:.2f}% <= {circuit_limit:.2f}%).",
            )

        if len(positions) >= settings.MAX_OPEN_POSITIONS:
            return (
                0,
                f"Limite máximo de posições abertas ({settings.MAX_OPEN_POSITIONS}) atingido.",
            )

        existing_asset_value = 0.0
        sector = settings.SECTOR_MAP.get(norm_tk, "Outros")
        existing_sector_value = 0.0

        for pos in positions:
            pos_tk = normalize_b3_ticker(pos.ticker)
            if pos_tk == norm_tk:
                if pos.do_not_touch:
                    return (0, f"Posição em {norm_tk} está marcada como protegida (do_not_touch).")
                existing_asset_value += pos.market_value
            pos_sector = settings.SECTOR_MAP.get(pos_tk, "Outros")
            if pos_sector == sector:
                existing_sector_value += pos.market_value

        ai_cap = _safe_float(
            wallet_row.get("ai_allocated_capital") if wallet_row else None,
            0.0,
        )
        sizing_equity = min(operational_equity, ai_cap) if ai_cap > 0.0 else operational_equity

        cost_factor = 1.0 + settings.B3_FEE_RATE + settings.MAX_SLIPPAGE_PERCENT + 0.001
        usable_cash = available_ai_cash / cost_factor
        qty_by_cash = int(math.floor(usable_cash / price))

        small_alloc_single_unit = (
            sizing_equity < 1000.0
            and existing_asset_value <= 0.0
            and qty_by_cash >= 1
        )

        max_asset_value = sizing_equity * settings.MAX_CONCENTRATION
        if small_alloc_single_unit:
            max_asset_value = max(max_asset_value, price * 1.005)
        asset_headroom = max_asset_value - existing_asset_value
        if asset_headroom < price:
            return (
                0,
                f"Limite máximo de concentração por ativo ({settings.MAX_CONCENTRATION * 100:.0f}%) atingido em {norm_tk}.",
            )

        max_sector_value = sizing_equity * settings.MAX_SECTOR_EXPOSURE
        if small_alloc_single_unit and existing_sector_value <= 0.0:
            max_sector_value = max(max_sector_value, price * 1.005)
        sector_headroom = max_sector_value - existing_sector_value
        if sector_headroom < price:
            return (
                0,
                f"Limite máximo de exposição setorial ({settings.MAX_SECTOR_EXPOSURE * 100:.0f}%) atingido em {sector}.",
            )

        wallet_sl_pct = _safe_float(
            wallet_row.get("stop_loss_pct") if wallet_row else None,
            settings.STOP_LOSS_PERCENT,
        )
        if wallet_sl_pct <= 0.0 or wallet_sl_pct >= 0.90:
            wallet_sl_pct = settings.STOP_LOSS_PERCENT

        max_sl_dist = price * wallet_sl_pct
        min_sl_dist = price * 0.005
        if math.isfinite(stop_loss) and 0.0 < stop_loss < price:
            raw_dist = price - stop_loss
            eff_dist = max(min_sl_dist, min(raw_dist, max_sl_dist))
        else:
            eff_dist = max(min_sl_dist, max_sl_dist)
        eff_stop = max(0.01, round(price - eff_dist, 2))

        risk_budget = sizing_equity * settings.MAX_RISK_PER_TRADE_PERCENT
        per_unit_risk = max(0.05, price - eff_stop)
        qty_by_risk = int(math.floor(risk_budget / per_unit_risk))
        if small_alloc_single_unit and qty_by_risk < 1:
            qty_by_risk = 1

        qty_by_concentration = int(math.floor(asset_headroom / price))
        qty_by_sector = int(math.floor(sector_headroom / price))

        qty_by_notional = (
            int(math.floor(settings.MAX_SINGLE_ORDER_NOTIONAL / price))
            if settings.MAX_SINGLE_ORDER_NOTIONAL > 0.0
            else qty_by_risk
        )

        final_qty = min(
            qty_by_risk,
            qty_by_concentration,
            qty_by_sector,
            qty_by_cash,
            qty_by_notional,
        )

        if final_qty < 1:
            if qty_by_cash < 1:
                return (
                    0,
                    f"Saldo disponível da IA insuficiente para adquirir 1 unidade de {norm_tk} com margem de custos.",
                )
            return (
                0,
                f"Quantidade calculada pelo gerenciamento de risco inferior a 1 unidade para {norm_tk}.",
            )

        return (
            final_qty,
            f"Quantidade aprovada: {final_qty} un. de {norm_tk} (setor {sector}, risco máx. R$ {risk_budget:.2f}).",
        )

    def evaluate_open_position_exit(
        self,
        pos: Position,
        current_price: float,
        wallet_row: dict[str, Any],
        bought_same_day: bool = False,
        atr: float = 0.0,
    ) -> tuple[str | None, int, float, bool, str]:
        if isinstance(bought_same_day, float) and atr == 0.0:
            atr = bought_same_day
            bought_same_day = False

        if pos.do_not_touch:
            return (
                None,
                0,
                pos.stop_loss,
                pos.partial_tp_taken,
                "Posição manual protegida (do_not_touch).",
            )

        if not math.isfinite(current_price) or current_price <= 0.0:
            return (
                None,
                0,
                pos.stop_loss,
                pos.partial_tp_taken,
                "Cotação atual inválida para avaliação de saída.",
            )

        row = wallet_row or {}
        base_sl_pct = _safe_float(row.get("stop_loss_pct"), settings.STOP_LOSS_PERCENT)
        trail_trigger = _safe_float(row.get("trailing_trigger_pct"), settings.TRAILING_STOP_TRIGGER_PERCENT)
        trail_dist = _safe_float(row.get("trailing_distance_pct"), settings.TRAILING_STOP_DISTANCE_PERCENT)

        if trail_trigger <= 0.0:
            trail_trigger = settings.TRAILING_STOP_TRIGGER_PERCENT
        if trail_dist <= 0.0 or trail_dist >= trail_trigger:
            trail_dist = min(settings.TRAILING_STOP_DISTANCE_PERCENT, round(trail_trigger * 0.75, 4))

        safe_entry = _safe_float(pos.entry_price, current_price)
        fiscal_base = (
            _safe_float(pos.fiscal_avg_price, safe_entry)
            if _safe_float(pos.fiscal_avg_price, 0.0) > 0.0
            else safe_entry
        )
        eff_atr = _safe_float(atr, 0.0)
        if eff_atr <= 0.0 and safe_entry > 0.0:
            eff_atr = safe_entry * 0.022
        atr_pct = (eff_atr / safe_entry) if safe_entry > 0.0 else 0.022

        highest_px = max(
            _safe_float(pos.highest_price, 0.0),
            safe_entry,
            current_price,
        )
        gain_pct = ((current_price - safe_entry) / safe_entry) if safe_entry > 0.0 else 0.0
        highest_gain_pct = ((highest_px - safe_entry) / safe_entry) if safe_entry > 0.0 else 0.0

        new_sl = (
            max(0.01, round(pos.stop_loss, 2))
            if pos.stop_loss > 0.0
            else max(0.01, round(safe_entry * (1.0 - base_sl_pct), 2))
        )

        if safe_entry > 0.0 and gain_pct >= max(1.5 * atr_pct, 0.028):
            be_floor = max(0.01, round(fiscal_base * 1.0035, 2))
            new_sl = max(new_sl, be_floor)

        if safe_entry > 0.0 and highest_gain_pct >= max(1.8 * atr_pct, trail_trigger):
            chandelier_dist = clamp(2.2 * atr_pct, trail_dist, max(trail_dist, 0.065))
            trail_sl = max(0.01, round(highest_px * (1.0 - chandelier_dist), 2))
            new_sl = max(new_sl, pos.stop_loss, trail_sl)

        new_sl = round(new_sl, 2)

        if current_price <= new_sl and new_sl > 0.0:
            return (
                "STOP_LOSS",
                pos.quantity,
                new_sl,
                pos.partial_tp_taken,
                "Stop-Loss atingido.",
            )

        partial_tp_target = clamp(2.5 * atr_pct, 0.048, 0.085)
        if (
            safe_entry > 0.0
            and gain_pct >= partial_tp_target
            and not pos.partial_tp_taken
            and pos.quantity >= 2
        ):
            raw_avoid_dt = row.get("avoid_day_trade_tax", 1)
            avoid_dt = True if raw_avoid_dt is None else bool(raw_avoid_dt)
            be_cost_stop = max(new_sl, max(0.01, round(fiscal_base * 1.0035, 2)))
            if bought_same_day and avoid_dt:
                return (
                    None,
                    0,
                    be_cost_stop,
                    False,
                    "Realização parcial adiada para evitar alíquota de Day-Trade (20%).",
                )
            return (
                "PARTIAL_TP",
                pos.quantity // 2,
                be_cost_stop,
                True,
                f"Realização parcial de lucro (+{gain_pct * 100.0:.1f}%) com stop no breakeven + custos.",
            )

        if new_sl > pos.stop_loss:
            return (
                None,
                0,
                new_sl,
                pos.partial_tp_taken,
                f"Stop móvel elevado para R$ {new_sl:.2f}.",
            )

        return (
            None,
            0,
            new_sl,
            pos.partial_tp_taken,
            "Posição mantida sob monitoramento de risco.",
        )
