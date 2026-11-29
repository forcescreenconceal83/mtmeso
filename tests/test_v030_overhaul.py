from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

from config.b3_universe import B3_EQUITY_UNITS, SECTOR_MAP
from config.settings import settings
from domain.b3_rules import classify_b3_tax_category, get_brt_now, split_b3_order_legs
from domain.b3_tax_guard import B3TaxGuard
from domain.models import MarketQuote, Order, OrderSide, OrderStatus, Position
from market.corporate_actions import CorporateActionGuard
from observability.auto_backup import EncryptedBackupService
from quant.risk_manager import WalletRiskManager
from quant.sentiment import SentimentAnalyzer
from security.bi_tokens import is_mobile_bearer_token
from security.rate_limit import bi_api_limiter, login_ip_limiter, mutation_api_limiter, step_up_limiter
from storage.connection import DatabaseConnection
from storage.maintenance import DatabaseMaintenanceService
from storage.trading_repo import TradingRepository
from storage.wallets_repo import WalletsRepository
from wallets.capital_service import WalletCapitalService
from wallets.portfolio_manager import WalletPortfolioManager
from web.server import create_web_app


def _login_luke_v030(app, issue_mobile: bool = False) -> tuple[TestClient, str, str, str]:
    login_ip_limiter.reset("testclient")
    login_ip_limiter.reset("0.0.0.0")
    step_up_limiter.reset("1:testclient")
    step_up_limiter.reset("1:0.0.0.0")
    mutation_api_limiter.reset("mut:1:testclient")
    mutation_api_limiter.reset("mut:1:0.0.0.0")
    bi_api_limiter.reset("bi_sess:testclient")
    bi_api_limiter.reset("bi_sess:0.0.0.0")

    client = TestClient(app, headers={"User-Agent": "CortexV030Suite/1.0"})
    r_login = client.post(
        "/api/auth/login",
        json={"username": "Luke", "password": "Luke"},
    )
    assert r_login.status_code == 200
    csrf = r_login.json()["csrf_token"]

    r_fl = client.post(
        "/api/auth/first-login",
        json={"new_password": "Luke#V030Strong!"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_fl.status_code == 200
    csrf = r_fl.json().get("csrf_token", csrf)

    mob_token = ""
    if issue_mobile:
        r_mob = client.post(
            "/api/auth/login",
            json={
                "username": "Luke",
                "password": "Luke#V030Strong!",
                "issue_mobile_token": True,
                "mobile_app_name": "Pytest Mobile Suite",
            },
        )
        assert r_mob.status_code == 200
        body = r_mob.json()
        csrf = body["csrf_token"]
        mob_token = str(body.get("mobile_read_token") or "")

    r_su = client.post(
        "/api/security/step-up",
        json={"password": "Luke#V030Strong!"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_su.status_code == 200
    return client, csrf, r_su.json()["step_up_token"], mob_token


def test_v030_universe_tax_categories_and_chandelier_exit():
    assert "BRBI11" in B3_EQUITY_UNITS
    assert "MODL11" not in B3_EQUITY_UNITS
    assert "ENGI11" in SECTOR_MAP
    assert "AURE3" in SECTOR_MAP
    assert classify_b3_tax_category("BRBI11") == "EQUITY_UNIT"
    assert split_b3_order_legs("BRBI11", 120) == [("BRBI11", 100), ("BRBI11F", 20)]
    assert classify_b3_tax_category("IMAB11") == "ETF_FIXED_INCOME"

    guard = B3TaxGuard(exemption_limit=20000.0, guard_buffer=19500.0)
    sells = [
        {"ticker": "PETR4", "total_value": 10000.0, "realized_pnl": -800.0, "is_day_trade": 0},
        {"ticker": "TAEE11", "total_value": 5000.0, "realized_pnl": 1000.0, "is_day_trade": 0},
        {"ticker": "IMAB11", "total_value": 8000.0, "realized_pnl": 600.0, "is_day_trade": 0},
    ]
    summary = guard.summarize_month(sells, year_month="2026-11")
    assert summary.swing_taxable_15_profit == pytest.approx(200.0, abs=0.01)
    assert summary.estimated_darf_brl == pytest.approx(30.0, abs=0.01)

    defer_cpf, _ = guard.should_defer_discretionary_profit_sell(
        ticker="VALE3",
        projected_sale_gross=3000.0,
        current_month_eligible_sales=18500.0,
        protect_enabled=True,
        is_stop_loss_or_emergency=False,
        projected_month_exempt_profit=-40.0,
        cpf_month_exempt_profit=2500.0,
    )
    assert defer_cpf is True

    rm = WalletRiskManager()
    pos = Position(
        ticker="WEGE3",
        quantity=100,
        entry_price=40.0,
        fiscal_avg_price=40.02,
        current_price=42.6,
        highest_price=42.6,
        stop_loss=37.5,
        partial_tp_taken=False,
    )
    act, qty, new_sl, new_ptp, _ = rm.evaluate_open_position_exit(
        pos=pos,
        current_price=42.6,
        wallet_row={"stop_loss_pct": 0.08, "trailing_trigger_pct": 0.02, "trailing_distance_pct": 0.015},
        bought_same_day=False,
        atr=0.90,
    )
    assert new_sl > 40.02
    if act == "PARTIAL_TP":
        assert qty == 50
        assert new_ptp is True


def test_v030_sentiment_word_boundaries_and_gemini_interactions(monkeypatch):
    analyzer = SentimentAnalyzer()
    unrelated = [
        {"ticker": "", "title": "Indústria farmacêutica projeta horizonte positivo na Europa"},
    ]
    vec_arml = analyzer.analyze_headlines("ARML3", unrelated)
    vec_orvr = analyzer.analyze_headlines("ORVR3", unrelated)
    assert vec_arml.news_count == 0
    assert vec_orvr.news_count == 0

    vec_selic = analyzer.analyze_headlines(
        "ITUB4",
        [{"ticker": "ITUB4", "title": "ITUB4 sobe após corte na Selic e corte de custos operacionais"}],
    )
    assert vec_selic.score > 0.0

    called_interactions = {"count": 0, "model": "", "store": None}

    class _FakeInteraction:
        output_text = '{"score": 0.72, "confidence": 0.88, "label": "POSITIVO", "reasoning": "Lucro acima do esperado"}'

    class _FakeInteractionsAPI:
        def create(self, *, model, input, store=True, **_kw):
            _ = input
            called_interactions["count"] += 1
            called_interactions["model"] = model
            called_interactions["store"] = store
            return _FakeInteraction()

    class _FakeGenAIClient:
        def __init__(self, **_kw):
            self.interactions = _FakeInteractionsAPI()

    monkeypatch.setattr(settings, "SENTIMENT_MODE", "gemini")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-test-key-v030")
    monkeypatch.setattr(analyzer, "_get_gemini_client", lambda *_a, **_kw: _FakeGenAIClient())
    analyzer._gemini_breaker_until_mono = 0.0

    g_vec = analyzer.analyze_headlines(
        "PETR4",
        [{"ticker": "PETR4", "title": "PETR4 divulga resultado trimestral"}],
    )
    assert called_interactions["count"] == 1
    assert called_interactions["model"] == settings.GEMINI_MODEL
    assert called_interactions["store"] is False
    assert g_vec.score == pytest.approx(0.72, abs=0.01)


def test_v030_corporate_actions_vault_invariant_and_custody_preservation(tmp_path):
    db = DatabaseConnection(tmp_path / "corp_vault.db")
    uid = 1
    wallets_repo = WalletsRepository(db)
    trading_repo = TradingRepository(db)
    ctype = "paper_b3" if settings.IS_SIMULATION else "clear_mt5"
    w = wallets_repo.create_wallet(
        user_id=uid,
        name="Carteira Blindada v0.3.0",
        connector_type=ctype,
        initial_capital=10000.0,
        is_ready_connector=True,
        make_default=True,
    )
    wid = int(w["id"])
    wallets_repo.update_wallet_balances(
        user_id=uid,
        wallet_id=wid,
        free_cash=6000.0,
        ai_allocated_capital=6000.0,
        vault_reserve_cash=4000.0,
        initial_capital=10000.0,
    )

    pm = WalletPortfolioManager(db)
    pm.apply_filled_buy(
        uid,
        wid,
        Order(
            ticker="PETR4",
            side=OrderSide.BUY,
            quantity=100,
            price=40.0,
            status=OrderStatus.FILLED,
            fee=1.20,
            order_id="ORD-CORP-1",
            client_order_id="CID-CORP-1",
        ),
        stop_loss=39.20,
        reasoning="Entrada pré-dividendo",
    )

    positions = trading_repo.list_positions(uid, wid)
    assert len(positions) == 1
    guard = CorporateActionGuard(db=db)
    quotes = {
        "PETR4": MarketQuote(
            ticker="PETR4",
            price=38.50,
            bid=38.48,
            ask=38.52,
            spread_pct=0.001,
            volume=1000000.0,
            change_pct=0.0,
            quote_ts=get_brt_now().timestamp(),
        )
    }
    corp_res = guard.inspect_and_apply(
        user_id=uid,
        wallet_id=wid,
        positions=positions,
        quotes=quotes,
        corporate_events={"PETR4": {"dividend": 1.50}},
        is_simulation=settings.IS_SIMULATION,
    )
    assert len(corp_res["adjusted_dividends"]) == 1
    updated_pos = trading_repo.list_positions(uid, wid)[0]
    assert updated_pos.stop_loss == pytest.approx(37.70, abs=0.01)

    class _DipMarginBroker:
        def get_account_summary(self):
            return {
                "connected": True,
                "balance": 2500.0,
                "free_margin": 2500.0,
                "margin": 0.0,
                "credit": 0.0,
                "assets": 3850.0,
                "server": "TestBroker",
                "login": "12345",
            }

        def get_broker_positions(self):
            return [
                Position(
                    ticker="PETR4",
                    quantity=50,
                    entry_price=40.0,
                    current_price=38.5,
                    stop_loss=36.0,
                )
            ]

    svc = WalletCapitalService(db)
    sync_out = svc.sync_with_broker(uid, wid, _DipMarginBroker())
    assert sync_out["vault_reserve_cash"] == 4000.0
    assert sync_out["free_cash"] == 0.0
    pos_after_sync = trading_repo.list_positions(uid, wid)[0]
    assert pos_after_sync.stop_loss == pytest.approx(37.70, abs=0.01)
    assert pos_after_sync.fiscal_avg_price == pytest.approx(40.012, abs=0.002)


def test_v030_security_first_login_gate_mobile_tokens_and_tactical_routes(tmp_path):
    db = DatabaseConnection(tmp_path / "sec_mob_v030.db")
    app = create_web_app(orchestrator=None, db=db)
    client, csrf, step_up, mob_tok = _login_luke_v030(app, issue_mobile=True)

    assert is_mobile_bearer_token(mob_tok) is True

    hijack_attempt = client.post(
        "/api/auth/first-login",
        json={"new_password": "Hacked#Password2026!"},
        headers={"X-CSRF-Token": csrf},
    )
    assert hijack_attempt.status_code == 403

    mob_client = TestClient(app, headers={"Authorization": f"Bearer {mob_tok}"})
    assert mob_client.get("/api/status?passive=1").status_code == 200
    assert mob_client.get("/api/wallets?passive=1").status_code == 200
    assert mob_client.get("/api/bi/v1/mobile_bundle").status_code == 200
    assert mob_client.post("/api/system/panic/activate", json={"scope": "wallet"}).status_code == 403
    assert mob_client.post("/api/capital/vault/deposit", json={"amount": 10.0}).status_code == 403

    eq_daily = client.get("/api/equity_curve?mode=daily&days=30")
    assert eq_daily.status_code == 200
    assert "cdi_curve" in eq_daily.json()

    sim_dep = client.post(
        "/api/capital/sim/deposit",
        json={"amount": 500.0},
        headers={"X-CSRF-Token": csrf, "X-Step-Up-Token": step_up},
    )
    if settings.IS_SIMULATION:
        assert sim_dep.status_code == 200
        pm = WalletPortfolioManager(db)
        w_def = WalletsRepository(db).get_default_or_first_wallet(1)
        wid = int(w_def["id"])
        pm.apply_filled_buy(
            1,
            wid,
            Order(
                ticker="VALE3",
                side=OrderSide.BUY,
                quantity=10,
                price=60.0,
                status=OrderStatus.FILLED,
                fee=0.18,
                order_id="ORD-MAN-1",
                client_order_id="CID-MAN-1",
            ),
            stop_loss=55.0,
            reasoning="Posição para teste tático",
        )
        sl_resp = client.post(
            "/api/positions/VALE3/stop-loss",
            json={"wallet_id": wid, "stop_loss": 57.5},
            headers={"X-CSRF-Token": csrf, "X-Step-Up-Token": step_up},
        )
        assert sl_resp.status_code == 200
        close_resp = client.post(
            "/api/positions/VALE3/close",
            json={"wallet_id": wid, "quantity": 4},
            headers={"X-CSRF-Token": csrf, "X-Step-Up-Token": step_up},
        )
        assert close_resp.status_code == 200
        assert TradingRepository(db).list_positions(1, wid)[0].quantity == 6

        v_dep = client.post(
            "/api/capital/vault/deposit",
            json={"wallet_id": wid, "amount": 100.0},
            headers={"X-CSRF-Token": csrf},
        )
        assert v_dep.status_code == 200
        pre_sync_wallet = WalletsRepository(db).get_owned_wallet(1, wid)
        sync_sim_resp = client.post(
            "/api/capital/sync-broker",
            json={"wallet_id": wid},
            headers={"X-CSRF-Token": csrf},
        )
        assert sync_sim_resp.status_code == 200
        post_sync_wallet = WalletsRepository(db).get_owned_wallet(1, wid)
        assert TradingRepository(db).list_positions(1, wid)[0].quantity == 6
        assert float(post_sync_wallet["vault_reserve_cash"]) == pytest.approx(100.0, abs=0.01)
        assert float(post_sync_wallet["free_cash"]) == pytest.approx(float(pre_sync_wallet["free_cash"]), abs=0.01)

        dates = pd.date_range("2026-01-02", periods=85, freq="B")
        px = np.linspace(32.0, 39.0, len(dates))
        df_bt = pd.DataFrame(
            {"Open": px * 0.998, "High": px * 1.01, "Low": px * 0.99, "Close": px, "Volume": 1_500_000.0},
            index=dates,
        )
        from backtest.runner import BacktestRunner
        import web.routers.backtest_routes as bt_mod

        orig_init = BacktestRunner.__init__
        orig_run = BacktestRunner.run_ticker_backtest

        def _patched_run(self, ticker, df_daily=None, period="1y", days=None, ai_allocated_capital=None):
            return orig_run(
                self,
                ticker,
                df_daily=df_bt if df_daily is None else df_daily,
                period=period,
                days=days,
                ai_allocated_capital=ai_allocated_capital,
            )

        bt_mod.BacktestRunner.run_ticker_backtest = _patched_run
        try:
            bt_http = client.post(
                "/api/backtest/run",
                json={"ticker": "PETR4", "days": 180, "initial_capital": 10000.0},
                headers={"X-CSRF-Token": csrf},
            )
            assert bt_http.status_code == 200
            assert "cdi_return_pct" in bt_http.json()
            assert "equity_curve" in bt_http.json()
        finally:
            bt_mod.BacktestRunner.run_ticker_backtest = orig_run
            _ = orig_init
    else:
        assert sim_dep.status_code == 403

    logout_mob = mob_client.post("/api/auth/logout")
    assert logout_mob.status_code == 200
    assert mob_client.get("/api/status?passive=1").status_code == 401


def test_v030_maintenance_downsampling_cxbk2_cli_and_bridge_batch(tmp_path, monkeypatch):
    db = DatabaseConnection(tmp_path / "maint_v030.db")
    tr_repo = TradingRepository(db)
    old_date = (get_brt_now().date() - timedelta(days=15)).isoformat()
    with db.transaction() as conn:
        for minute in range(5):
            eq_val = 10000.0 + minute * 10.0
            conn.execute(
                """
                INSERT INTO equity_snapshots (
                    user_id, wallet_id, total_equity, operational_equity,
                    free_cash, allocated_capital, vault_reserve_cash,
                    pnl_percent, daily_pnl_percent, snapshot_date, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    1,
                    1,
                    eq_val,
                    eq_val,
                    10000.0,
                    float(minute * 10.0),
                    0.0,
                    0.1,
                    0.1,
                    old_date,
                    f"{old_date}T10:0{minute}:00-03:00",
                ),
            )

    maint = DatabaseMaintenanceService(db)
    removed = maint.downsample_old_equity_snapshots(keep_intraday_days=7)
    assert removed == 4
    daily_pts = tr_repo.list_daily_equity_curve(1, 1, days=30)
    matching_old = [p for p in daily_pts if p["snapshot_date"] == old_date]
    assert len(matching_old) == 1
    assert matching_old[0]["total_equity"] == 10040.0

    bkp_svc = EncryptedBackupService(db_path=db.db_path, backups_dir=tmp_path / "bkps")
    enc_path = bkp_svc.create_verified_encrypted_snapshot(tag="v030", keep_last=5)
    assert enc_path is not None
    cli_script = Path(__file__).resolve().parent.parent / "scripts" / "restore_backup.py"
    if cli_script.exists():
        restored_cli = tmp_path / "cli_restored.db"
        proc = subprocess.run(
            [sys.executable, str(cli_script), "--input", str(enc_path), "--output", str(restored_cli)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert proc.returncode == 0
        assert restored_cli.exists()

    if settings.IS_PRODUCTION:
        import infra.mt5_bridge.app as bridge_app

        test_key = "b" * 40
        monkeypatch.setenv("BRIDGE_API_KEY", test_key)
        rpc_dir = tmp_path / "batch_rpc"
        rpc_dir.mkdir(parents=True, exist_ok=True)
        (rpc_dir / "heartbeat.json").write_text(
            json.dumps({"ok": True, "connected": True, "trade_allowed": True, "server": "ClearInvestimentos-CLEAR", "login": 999888}),
            encoding="utf-8",
        )
        from infra.mt5_bridge.mql5_rpc import MQL5FileRPCBackend

        backend = MQL5FileRPCBackend(rpc_dir=rpc_dir)
        monkeypatch.setattr(
            backend,
            "ticks_batch",
            lambda syms, timeout=8.0: {
                s: {"bid": 35.98, "ask": 36.02, "last": 36.00, "volume_real": 1000.0, "time": 1700000000}
                for s in syms
            },
        )
        monkeypatch.setattr(bridge_app, "rpc_backend", backend)
        b_client = TestClient(bridge_app.app)
        h_resp = b_client.get("/health", headers={"X-Bridge-Key": test_key}).json()
        assert h_resp["connected"] is True
        assert h_resp["broker_connected"] is True

        batch_resp = b_client.post(
            "/ticks/batch",
            json={"symbols": ["PETR4", "VALE3"]},
            headers={"X-Bridge-Key": test_key},
        )
        assert batch_resp.status_code == 200
        assert "PETR4" in batch_resp.json()["ticks"]
        assert "VALE3" in batch_resp.json()["ticks"]
