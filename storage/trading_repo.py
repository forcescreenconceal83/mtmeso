# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

from datetime import date, timedelta
import sqlite3
from typing import Any

from domain.b3_rules import (
    get_brt_now,
    is_b3_pf_20k_exempt_eligible_stock,
    normalize_b3_ticker,
)
from domain.models import Position
from storage.connection import DatabaseConnection


def _month_iso_bounds(year_month: str) -> tuple[str, str]:
    clean = (year_month or "").strip()[:7]
    if len(clean) == 7 and clean[4] == "-" and clean[:4].isdigit() and clean[5:7].isdigit():
        yr = int(clean[:4])
        mo = int(clean[5:7])
        if 1 <= mo <= 12:
            start_iso = f"{yr:04d}-{mo:02d}-01"
            end_iso = f"{yr + 1:04d}-01-01" if mo == 12 else f"{yr:04d}-{mo + 1:02d}-01"
            return start_iso, end_iso
    now = get_brt_now()
    yr, mo = now.year, now.month
    start_iso = f"{yr:04d}-{mo:02d}-01"
    end_iso = f"{yr + 1:04d}-01-01" if mo == 12 else f"{yr:04d}-{mo + 1:02d}-01"
    return start_iso, end_iso


def _day_iso_bounds(day_prefix: str) -> tuple[str, str]:
    clean = (day_prefix or "").strip()[:10]
    try:
        d = date.fromisoformat(clean)
    except ValueError:
        d = get_brt_now().date()
    return d.isoformat(), (d + timedelta(days=1)).isoformat()


