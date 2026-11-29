# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from domain.b3_rules import (
    classify_b3_tax_category,
    get_brt_now,
    is_b3_pf_20k_exempt_eligible_stock,
)


@dataclass(frozen=True)
class TaxMonthlySummary:
    year_month: str
    gross_exempt_eligible_sales: float
    gross_non_exempt_sales: float
    exemption_limit: float
    guard_buffer: float
    remaining_exemption_headroom: float
    utilization_pct: float
    exemption_exceeded: bool
    realized_exempt_profit: float
    estimated_darf_brl: float
    swing_exempt_stocks_profit: float = 0.0
    swing_taxable_15_profit: float = 0.0
    day_trade_20_profit: float = 0.0
    fii_20_profit: float = 0.0
    cpf_consolidated_exempt_sales: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "year_month": self.year_month,
            "gross_exempt_eligible_sales": round(self.gross_exempt_eligible_sales, 2),
            "gross_non_exempt_sales": round(self.gross_non_exempt_sales, 2),
            "exemption_limit": round(self.exemption_limit, 2),
            "guard_buffer": round(self.guard_buffer, 2),
            "remaining_exemption_headroom": round(self.remaining_exemption_headroom, 2),
            "utilization_pct": round(self.utilization_pct, 2),
            "exemption_exceeded": self.exemption_exceeded,
            "realized_exempt_profit": round(self.realized_exempt_profit, 2),
            "estimated_darf_brl": round(self.estimated_darf_brl, 2),
            "swing_exempt_stocks_profit": round(self.swing_exempt_stocks_profit, 2),
            "swing_taxable_15_profit": round(self.swing_taxable_15_profit, 2),
            "day_trade_20_profit": round(self.day_trade_20_profit, 2),
            "fii_20_profit": round(self.fii_20_profit, 2),
            "cpf_consolidated_exempt_sales": round(self.cpf_consolidated_exempt_sales, 2),
        }


