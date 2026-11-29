# free signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import re

import pytest

from config.settings import settings
from domain.b3_rules import (
    BRT,
    add_b3_business_days,
    is_b3_pf_20k_exempt_eligible_stock,
    is_b3_unit_lot_asset,
    split_b3_order_legs,
)
from domain.b3_tax_guard import B3TaxGuard
from domain.models import Order, OrderSide, OrderStatus, Position
from domain.operational_guard import OperationalGuard, resolve_panic_until
from quant.risk_manager import WalletRiskManager
from storage.capital_repo import CapitalRepository
from storage.connection import DatabaseConnection
from storage.state_repo import StateRepository
from storage.wallets_repo import WalletsRepository
import wallets.capital_service as cap_svc_mod
from wallets.capital_service import WalletCapitalService
from wallets.portfolio_manager import WalletPortfolioManager


def test_b3_order_legs_units_etfs_and_stocks():
    assert split_b3_order_legs("PETR4", 237) == [("PETR4", 200), ("PETR4F", 37)]
    assert split_b3_order_legs("VALE3", 45) == [("VALE3F", 45)]
    assert split_b3_order_legs("TAEE11", 125) == [("TAEE11", 100), ("TAEE11F", 25)]
    assert is_b3_unit_lot_asset("BOVA11") is True
    assert split_b3_order_legs("BOVA11", 15) == [("BOVA11", 15)]
    assert is_b3_pf_20k_exempt_eligible_stock("WEGE3") is True
    assert is_b3_pf_20k_exempt_eligible_stock("TAEE11") is False
    assert is_b3_pf_20k_exempt_eligible_stock("BOVA11") is False


def test_b3_d2_settlement_and_multilateral_netting(tmp_path):
    friday = date(2026, 11, 13)
    settled_tue = add_b3_business_days(friday, 2)
    assert settled_tue == date(2026, 11, 17)

    db = DatabaseConnection(tmp_path / "d2.db")
    cap_repo = CapitalRepository(db)
    cap_repo.record_d2_net_activity(1, 1, "SELL", 15000.0, fee=4.5, trade_date_str="2026-11-13")
    cap_repo.record_d2_net_activity(1, 1, "BUY", 5000.0, fee=1.5, trade_date_str="2026-11-13")
    summary_same_day = cap_repo.get_d2_summary(1, 1, ref_date_str="2026-11-13")
    assert summary_same_day["pending_d2_receivable"] == 9994.0

    summary_after_d2 = cap_repo.get_d2_summary(1, 1, ref_date_str="2026-11-17")
    assert summary_after_d2["pending_d2_receivable"] == 0.0


def test_b3_20k_tax_guard_defers_discretionary_but_allows_stop_loss():
    guard = B3TaxGuard(exemption_limit=20000.0, guard_buffer=19500.0)
    defer, reason = guard.should_defer_discretionary_profit_sell(
        ticker="ITUB4",
        projected_sale_gross=2500.0,
        current_month_eligible_sales=18000.0,
        protect_enabled=True,
        is_stop_loss_or_emergency=False,
    )
    assert defer is True
    assert "20,000.00" in reason or "isencao" in reason.lower() or "isenção" in reason.lower()

    defer_sl, _ = guard.should_defer_discretionary_profit_sell(
        ticker="ITUB4",
        projected_sale_gross=2500.0,
        current_month_eligible_sales=18000.0,
        protect_enabled=True,
        is_stop_loss_or_emergency=True,
    )
    assert defer_sl is False


def test_boot_maintenance_and_timed_panic_guard(tmp_path):
    db = DatabaseConnection(tmp_path / "state.db")
    state_repo = StateRepository(db)
    boot_state = state_repo.boot_initialize()
    if settings.FORCE_MAINTENANCE_ON_BOOT:
        assert boot_state["global_mode"] == "MAINTENANCE"
        gate = OperationalGuard.evaluate_global(boot_state)
        assert gate.can_execute_orders is False
        assert gate.can_observe_signals is True
        unlocked = state_repo.unlock_maintenance("Luke", 1, "127.0.0.1")
        assert unlocked["global_mode"] == "ACTIVE"

    ref = datetime(2026, 11, 13, 14, 0, 0, tzinfo=BRT)
    until_iso = resolve_panic_until("30m", now=ref)
    assert until_iso is not None
    p_state = state_repo.set_global_panic(until_iso, "Teste Panico 30m", "Luke", 1)
    assert OperationalGuard.evaluate_global(p_state, now=ref).can_execute_orders is False
    after_exp = datetime(2026, 11, 13, 14, 31, 0, tzinfo=BRT)
    assert OperationalGuard.evaluate_global(p_state, now=after_exp).can_execute_orders is True