class TradingRepository:
    def __init__(self, db: DatabaseConnection | None = None) -> None:
        self.db = db or DatabaseConnection()

    @staticmethod
    def _row_to_position(row: dict[str, Any]) -> Position:
        return Position(
            ticker=str(row["ticker"]),
            quantity=int(row["quantity"]),
            entry_price=float(row["entry_price"]),
            current_price=float(row["current_price"]),
            stop_loss=float(row.get("stop_loss", 0.0) or 0.0),
            opened_at=str(row.get("opened_at") or ""),
            highest_price=float(row.get("highest_price", 0.0) or 0.0),
            partial_tp_taken=bool(row.get("partial_tp_taken", 0)),
            do_not_touch=bool(row.get("do_not_touch", 0)),
            ticket=int(row.get("ticket", 0) or 0),
            fiscal_avg_price=float(row.get("fiscal_avg_price", 0.0) or float(row["entry_price"])),
        )

    def list_positions(self, user_id: int, wallet_id: int) -> list[Position]:
        with self.db.readonly() as conn:
            rows = conn.execute(
                """
                SELECT * FROM positions
                WHERE user_id = ? AND wallet_id = ?
                ORDER BY ticker ASC
                """,
                (int(user_id), int(wallet_id)),
            ).fetchall()
        return [self._row_to_position(dict(r)) for r in rows]

    def get_position(
        self,
        user_id: int,
        wallet_id: int,
        ticker: str,
        conn: sqlite3.Connection | None = None,
    ) -> Position | None:
        clean_tk = normalize_b3_ticker(ticker)
        if not clean_tk:
            return None

        def _fetch(c: sqlite3.Connection) -> Position | None:
            row = c.execute(
                """
                SELECT * FROM positions
                WHERE user_id = ? AND wallet_id = ? AND ticker = ?
                """,
                (int(user_id), int(wallet_id), clean_tk),
            ).fetchone()
            return self._row_to_position(dict(row)) if row is not None else None

        if conn is not None:
            return _fetch(conn)
        with self.db.readonly() as ro_conn:
            return _fetch(ro_conn)

    def upsert_position(
        self,
        user_id: int,
        wallet_id: int,
        pos: Position,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        clean_tk = normalize_b3_ticker(pos.ticker)
        if not clean_tk or int(pos.quantity) <= 0:
            return
        now_iso = get_brt_now().isoformat()
        opened_iso = pos.opened_at or now_iso

        def _exec(c: sqlite3.Connection) -> None:
            c.execute(
                """
                INSERT INTO positions (
                    user_id, wallet_id, ticker, quantity, entry_price, current_price,
                    stop_loss, highest_price, fiscal_avg_price, partial_tp_taken,
                    do_not_touch, ticket, opened_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(wallet_id, ticker) DO UPDATE SET
                    quantity = excluded.quantity,
                    entry_price = excluded.entry_price,
                    current_price = excluded.current_price,
                    stop_loss = excluded.stop_loss,
                    highest_price = excluded.highest_price,
                    fiscal_avg_price = excluded.fiscal_avg_price,
                    partial_tp_taken = excluded.partial_tp_taken,
                    do_not_touch = excluded.do_not_touch,
                    ticket = excluded.ticket,
                    updated_at = excluded.updated_at
                WHERE positions.user_id = excluded.user_id
                """,
                (
                    int(user_id),
                    int(wallet_id),
                    clean_tk,
                    int(pos.quantity),
                    round(float(pos.entry_price), 4),
                    round(float(pos.current_price), 4),
                    round(float(pos.stop_loss), 4),
                    round(float(pos.highest_price), 4),
                    round(float(pos.fiscal_avg_price), 4),
                    int(bool(pos.partial_tp_taken)),
                    int(bool(pos.do_not_touch)),
                    int(pos.ticket),
                    opened_iso,
                    now_iso,
                ),
            )

        if conn is not None:
            _exec(conn)
            return
        with self.db.transaction() as tx_conn:
            _exec(tx_conn)

    def update_position_stop(
        self,
        user_id: int,
        wallet_id: int,
        ticker: str,
        new_stop_loss: float,
        highest_price: float | None = None,
        current_price: float | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> bool:
        clean_tk = normalize_b3_ticker(ticker)
        if not clean_tk:
            return False
        now_iso = get_brt_now().isoformat()

        def _exec(c: sqlite3.Connection) -> bool:
            cur = c.execute(
                """
                UPDATE positions
                SET stop_loss = ?,
                    highest_price = CASE WHEN ? IS NOT NULL THEN ? ELSE highest_price END,
                    current_price = CASE WHEN ? IS NOT NULL THEN ? ELSE current_price END,
                    updated_at = ?
                WHERE user_id = ? AND wallet_id = ? AND ticker = ?
                """,
                (
                    round(float(new_stop_loss), 4),
                    highest_price,
                    round(float(highest_price), 4) if highest_price is not None else None,
                    current_price,
                    round(float(current_price), 4) if current_price is not None else None,
                    now_iso,
                    int(user_id),
                    int(wallet_id),
                    clean_tk,
                ),
            )
            return int(cur.rowcount or 0) > 0

        if conn is not None:
            return _exec(conn)
        with self.db.transaction() as tx_conn:
            return _exec(tx_conn)

    def delete_position(
        self,
        user_id: int,
        wallet_id: int,
        ticker: str,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        clean_tk = normalize_b3_ticker(ticker)

        def _exec(c: sqlite3.Connection) -> None:
            c.execute(
                "DELETE FROM positions WHERE user_id = ? AND wallet_id = ? AND ticker = ?",
                (int(user_id), int(wallet_id), clean_tk),
            )

        if conn is not None:
            _exec(conn)
            return
        with self.db.transaction() as tx_conn:
            _exec(tx_conn)

    def set_do_not_touch(self, user_id: int, wallet_id: int, ticker: str, flag: bool) -> bool:
        clean_tk = normalize_b3_ticker(ticker)
        now_iso = get_brt_now().isoformat()
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE positions
                SET do_not_touch = ?, updated_at = ?
                WHERE user_id = ? AND wallet_id = ? AND ticker = ?
                """,
                (int(bool(flag)), now_iso, int(user_id), int(wallet_id), clean_tk),
            )
            return int(cur.rowcount or 0) > 0

    def record_trade(
        self,
        user_id: int,
        wallet_id: int,
        ticker: str,
        action: str,
        quantity: int,
        price: float,
        fee: float = 0.0,
        realized_pnl: float = 0.0,
        stop_loss: float = 0.0,
        is_day_trade: bool = False,
        client_order_id: str = "",
        reasoning: str = "",
        timestamp: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        clean_tk = normalize_b3_ticker(ticker)
        clean_act = action.strip().upper()
        ts = timestamp or get_brt_now().isoformat()
        total_val = round(float(quantity) * float(price), 2)
        clean_coid = (client_order_id or "").strip()[:64]

        def _exec(c: sqlite3.Connection) -> int:
            if clean_coid:
                dup = c.execute(
                    """
                    SELECT id FROM trades
                    WHERE user_id = ? AND wallet_id = ? AND client_order_id = ?
                    LIMIT 1
                    """,
                    (int(user_id), int(wallet_id), clean_coid),
                ).fetchone()
                if dup is not None:
                    return int(dup["id"])
            cur = c.execute(
                """
                INSERT INTO trades (
                    user_id, wallet_id, ticker, action, quantity, price, total_value,
                    fee, realized_pnl, stop_loss, is_day_trade, client_order_id, reasoning, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(user_id),
                    int(wallet_id),
                    clean_tk,
                    clean_act,
                    int(quantity),
                    round(float(price), 4),
                    total_val,
                    round(float(fee), 4),
                    round(float(realized_pnl), 2),
                    round(float(stop_loss), 4),
                    int(bool(is_day_trade)),
                    clean_coid,
                    (reasoning or "").strip()[:500],
                    ts,
                ),
            )
            return int(cur.lastrowid or 0)

        if conn is not None:
            return _exec(conn)
        with self.db.transaction() as tx_conn:
            return _exec(tx_conn)

    def list_trades(self, user_id: int, wallet_id: int, limit: int = 100) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 500))
        with self.db.readonly() as conn:
            rows = conn.execute(
                """
                SELECT * FROM trades
                WHERE user_id = ? AND wallet_id = ?
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                (int(user_id), int(wallet_id), capped),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_month_sell_trades(
        self,
        user_id: int,
        wallet_id: int,
        year_month: str | None = None,
    ) -> list[dict[str, Any]]:
        ym = (year_month or get_brt_now().strftime("%Y-%m")).strip()[:7]
        start_iso, end_iso = _month_iso_bounds(ym)
        with self.db.readonly() as conn:
            rows = conn.execute(
                """
                SELECT * FROM trades
                WHERE user_id = ? AND wallet_id = ? AND action = 'SELL'
                  AND timestamp >= ? AND timestamp < ?
                ORDER BY timestamp ASC, id ASC
                """,
                (int(user_id), int(wallet_id), start_iso, end_iso),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_user_month_exempt_stock_totals(
        self,
        user_id: int,
        year_month: str | None = None,
        real_wallets_only: bool = True,
    ) -> tuple[float, float]:
        ym = (year_month or get_brt_now().strftime("%Y-%m")).strip()[:7]
        start_iso, end_iso = _month_iso_bounds(ym)
        sql = """
            SELECT t.ticker, t.total_value, t.realized_pnl
            FROM trades t
            JOIN user_wallets w ON w.id = t.wallet_id AND w.user_id = t.user_id
            WHERE t.user_id = ?
              AND t.action = 'SELL'
              AND t.is_day_trade = 0
              AND t.timestamp >= ?
              AND t.timestamp < ?
        """
        if real_wallets_only:
            sql += " AND lower(w.connector_type) != 'paper_b3'"
        with self.db.readonly() as conn:
            rows = conn.execute(sql, (int(user_id), start_iso, end_iso)).fetchall()
        total_sales = 0.0
        total_profit = 0.0
        for r in rows:
            tk = str(r["ticker"] or "")
            if is_b3_pf_20k_exempt_eligible_stock(tk):
                total_sales += float(r["total_value"] or 0.0)
                total_profit += float(r["realized_pnl"] or 0.0)
        return round(total_sales, 2), round(total_profit, 2)

    def get_user_month_exempt_stock_sales_total(
        self,
        user_id: int,
        year_month: str | None = None,
        real_wallets_only: bool = True,
    ) -> float:
        sales, _ = self.get_user_month_exempt_stock_totals(
            user_id=user_id,
            year_month=year_month,
            real_wallets_only=real_wallets_only,
        )
        return sales

    def has_same_day_action(
        self,
        user_id: int,
        wallet_id: int,
        ticker: str,
        action: str,
        day_iso_prefix: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> bool:
        clean_tk = normalize_b3_ticker(ticker)
        day_str = (day_iso_prefix or get_brt_now().date().isoformat())[:10]
        start_iso, end_iso = _day_iso_bounds(day_str)

        def _fetch(c: sqlite3.Connection) -> bool:
            row = c.execute(
                """
                SELECT id FROM trades
                WHERE user_id = ? AND wallet_id = ? AND ticker = ?
                  AND action = ? AND timestamp >= ? AND timestamp < ?
                LIMIT 1
                """,
                (int(user_id), int(wallet_id), clean_tk, action.strip().upper(), start_iso, end_iso),
            ).fetchone()
            return row is not None

        if conn is not None:
            return _fetch(conn)
        with self.db.readonly() as ro_conn:
            return _fetch(ro_conn)

    def mark_same_day_sells_as_day_trade(
        self,
        user_id: int,
        wallet_id: int,
        ticker: str,
        day_iso_prefix: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        clean_tk = normalize_b3_ticker(ticker)
        if not clean_tk:
            return 0
        day_str = (day_iso_prefix or get_brt_now().date().isoformat())[:10]
        start_iso, end_iso = _day_iso_bounds(day_str)
        note_suffix = " [Reclassificado Day-Trade por recompra no mesmo pregão]"

        def _exec(c: sqlite3.Connection) -> int:
            cur = c.execute(
                """
                UPDATE trades
                SET is_day_trade = 1,
                    reasoning = CASE
                        WHEN instr(reasoning, 'Day-Trade') > 0 THEN reasoning
                        ELSE substr(reasoning || ?, 1, 500)
                    END
                WHERE user_id = ?
                  AND wallet_id = ?
                  AND ticker = ?
                  AND action = 'SELL'
                  AND timestamp >= ?
                  AND timestamp < ?
                  AND is_day_trade = 0
                """,
                (note_suffix, int(user_id), int(wallet_id), clean_tk, start_iso, end_iso),
            )
            return int(cur.rowcount or 0)

        if conn is not None:
            return _exec(conn)
        with self.db.transaction() as tx_conn:
            return _exec(tx_conn)

    def find_trade_by_client_order_id(
        self,
        user_id: int,
        wallet_id: int,
        client_order_id: str,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any] | None:
        clean_id = (client_order_id or "").strip()
        if not clean_id:
            return None

        def _fetch(c: sqlite3.Connection) -> dict[str, Any] | None:
            row = c.execute(
                """
                SELECT * FROM trades
                WHERE user_id = ? AND wallet_id = ? AND client_order_id = ?
                LIMIT 1
                """,
                (int(user_id), int(wallet_id), clean_id),
            ).fetchone()
            return dict(row) if row is not None else None

        if conn is not None:
            return _fetch(conn)
        with self.db.readonly() as ro_conn:
            return _fetch(ro_conn)

    def get_trade_stats(self, user_id: int, wallet_id: int) -> dict[str, Any]:
        with self.db.readonly() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_trades,
                    SUM(CASE WHEN action = 'SELL' THEN 1 ELSE 0 END) AS sell_trades,
                    SUM(CASE WHEN action = 'SELL' AND realized_pnl > 0 THEN 1 ELSE 0 END) AS winning_sells,
                    COALESCE(SUM(CASE WHEN action = 'SELL' THEN realized_pnl ELSE 0.0 END), 0.0) AS realized_pnl_total,
                    COALESCE(SUM(fee), 0.0) AS total_fees
                FROM trades
                WHERE user_id = ? AND wallet_id = ?
                """,
                (int(user_id), int(wallet_id)),
            ).fetchone()
        total = int(row["total_trades"] or 0) if row else 0
        sells = int(row["sell_trades"] or 0) if row else 0
        wins = int(row["winning_sells"] or 0) if row else 0
        win_rate = round((wins / sells) * 100.0, 2) if sells > 0 else 0.0
        return {
            "total_trades": total,
            "sell_trades": sells,
            "winning_sells": wins,
            "win_rate": win_rate,
            "realized_pnl_total": round(float(row["realized_pnl_total"] or 0.0), 2) if row else 0.0,
            "total_fees": round(float(row["total_fees"] or 0.0), 2) if row else 0.0,
        }

    def record_decision(
        self,
        user_id: int,
        wallet_id: int,
        ticker: str,
        action: str,
        confidence: float,
        trend_signal: str,
        sentiment_score: float,
        reasoning: str,
    ) -> None:
        now_iso = get_brt_now().isoformat()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ai_decisions (
                    user_id, wallet_id, ticker, action, confidence,
                    trend_signal, sentiment_score, reasoning, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(user_id),
                    int(wallet_id),
                    normalize_b3_ticker(ticker) or "MARKET",
                    str(action).strip().upper()[:24],
                    round(float(confidence), 4),
                    str(trend_signal)[:24],
                    round(float(sentiment_score), 4),
                    str(reasoning)[:500],
                    now_iso,
                ),
            )

    def list_decisions(self, user_id: int, wallet_id: int, limit: int = 50) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 250))
        with self.db.readonly() as conn:
            rows = conn.execute(
                """
                SELECT * FROM ai_decisions
                WHERE user_id = ? AND wallet_id = ?
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                (int(user_id), int(wallet_id), capped),
            ).fetchall()
        return [dict(r) for r in rows]

    def record_equity_snapshot(
        self,
        user_id: int,
        wallet_id: int,
        total_equity: float,
        operational_equity: float,
        free_cash: float,
        allocated_capital: float,
        vault_reserve_cash: float,
        pnl_percent: float,
        daily_pnl_percent: float,
    ) -> None:
        now = get_brt_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO equity_snapshots (
                    user_id, wallet_id, total_equity, operational_equity, free_cash,
                    allocated_capital, vault_reserve_cash, pnl_percent, daily_pnl_percent,
                    snapshot_date, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(user_id),
                    int(wallet_id),
                    round(float(total_equity), 2),
                    round(float(operational_equity), 2),
                    round(float(free_cash), 2),
                    round(float(allocated_capital), 2),
                    round(float(vault_reserve_cash), 2),
                    round(float(pnl_percent), 4),
                    round(float(daily_pnl_percent), 4),
                    now.date().isoformat(),
                    now.isoformat(),
                ),
            )

    def get_latest_equity_snapshot(
        self,
        user_id: int,
        wallet_id: int,
    ) -> dict[str, Any] | None:
        with self.db.readonly() as conn:
            row = conn.execute(
                """
                SELECT * FROM equity_snapshots
                WHERE user_id = ? AND wallet_id = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (int(user_id), int(wallet_id)),
            ).fetchone()
        return dict(row) if row is not None else None

    def get_day_baseline_operational_equity(
        self,
        user_id: int,
        wallet_id: int,
        snapshot_date: str | None = None,
    ) -> float | None:
        day_str = (snapshot_date or get_brt_now().date().isoformat())[:10]
        with self.db.readonly() as conn:
            row = conn.execute(
                """
                SELECT operational_equity FROM equity_snapshots
                WHERE user_id = ? AND wallet_id = ? AND snapshot_date = ?
                ORDER BY id ASC
                LIMIT 1
                """,
                (int(user_id), int(wallet_id), day_str),
            ).fetchone()
        return float(row["operational_equity"]) if row is not None else None

    def get_day_baseline_total_equity(
        self,
        user_id: int,
        wallet_id: int,
        snapshot_date: str | None = None,
    ) -> float | None:
        day_str = (snapshot_date or get_brt_now().date().isoformat())[:10]
        with self.db.readonly() as conn:
            row = conn.execute(
                """
                SELECT total_equity FROM equity_snapshots
                WHERE user_id = ? AND wallet_id = ? AND snapshot_date = ?
                ORDER BY id ASC
                LIMIT 1
                """,
                (int(user_id), int(wallet_id), day_str),
            ).fetchone()
        return float(row["total_equity"]) if row is not None else None

    def list_daily_equity_curve(
        self,
        user_id: int,
        wallet_id: int,
        days: int | None = 90,
    ) -> list[dict[str, Any]]:
        uid = int(user_id)
        wid = int(wallet_id)
        with self.db.readonly() as conn:
            if days is not None and int(days) > 0:
                safe_days = max(1, min(int(days), 3650))
                cutoff_date = (get_brt_now().date() - timedelta(days=safe_days)).isoformat()
                rows = conn.execute(
                    """
                    SELECT e.*
                    FROM equity_snapshots e
                    JOIN (
                        SELECT MAX(id) AS max_id
                        FROM equity_snapshots
                        WHERE user_id = ? AND wallet_id = ? AND snapshot_date >= ?
                        GROUP BY snapshot_date
                    ) g ON g.max_id = e.id
                    ORDER BY e.snapshot_date ASC, e.id ASC
                    """,
                    (uid, wid, cutoff_date),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT e.*
                    FROM equity_snapshots e
                    JOIN (
                        SELECT MAX(id) AS max_id
                        FROM equity_snapshots
                        WHERE user_id = ? AND wallet_id = ?
                        GROUP BY snapshot_date
                    ) g ON g.max_id = e.id
                    ORDER BY e.snapshot_date ASC, e.id ASC
                    """,
                    (uid, wid),
                ).fetchall()
        return [dict(r) for r in rows]

    def list_intraday_equity_curve(
        self,
        user_id: int,
        wallet_id: int,
        date_str: str | None = None,
        limit: int = 600,
    ) -> list[dict[str, Any]]:
        uid = int(user_id)
        wid = int(wallet_id)
        capped = max(1, min(int(limit), 2000))
        explicit_date = (date_str or "").strip()[:10] if date_str else ""
        target_date = explicit_date or get_brt_now().date().isoformat()
        with self.db.readonly() as conn:
            rows = conn.execute(
                """
                SELECT * FROM (
                    SELECT * FROM equity_snapshots
                    WHERE user_id = ? AND wallet_id = ? AND snapshot_date = ?
                    ORDER BY id DESC
                    LIMIT ?
                ) ORDER BY id ASC
                """,
                (uid, wid, target_date, capped),
            ).fetchall()
            if not rows and not explicit_date:
                latest_row = conn.execute(
                    """
                    SELECT snapshot_date FROM equity_snapshots
                    WHERE user_id = ? AND wallet_id = ?
                    ORDER BY snapshot_date DESC, id DESC
                    LIMIT 1
                    """,
                    (uid, wid),
                ).fetchone()
                if latest_row is not None:
                    fallback_date = str(latest_row["snapshot_date"])
                    rows = conn.execute(
                        """
                        SELECT * FROM (
                            SELECT * FROM equity_snapshots
                            WHERE user_id = ? AND wallet_id = ? AND snapshot_date = ?
                            ORDER BY id DESC
                            LIMIT ?
                        ) ORDER BY id ASC
                        """,
                        (uid, wid, fallback_date, capped),
                    ).fetchall()
        return [dict(r) for r in rows]

    def list_equity_curve(self, user_id: int, wallet_id: int, limit: int = 300) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 1000))
        with self.db.readonly() as conn:
            rows = conn.execute(
                """
                SELECT * FROM (
                    SELECT * FROM equity_snapshots
                    WHERE user_id = ? AND wallet_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                ) ORDER BY id ASC
                """,
                (int(user_id), int(wallet_id), capped),
            ).fetchall()
        return [dict(r) for r in rows]