class B3TaxGuard:
    def __init__(
        self,
        exemption_limit: float = 20000.0,
        guard_buffer: float = 19500.0,
        swing_tax_rate: float = 0.15,
        day_trade_tax_rate: float = 0.20,
        fii_tax_rate: float = 0.20,
    ) -> None:
        self.exemption_limit = max(1000.0, float(exemption_limit))
        self.guard_buffer = min(self.exemption_limit, max(500.0, float(guard_buffer)))
        self.swing_tax_rate = max(0.0, float(swing_tax_rate))
        self.day_trade_tax_rate = max(0.0, float(day_trade_tax_rate))
        self.fii_tax_rate = max(0.0, float(fii_tax_rate))

    @staticmethod
    def compute_fiscal_avg_price(
        prev_qty: int,
        prev_fiscal_avg: float,
        buy_qty: int,
        buy_price: float,
        b3_fee_rate: float = 0.0003,
        explicit_fee: float | None = None,
    ) -> float:
        total_qty = max(0, int(prev_qty)) + max(0, int(buy_qty))
        if total_qty <= 0:
            return 0.0
        prev_cost = max(0, int(prev_qty)) * max(0.0, float(prev_fiscal_avg))
        new_gross = max(0, int(buy_qty)) * max(0.0, float(buy_price))
        if explicit_fee is not None:
            new_cost_with_fee = new_gross + max(0.0, float(explicit_fee))
        else:
            new_cost_with_fee = new_gross * (1.0 + max(0.0, float(b3_fee_rate)))
        return round((prev_cost + new_cost_with_fee) / total_qty, 4)

    def summarize_month(
        self,
        month_sell_trades: list[dict[str, Any]],
        year_month: str | None = None,
        cpf_total_exempt_sales: float | None = None,
    ) -> TaxMonthlySummary:
        ym = year_month or get_brt_now().strftime("%Y-%m")
        eligible_sales = 0.0
        non_exempt_sales = 0.0
        swing_exempt_stocks_profit = 0.0
        swing_taxable_15_profit = 0.0
        day_trade_20_profit = 0.0
        fii_20_profit = 0.0

        for tr in month_sell_trades:
            ticker = str(tr.get("ticker", ""))
            gross = float(tr.get("total_value", 0.0) or 0.0)
            pnl = float(tr.get("realized_pnl", 0.0) or 0.0)
            is_day_trade = bool(tr.get("is_day_trade", False))
            tax_cat = classify_b3_tax_category(ticker)

            if tax_cat == "ETF_FIXED_INCOME":
                non_exempt_sales += gross
            elif tax_cat == "FII":
                non_exempt_sales += gross
                fii_20_profit += pnl
            elif is_day_trade:
                non_exempt_sales += gross
                day_trade_20_profit += pnl
            elif tax_cat == "STOCK_EXEMPT_ELIGIBLE":
                eligible_sales += gross
                if pnl < 0.0:
                    swing_taxable_15_profit += pnl
                else:
                    swing_exempt_stocks_profit += pnl
            else:
                non_exempt_sales += gross
                swing_taxable_15_profit += pnl

        effective_exempt_sales = (
            max(eligible_sales, max(0.0, float(cpf_total_exempt_sales)))
            if cpf_total_exempt_sales is not None
            else eligible_sales
        )
        exceeded = effective_exempt_sales > self.exemption_limit

        if exceeded:
            taxable_swing_15 = max(0.0, swing_exempt_stocks_profit + swing_taxable_15_profit)
        else:
            taxable_swing_15 = max(0.0, swing_taxable_15_profit)

        darf_swing_15 = taxable_swing_15 * self.swing_tax_rate
        darf_day_trade_20 = max(0.0, day_trade_20_profit) * self.day_trade_tax_rate
        darf_fii_20 = max(0.0, fii_20_profit) * self.fii_tax_rate
        darf = darf_swing_15 + darf_day_trade_20 + darf_fii_20

        headroom = max(0.0, self.exemption_limit - effective_exempt_sales)
        util_pct = (
            (effective_exempt_sales / self.exemption_limit) * 100.0
            if self.exemption_limit > 0
            else 0.0
        )

        return TaxMonthlySummary(
            year_month=ym,
            gross_exempt_eligible_sales=eligible_sales,
            gross_non_exempt_sales=non_exempt_sales,
            exemption_limit=self.exemption_limit,
            guard_buffer=self.guard_buffer,
            remaining_exemption_headroom=headroom,
            utilization_pct=util_pct,
            exemption_exceeded=exceeded,
            realized_exempt_profit=swing_exempt_stocks_profit,
            estimated_darf_brl=darf,
            swing_exempt_stocks_profit=swing_exempt_stocks_profit,
            swing_taxable_15_profit=swing_taxable_15_profit,
            day_trade_20_profit=day_trade_20_profit,
            fii_20_profit=fii_20_profit,
            cpf_consolidated_exempt_sales=effective_exempt_sales,
        )

    def should_defer_discretionary_profit_sell(
        self,
        ticker: str,
        projected_sale_gross: float,
        current_month_eligible_sales: float,
        protect_enabled: bool = True,
        is_stop_loss_or_emergency: bool = False,
        projected_month_exempt_profit: float | None = None,
        cpf_month_exempt_profit: float | None = None,
    ) -> tuple[bool, str]:
        if is_stop_loss_or_emergency or not protect_enabled:
            return False, ""
        if not is_b3_pf_20k_exempt_eligible_stock(ticker):
            return False, ""
        has_cpf_exempt_profit = (
            cpf_month_exempt_profit is not None and float(cpf_month_exempt_profit) > 0.0
        )
        if (
            not has_cpf_exempt_profit
            and projected_month_exempt_profit is not None
            and float(projected_month_exempt_profit) <= 0.0
        ):
            return False, ""
        if current_month_eligible_sales > self.exemption_limit:
            return False, ""
        projected_total = float(current_month_eligible_sales) + max(0.0, float(projected_sale_gross))
        if projected_total >= self.guard_buffer:
            return (
                True,
                f"Venda discricionária adiada pelo Guardião Tributário PF: projetaria R$ {projected_total:,.2f} em vendas no mês (preservando isenção de R$ {self.exemption_limit:,.2f}).",
            )
        return False, ""


compute_fiscal_avg_price = B3TaxGuard.compute_fiscal_avg_price