def test_do_not_touch_position_shield():
    rm = WalletRiskManager()
    protected_pos = Position(
        ticker="VALE3",
        quantity=100,
        entry_price=60.0,
        current_price=50.0,
        stop_loss=55.0,
        do_not_touch=True,
    )
    act, qty, _, _, reason = rm.evaluate_open_position_exit(
        pos=protected_pos,
        current_price=50.0,
        wallet_row={"stop_loss_pct": 0.10, "trailing_trigger_pct": 0.02, "trailing_distance_pct": 0.015},
    )
    assert act is None
    assert qty == 0
    assert "do_not_touch" in reason


def test_ai_ceiling_sizing_and_small_account_floor():
    rm = WalletRiskManager()
    qty_capped, _ = rm.compute_buy_quantity(
        ticker="PETR4",
        price=36.0,
        stop_loss=32.4,
        operational_equity=100000.0,
        available_ai_cash=200.0,
        positions=[],
        wallet_row={"ai_allocated_capital": 200.0, "stop_loss_pct": 0.10},
    )
    assert qty_capped == 1

    qty_micro_ok, _ = rm.compute_buy_quantity(
        ticker="BBDC4",
        price=15.0,
        stop_loss=13.5,
        operational_equity=20.0,
        available_ai_cash=20.0,
        positions=[],
        wallet_row={"ai_allocated_capital": 20.0, "stop_loss_pct": 0.10},
    )
    assert qty_micro_ok == 1

    qty_micro_expensive, _ = rm.compute_buy_quantity(
        ticker="PETR4",
        price=36.0,
        stop_loss=32.4,
        operational_equity=20.0,
        available_ai_cash=20.0,
        positions=[],
        wallet_row={"ai_allocated_capital": 20.0, "stop_loss_pct": 0.10},
    )
    assert qty_micro_expensive == 0


def test_ai_ceiling_rebalance_trims_excess_custody(tmp_path, monkeypatch):
    db = DatabaseConnection(tmp_path / "ceil_rebalance.db")
    state_repo = StateRepository(db)
    state_repo.boot_initialize()
    state_repo.unlock_maintenance("Luke", 1, "127.0.0.1")

    uid = 1
    wallets_repo = WalletsRepository(db)
    conn_type = "paper_b3" if settings.IS_SIMULATION else "clear_mt5"
    w = wallets_repo.create_wallet(
        user_id=uid,
        name="Carteira Teste Teto",
        connector_type=conn_type,
        initial_capital=100000.0,
        is_ready_connector=True,
        make_default=True,
    )
    wid = int(w["id"])
    wallets_repo.update_wallet_balances(
        user_id=uid,
        wallet_id=wid,
        free_cash=100000.0,
        ai_allocated_capital=100000.0,
        vault_reserve_cash=0.0,
        initial_capital=100000.0,
    )

    pm = WalletPortfolioManager(db)
    for idx, (tk, qty, px) in enumerate(
        [
            ("AAPL34", 196, 101.0),
            ("IVVB11", 41, 480.0),
            ("JPMC34", 102, 195.0),
            ("SANB11", 700, 28.0),
            ("TUPY3", 900, 21.5),
        ]
    ):
        pm.apply_filled_buy(
            user_id=uid,
            wallet_id=wid,
            order=Order(
                ticker=tk,
                side=OrderSide.BUY,
                quantity=qty,
                price=px,
                status=OrderStatus.FILLED,
                fee=round(qty * px * 0.0003, 2),
                order_id=f"ORD-B-{idx}",
                client_order_id=f"CID-B-{idx}",
            ),
            stop_loss=round(px * 0.9, 2),
            reasoning="Posição inicial antes de reduzir teto",
        )

    class _DummyExecConnector:
        def health_check(self):
            return {"connected": True, "bridge_online": True}

        def place_order(self, symbol, side, quantity, expected_price=0.0, client_order_id="", bypass_guards=False, **_kw):
            px = float(expected_price or 10.0)
            gross = round(px * int(quantity), 2)
            return Order(
                ticker=symbol,
                side=side,
                quantity=int(quantity),
                price=px,
                status=OrderStatus.FILLED,
                fee=round(gross * 0.0003, 2),
                order_id=f"SELL-{symbol}-{quantity}",
                client_order_id=client_order_id,
            )

    if hasattr(cap_svc_mod, "is_b3_market_open"):
        monkeypatch.setattr(cap_svc_mod, "is_b3_market_open", lambda *_a, **_kw: True)

    svc = WalletCapitalService(db)
    res_200 = svc.set_ai_allocation_ceiling(
        user_id=uid,
        wallet_id=wid,
        ceiling_brl=200.0,
        rebalance_excess=True,
        connector=_DummyExecConnector(),
    )
    assert res_200["ai_allocated_capital"] == 200.0
    assert res_200["rebalanced_positions"] >= 5
    assert res_200["invested_value"] <= 200.0
    assert res_200["buying_power"] == round(200.0 - res_200["invested_value"], 2)
    assert res_200["free_cash"] > 98000.0

    res_zero = svc.set_ai_allocation_ceiling(
        user_id=uid,
        wallet_id=wid,
        ceiling_brl=0.0,
        rebalance_excess=True,
        connector=_DummyExecConnector(),
    )
    assert res_zero["ai_allocated_capital"] == 0.0
    assert res_zero["invested_value"] == 0.0
    assert res_zero["available_for_ai"] == 0.0
    assert res_zero["buying_power"] == 0.0


