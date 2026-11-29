# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

from datetime import timedelta
import math
import threading

from fastapi.testclient import TestClient
import pytest

from bi.metrics import compute_curve_risk_metrics, enrich_equity_series
from config.settings import settings
from domain.b3_rules import (
    clamp,
    classify_b3_tax_category,
    get_brt_now,
    is_b3_pf_20k_exempt_eligible_stock,
    split_b3_order_legs,
)
from domain.b3_tax_guard import B3TaxGuard
from domain.models import Order, OrderSide, OrderStatus
from engine.panic_service import PanicService
from quant.sentiment import SentimentAnalyzer
from security.rate_limit import login_ip_limiter, mutation_api_limiter, step_up_limiter
from storage.connection import DatabaseConnection
from storage.trading_repo import TradingRepository
from storage.users_repo import UsersRepository
from storage.wallets_repo import WalletsRepository
from wallets.portfolio_manager import WalletPortfolioManager
from wallets.runtime_registry import get_wallet_lock
from web.server import create_web_app


def _login_luke(app) -> tuple[TestClient, str, str]:
    login_ip_limiter.reset("testclient")
    step_up_limiter.reset("1:testclient")
    mutation_api_limiter.reset("mut:1:testclient")
    mutation_api_limiter.reset("1")

    client = TestClient(app, headers={"User-Agent": "CortexV022AuditSuite/1.0"})
    r_login = client.post("/api/auth/login", json={"username": "Luke", "password": "Luke"})
    assert r_login.status_code == 200
    csrf = r_login.json()["csrf_token"]

    r_fl = client.post(
        "/api/auth/first-login",
        json={"new_password": "Luke#Audit2026!"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_fl.status_code == 200
    csrf = r_fl.json().get("csrf_token", csrf)

    r_su = client.post(
        "/api/security/step-up",
        json={"password": "Luke#Audit2026!"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_su.status_code == 200
    return client, csrf, r_su.json()["step_up_token"]


def test_units_tax_buckets_cpf_consolidation_and_loss_guard():
    assert clamp(float("nan"), 0.0, 1.0) == 0.0
    assert math.isfinite(clamp(float("inf"), 0.0, 10.0))

    assert split_b3_order_legs("TAEE11", 125) == [("TAEE11", 100), ("TAEE11F", 25)]
    assert is_b3_pf_20k_exempt_eligible_stock("TAEE11") is False
    assert is_b3_pf_20k_exempt_eligible_stock("SANB11") is False
    assert classify_b3_tax_category("TAEE11") == "EQUITY_UNIT"
    assert classify_b3_tax_category("PETR4") == "STOCK_EXEMPT_ELIGIBLE"

    guard = B3TaxGuard(exemption_limit=20000.0, guard_buffer=19500.0)
    sells = [
        {"ticker": "PETR4", "total_value": 15000.0, "realized_pnl": 1000.0, "is_day_trade": 0},
        {"ticker": "TAEE11", "total_value": 4000.0, "realized_pnl": 500.0, "is_day_trade": 0},
        {"ticker": "VALE3", "total_value": 3000.0, "realized_pnl": -2000.0, "is_day_trade": 1},
    ]
    summary_under_20k = guard.summarize_month(sells, year_month="2026-11")
    assert summary_under_20k.exemption_exceeded is False
    assert summary_under_20k.swing_taxable_15_profit == 500.0
    assert summary_under_20k.day_trade_20_profit == -2000.0
    assert summary_under_20k.estimated_darf_brl == pytest.approx(75.0, abs=0.01)

    summary_cpf_over_20k = guard.summarize_month(
        sells,
        year_month="2026-11",
        cpf_total_exempt_sales=25000.0,
    )
    assert summary_cpf_over_20k.exemption_exceeded is True
    assert summary_cpf_over_20k.estimated_darf_brl == pytest.approx(225.0, abs=0.01)

    defer_loss, _ = guard.should_defer_discretionary_profit_sell(
        ticker="PETR4",
        projected_sale_gross=3000.0,
        current_month_eligible_sales=18500.0,
        protect_enabled=True,
        is_stop_loss_or_emergency=False,
        projected_month_exempt_profit=-150.0,
    )
    assert defer_loss is False


def test_vault_transfer_does_not_trigger_daily_loss_and_fill_idempotency(tmp_path):
    db = DatabaseConnection(tmp_path / "vault_idem.db")
    uid = 1
    wallets_repo = WalletsRepository(db)
    trading_repo = TradingRepository(db)
    ctype = "paper_b3" if settings.IS_SIMULATION else "clear_mt5"
    w = wallets_repo.create_wallet(
        user_id=uid,
        name="Carteira Isolamento Cofre",
        connector_type=ctype,
        initial_capital=10000.0,
        is_ready_connector=True,
        make_default=True,
    )
    wid = int(w["id"])
    wallets_repo.update_wallet_balances(
        user_id=uid,
        wallet_id=wid,
        free_cash=10000.0,
        ai_allocated_capital=10000.0,
        vault_reserve_cash=0.0,
        initial_capital=10000.0,
    )

    pm = WalletPortfolioManager(db)
    trading_repo.record_equity_snapshot(
        user_id=uid,
        wallet_id=wid,
        total_equity=10000.0,
        operational_equity=10000.0,
        free_cash=10000.0,
        allocated_capital=0.0,
        vault_reserve_cash=0.0,
        pnl_percent=0.0,
        daily_pnl_percent=0.0,
    )

    wallets_repo.update_wallet_balances(
        user_id=uid,
        wallet_id=wid,
        free_cash=4000.0,
        ai_allocated_capital=4000.0,
        vault_reserve_cash=6000.0,
        initial_capital=10000.0,
    )
    snap_after_vault = pm.get_portfolio_snapshot(uid, wid)
    assert snap_after_vault["total_equity"] == 10000.0
    assert snap_after_vault["daily_pnl_percent"] == 0.0

    buy_order = Order(
        ticker="PETR4",
        side=OrderSide.BUY,
        quantity=10,
        price=35.0,
        status=OrderStatus.FILLED,
        fee=0.11,
        order_id="ORD-IDEM-1",
        client_order_id="CID-IDEM-BUY-1",
    )
    pm.apply_filled_buy(uid, wid, buy_order, stop_loss=31.5, reasoning="Compra inicial")
    cash_after_first_buy = float(wallets_repo.get_owned_wallet(uid, wid)["free_cash"])

    sell_order = Order(
        ticker="PETR4",
        side=OrderSide.SELL,
        quantity=10,
        price=36.0,
        status=OrderStatus.FILLED,
        fee=0.11,
        order_id="ORD-IDEM-2",
        client_order_id="CID-IDEM-SELL-1",
    )
    pm.apply_filled_sell(uid, wid, sell_order, reasoning="Venda total")
    assert trading_repo.list_positions(uid, wid) == []
    cash_after_sell = float(wallets_repo.get_owned_wallet(uid, wid)["free_cash"])
    assert cash_after_sell > cash_after_first_buy

    pm.apply_filled_buy(uid, wid, buy_order, stop_loss=31.5, reasoning="Replay duplicado")
    cash_after_replay = float(wallets_repo.get_owned_wallet(uid, wid)["free_cash"])
    assert cash_after_replay == cash_after_sell
    assert trading_repo.list_positions(uid, wid) == []

    re_buy_same_day = Order(
        ticker="PETR4",
        side=OrderSide.BUY,
        quantity=10,
        price=35.5,
        status=OrderStatus.FILLED,
        fee=0.11,
        order_id="ORD-REBUY-3",
        client_order_id="CID-REBUY-SAME-DAY",
    )
    pm.apply_filled_buy(uid, wid, re_buy_same_day, stop_loss=32.0, reasoning="Recompra intradia")
    recent_trades = trading_repo.list_trades(uid, wid, limit=10)
    sells_today = [t for t in recent_trades if t["action"] == "SELL" and t["ticker"] == "PETR4"]
    assert sells_today
    assert int(sells_today[0]["is_day_trade"]) == 1


def test_panic_restores_pre_panic_mode_and_respects_busy_lock(tmp_path):
    db = DatabaseConnection(tmp_path / "panic_lock.db")
    wallets_repo = WalletsRepository(db)
    trading_repo = TradingRepository(db)
    panic_svc = PanicService(db=db)

    wallets_repo.set_wallet_mode(1, 1, "OBSERVE_ONLY")
    panic_svc.activate_wallet_panic(
        user_id=1,
        wallet_id=1,
        actor_username="Luke",
        duration_preset="15m",
        reason="Teste restauracao modo anterior",
        liquidate_positions=False,
    )
    past_iso = (get_brt_now() - timedelta(minutes=2)).isoformat()
    with db.transaction() as conn:
        conn.execute("UPDATE user_wallets SET panic_until = ? WHERE id = 1", (past_iso,))

    panic_svc.check_and_clear_expired_panics()
    restored = wallets_repo.get_owned_wallet(1, 1)
    assert restored["operational_mode"] == "OBSERVE_ONLY"

    pm = WalletPortfolioManager(db)
    wallets_repo.update_wallet_balances(1, 1, free_cash=5000.0, ai_allocated_capital=5000.0, vault_reserve_cash=0.0, initial_capital=5000.0)
    pm.apply_filled_buy(
        1,
        1,
        Order(
            ticker="WEGE3",
            side=OrderSide.BUY,
            quantity=10,
            price=40.0,
            status=OrderStatus.FILLED,
            fee=0.12,
            order_id="ORD-PANIC-LOCK",
            client_order_id="CID-PANIC-LOCK",
        ),
        stop_loss=36.0,
        reasoning="Compra teste lock ocupado",
    )

    w_lock = get_wallet_lock(1)
    held_ready = threading.Event()
    release_holder = threading.Event()

    def _hold_lock():
        with w_lock:
            held_ready.set()
            release_holder.wait(timeout=5.0)

    holder_thread = threading.Thread(target=_hold_lock, daemon=True)
    holder_thread.start()
    assert held_ready.wait(timeout=2.0)
    try:
        orig_get_lock = panic_svc
        _ = orig_get_lock

        class _ZeroTimeoutLockProxy:
            def acquire(self, blocking=True, timeout=-1):
                return w_lock.acquire(blocking=blocking, timeout=0.05)

            def release(self):
                return w_lock.release()

        import engine.panic_service as ps_mod

        orig_fn = ps_mod.get_wallet_lock
        ps_mod.get_wallet_lock = lambda _wid: _ZeroTimeoutLockProxy()
        try:
            busy_res = panic_svc.activate_wallet_panic(
                user_id=1,
                wallet_id=1,
                actor_username="Luke",
                duration_preset="indefinite",
                reason="Teste lock ocupado",
                liquidate_positions=True,
            )
        finally:
            ps_mod.get_wallet_lock = orig_fn
    finally:
        release_holder.set()
        holder_thread.join(timeout=2.0)

    assert wallets_repo.get_owned_wallet(1, 1)["operational_mode"] == "PANIC"
    assert len(busy_res.get("liquidation_failures", [])) >= 1
    assert len(trading_repo.list_positions(1, 1)) == 1


def test_security_totp_post_lockout_reset_and_web_routes(tmp_path):
    db = DatabaseConnection(tmp_path / "web_v022.db")
    users_repo = UsersRepository(db)

    for _ in range(5):
        users_repo.record_login_failure(1)
    u_locked = users_repo.get_by_id(1)
    assert u_locked["locked_until"] is not None

    expired_iso = (get_brt_now() - timedelta(minutes=20)).isoformat()
    with db.transaction() as conn:
        conn.execute("UPDATE users SET locked_until = ? WHERE id = 1", (expired_iso,))
    users_repo.record_login_failure(1)
    u_after_expiry = users_repo.get_by_id(1)
    assert int(u_after_expiry["failed_login_attempts"]) == 1
    assert not u_after_expiry["locked_until"]
    users_repo.record_login_success(1)

    app = create_web_app(orchestrator=None, db=db)
    client, csrf, step_up = _login_luke(app)

    assert client.get("/api/security/totp/setup").status_code == 405
    assert client.post("/api/security/totp/setup", json={}).status_code == 403
    totp_setup = client.post(
        "/api/security/totp/setup",
        json={},
        headers={"X-CSRF-Token": csrf},
    )
    assert totp_setup.status_code == 200
    assert "<svg" in totp_setup.json()["qr_svg"]

    bad_risk = client.post(
        "/api/risk/settings",
        json={
            "stop_loss_pct": 0.10,
            "trailing_trigger_pct": 0.02,
            "trailing_distance_pct": 0.025,
            "protect_20k_exemption": True,
            "avoid_day_trade_tax": True,
        },
        headers={"X-CSRF-Token": csrf, "X-Step-Up-Token": step_up},
    )
    assert bad_risk.status_code == 422

    injected_pbids = client.get(
        "/api/bi/download/pbids",
        headers={"Host": "evil.example/../../inject"},
    )
    assert injected_pbids.status_code == 200
    pbids_url = injected_pbids.json()["connections"][0]["details"]["address"]["url"]
    assert "evil.example" not in pbids_url

    sync_resp = client.post(
        "/api/capital/sync-broker",
        json={},
        headers={"X-CSRF-Token": csrf},
    )
    assert sync_resp.status_code == 200
    assert sync_resp.json()["success"] is True

    ctype = "paper_b3" if settings.IS_SIMULATION else "clear_mt5"
    w_extra = WalletsRepository(db).create_wallet(
        user_id=1,
        name="TempDeleteRouteTest",
        connector_type=ctype,
        initial_capital=500.0,
        is_ready_connector=True,
        make_default=False,
    )
    del_resp = client.delete(
        f"/api/wallets/{w_extra['id']}",
        headers={"X-CSRF-Token": csrf, "X-Step-Up-Token": step_up},
    )
    if settings.IS_SIMULATION:
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted_wallet_id"] == int(w_extra["id"])
    else:
        assert del_resp.status_code == 403


def test_sentiment_idioms_and_day1_metrics():
    analyzer = SentimentAnalyzer()
    vec = analyzer.analyze_headlines(
        "PETR4",
        [{"title": "Companhia reverte prejuízo e reduz dívida líquida no trimestre"}],
    )
    assert vec.score > 0.0

    day1_curve = [
        {
            "id": 1,
            "snapshot_date": "2026-11-13",
            "timestamp": "2026-11-13T10:15:00-03:00",
            "initial_capital": 100000.0,
            "total_equity": 98000.0,
            "operational_equity": 98000.0,
            "free_cash": 98000.0,
            "allocated_capital": 0.0,
            "vault_reserve_cash": 0.0,
            "pnl_percent": -2.0,
            "daily_pnl_percent": -2.0,
        },
        {
            "id": 2,
            "snapshot_date": "2026-11-13",
            "timestamp": "2026-11-13T10:16:00-03:00",
            "initial_capital": 100000.0,
            "total_equity": 98500.0,
            "operational_equity": 98500.0,
            "free_cash": 98500.0,
            "allocated_capital": 0.0,
            "vault_reserve_cash": 0.0,
            "pnl_percent": -1.5,
            "daily_pnl_percent": -1.5,
        },
    ]
    enriched = enrich_equity_series(day1_curve, trade_rows=[], initial_capital=100000.0)
    assert enriched[0]["high_water_mark"] == 100000.0
    assert enriched[0]["drawdown_pct"] == -2.0
    risk = compute_curve_risk_metrics(enriched, initial_capital=100000.0)
    assert risk["max_drawdown_pct"] == -2.0
    assert risk["sharpe_annualized"] == 0.0


def test_v023_card_layout_and_nonblocking_mt5_health(tmp_path, monkeypatch):
    from pathlib import Path
    import time

    assert settings.VERSION == "0.3.0"
    root = Path(__file__).resolve().parent.parent
    css_txt = (root / "web" / "static" / "css" / "cockpit.css").read_text(encoding="utf-8")
    wallets_js = (root / "web" / "static" / "js" / "wallets_ui.js").read_text(encoding="utf-8")
    assert ".connector-card-header" in css_txt
    assert ".connector-card-title" in css_txt
    assert ".wallet-broker-banner" in css_txt
    assert "connector-card-header" in wallets_js
    assert "zero_balance_hint" in wallets_js

    if settings.IS_PRODUCTION:
        import infra.mt5_bridge.app as bridge_app
        from infra.mt5_bridge.mql5_rpc import MQL5FileRPCBackend

        rpc_dir = tmp_path / "empty_rpc"
        logs_dir = tmp_path / "mt5_logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / "20261114.log").write_text(
            "0\t12:00:00.100\tNetwork\t'1019756554': authorization on ClearInvestimentos-CLEAR failed (Invalid account)\n",
            encoding="utf-8",
        )
        test_key = "k" * 40
        monkeypatch.setenv("BRIDGE_API_KEY", test_key)
        monkeypatch.setenv("CORTEX_MT5_LOGS_DIR", str(logs_dir))
        monkeypatch.setattr(bridge_app, "rpc_backend", MQL5FileRPCBackend(rpc_dir=rpc_dir))

        b_client = TestClient(bridge_app.app)
        t0 = time.perf_counter()
        r_health = b_client.get("/health", headers={"X-Bridge-Key": test_key})
        elapsed = time.perf_counter() - t0
        assert r_health.status_code == 200
        assert elapsed < 0.25
        body = r_health.json()
        assert body["bridge_online"] is True
        assert body["broker_connected"] is False
        assert "Invalid account" in body["message"]
        assert "conta corrente Clear" in body["message"]

        t1 = time.perf_counter()
        r_acc = b_client.get("/account", headers={"X-Bridge-Key": test_key})
        acc_elapsed = time.perf_counter() - t1
        assert r_acc.status_code == 200
        assert acc_elapsed < 0.80
        assert r_acc.json()["connected"] is False
        assert "Invalid account" in r_acc.json()["message"]