def test_simulated_wallet_deletion_homolog_only_and_last_wallet_guard(tmp_path):
    db = DatabaseConnection(tmp_path / "del_wallet.db")
    uid = 1
    wallets_repo = WalletsRepository(db)
    conn_type = "paper_b3" if settings.IS_SIMULATION else "clear_mt5"

    existing = wallets_repo.list_for_user(uid)
    if not existing:
        w1 = wallets_repo.create_wallet(
            user_id=uid,
            name="Carteira Base",
            connector_type=conn_type,
            initial_capital=1000.0,
            is_ready_connector=True,
            make_default=True,
        )
        wid_base = int(w1["id"])
    else:
        wid_base = int(existing[0]["id"])

    w2 = wallets_repo.create_wallet(
        user_id=uid,
        name="LukeTest",
        connector_type=conn_type,
        initial_capital=200.0,
        is_ready_connector=True,
        make_default=True,
    )
    wid_test = int(w2["id"])

    if not settings.IS_SIMULATION:
        with pytest.raises(PermissionError):
            wallets_repo.delete_simulated_wallet(uid, wid_test)
        assert len(wallets_repo.list_for_user(uid)) >= 2
    else:
        del_res = wallets_repo.delete_simulated_wallet(uid, wid_test)
        assert del_res["deleted_wallet_id"] == wid_test
        assert del_res["deleted_name"] == "LukeTest"
        assert del_res["active_wallet_id"] == wid_base
        remaining = wallets_repo.list_for_user(uid)
        assert len(remaining) == 1
        assert int(remaining[0]["id"]) == wid_base
        assert int(remaining[0]["is_default"]) == 1

        with pytest.raises(ValueError):
            wallets_repo.delete_simulated_wallet(uid, wid_base)


def test_all_cockpit_card_hover_tooltips_complete_and_vault_withdrawable(tmp_path):
    root = Path(__file__).resolve().parent.parent
    html_text = (root / "web" / "static" / "index.html").read_text(encoding="utf-8")
    wallets_js = (root / "web" / "static" / "js" / "wallets_ui.js").read_text(encoding="utf-8")
    tips_js = (root / "web" / "static" / "js" / "card_tooltips_ui.js").read_text(encoding="utf-8")

    referenced_keys = set(re.findall(r'data-card-tip="([^"]+)"', html_text)) | set(
        re.findall(r'data-card-tip="([^"]+)"', wallets_js)
    )
    assert len(referenced_keys) >= 40
    assert "cap-invested" in referenced_keys
    assert "cap-ai-ceiling" in referenced_keys
    assert "card-ai-ceiling-form" in referenced_keys

    defined_keys = set(re.findall(r'"([a-z0-9\-]+)"\s*:\s*\{', tips_js))
    missing = referenced_keys - defined_keys
    assert not missing, f"Missing tooltip definitions: {sorted(missing)}"

    if settings.IS_SIMULATION:
        db = DatabaseConnection(tmp_path / "vault_d2.db")
        uid = 1
        wallets_repo = WalletsRepository(db)
        w = wallets_repo.create_wallet(
            user_id=uid,
            name="Teste Cofre PIX",
            connector_type="paper_b3",
            initial_capital=500.0,
            is_ready_connector=True,
            make_default=True,
        )
        wid = int(w["id"])
        svc = WalletCapitalService(db)
        cap_after_lock = svc.deposit_to_vault(uid, wid, 200.0)
        assert cap_after_lock["vault_reserve_cash"] == 200.0
        assert cap_after_lock["settled_withdrawable_cash"] == 500.0
        cap_after_withdraw = svc.simulate_withdraw(uid, wid, 200.0)
        assert cap_after_withdraw["vault_reserve_cash"] == 0.0
        assert cap_after_withdraw["free_cash"] == 300.0


