# free signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import math
import threading
from typing import Any

from domain.b3_rules import get_brt_now, normalize_b3_ticker
from domain.models import MarketQuote, Position
from observability.logger import get_logger

logger = get_logger("market.corporate_actions")


def _snap_split_ratio(raw_ratio: float) -> float:
    if raw_ratio <= 0.0 or not math.isfinite(raw_ratio):
        return 1.0
    if raw_ratio >= 1.0:
        nearest_int = round(raw_ratio)
        if nearest_int >= 2 and abs(raw_ratio - nearest_int) <= 0.12:
            return float(nearest_int)
        half_step = round(raw_ratio * 2.0) / 2.0
        if half_step >= 1.5 and abs(raw_ratio - half_step) <= 0.06:
            return float(half_step)
        return round(raw_ratio, 6)
    inv = 1.0 / raw_ratio
    nearest_inv = round(inv)
    if nearest_inv >= 2 and abs(inv - nearest_inv) / float(nearest_inv) <= 0.08:
        return round(1.0 / float(nearest_inv), 6)
    return round(raw_ratio, 6)


class CorporateActionGuard:
    def __init__(self, db: Any = None) -> None:
        self.db = db
        self._lock = threading.Lock()
        self._applied_events: dict[tuple[int, str, str], bool] = {}

    def _has_applied(self, wallet_id: int, ticker: str, event_key: str) -> bool:
        key = (int(wallet_id), ticker, event_key)
        with self._lock:
            return key in self._applied_events

    def _mark_applied(self, wallet_id: int, ticker: str, event_key: str) -> None:
        key = (int(wallet_id), ticker, event_key)
        with self._lock:
            self._applied_events.pop(key, None)
            self._applied_events[key] = True
            while len(self._applied_events) > 4096:
                self._applied_events.pop(next(iter(self._applied_events)), None)

    def _execute_db_update(
        self,
        sql: str,
        params: tuple[Any, ...],
        db_override: Any = None,
    ) -> bool:
        target_db = db_override if db_override is not None else self.db
        if target_db is None:
            return False
        try:
            if hasattr(target_db, "transaction"):
                with target_db.transaction() as conn:
                    conn.execute(sql, params)
                return True
            if hasattr(target_db, "write_connection"):
                with target_db.write_connection() as conn:
                    conn.execute(sql, params)
                    conn.commit()
                return True
            if hasattr(target_db, "get_connection"):
                with target_db.get_connection() as conn:
                    conn.execute(sql, params)
                    conn.commit()
                return True
            if hasattr(target_db, "execute"):
                target_db.execute(sql, params)
                if hasattr(target_db, "commit"):
                    target_db.commit()
                return True
        except Exception as exc:
            logger.warning("Falha ao atualizar posição por evento corporativo: %s", exc)
        return False

    def inspect_and_apply(
        self,
        user_id: int,
        wallet_id: int,
        positions: list[Position],
        quotes: dict[str, MarketQuote],
        corporate_events: dict[str, dict[str, float]] | None = None,
        is_simulation: bool = False,
        db: Any = None,
    ) -> dict[str, Any]:
        adjusted_dividends: list[dict[str, Any]] = []
        adjusted_splits: list[dict[str, Any]] = []
        split_holds: set[str] = set()

        if not positions:
            return {
                "adjusted_dividends": adjusted_dividends,
                "adjusted_splits": adjusted_splits,
                "split_holds": split_holds,
            }

        today_key = get_brt_now().date().isoformat()
        events_map = corporate_events or {}
        quotes_map = quotes or {}

        bova_q = quotes_map.get("BOVA11")
        market_crash = bool(bova_q is not None and float(bova_q.change_pct) <= -10.0)

        for pos in positions:
            if pos.quantity <= 0:
                continue
            norm_tk = normalize_b3_ticker(pos.ticker)
            if not norm_tk:
                continue

            ev = events_map.get(norm_tk) or events_map.get(pos.ticker) or {}
            q = quotes_map.get(norm_tk) or quotes_map.get(pos.ticker)
            live_px = float(q.price) if (q is not None and math.isfinite(q.price) and q.price > 0.0) else 0.0

            raw_split = float(ev.get("split_ratio", ev.get("split", 0.0)) or 0.0)
            eff_split_ratio = (
                raw_split
                if (math.isfinite(raw_split) and raw_split > 0.0 and abs(raw_split - 1.0) > 1e-4)
                else 0.0
            )

            if eff_split_ratio == 0.0 and live_px > 0.0 and not market_crash:
                ref_px = 0.0
                if pos.current_price > 0.0 and abs(pos.current_price - live_px) > 1e-4:
                    ref_px = float(pos.current_price)
                elif pos.entry_price > 0.0 and (live_px / float(pos.entry_price)) <= 0.54:
                    ref_px = float(pos.entry_price)
                elif (
                    pos.highest_price > 0.0
                    and pos.highest_price < live_px
                    and (live_px / float(pos.highest_price)) >= 1.85
                ):
                    ref_px = float(pos.entry_price) if pos.entry_price > 0.0 else float(pos.highest_price)

                if ref_px > 0.0:
                    jump_ratio = live_px / ref_px
                    if jump_ratio >= 1.85 or jump_ratio <= 0.54:
                        eff_split_ratio = _snap_split_ratio(ref_px / live_px)

            if eff_split_ratio > 0.0 and abs(eff_split_ratio - 1.0) > 1e-4:
                if not is_simulation:
                    split_holds.add(norm_tk)
                    logger.warning(
                        "Pausa cautelar por desdobramento/grupamento detectado em %s (carteira %s, razão %.4f).",
                        norm_tk,
                        wallet_id,
                        eff_split_ratio,
                    )
                elif not pos.do_not_touch:
                    split_key = f"SPLIT:{today_key}:{eff_split_ratio:.4f}"
                    if not self._has_applied(wallet_id, norm_tk, split_key):
                        old_qty = int(pos.quantity)
                        old_entry = float(pos.entry_price)
                        new_qty = max(1, int(round(pos.quantity * eff_split_ratio)))
                        new_entry = round(max(0.01, pos.entry_price / eff_split_ratio), 4)
                        base_fiscal = pos.fiscal_avg_price if pos.fiscal_avg_price > 0.0 else pos.entry_price
                        new_fiscal = round(max(0.01, base_fiscal / eff_split_ratio), 4)
                        base_high = pos.highest_price if pos.highest_price > 0.0 else pos.entry_price
                        new_high = round(max(new_entry, base_high / eff_split_ratio), 4)
                        new_sl = (
                            round(max(0.01, pos.stop_loss / eff_split_ratio), 2)
                            if pos.stop_loss > 0.0
                            else 0.0
                        )

                        pos.quantity = new_qty
                        pos.entry_price = new_entry
                        pos.fiscal_avg_price = new_fiscal
                        pos.highest_price = new_high
                        pos.stop_loss = new_sl
                        if live_px > 0.0:
                            pos.current_price = round(live_px, 4)

                        updated_ok = self._execute_db_update(
                            "UPDATE positions SET quantity = ?, entry_price = ?, fiscal_avg_price = ?, highest_price = ?, stop_loss = ? WHERE wallet_id = ? AND ticker = ?",
                            (new_qty, new_entry, new_fiscal, new_high, new_sl, int(wallet_id), pos.ticker),
                            db_override=db,
                        )
                        if not updated_ok:
                            self._execute_db_update(
                                "UPDATE positions SET quantity = ?, entry_price = ?, stop_loss = ? WHERE wallet_id = ? AND ticker = ?",
                                (new_qty, new_entry, new_sl, int(wallet_id), pos.ticker),
                                db_override=db,
                            )

                        self._mark_applied(wallet_id, norm_tk, split_key)
                        adjusted_splits.append(
                            {
                                "user_id": int(user_id),
                                "wallet_id": int(wallet_id),
                                "ticker": norm_tk,
                                "split_ratio": round(eff_split_ratio, 6),
                                "old_quantity": old_qty,
                                "new_quantity": new_qty,
                                "old_entry_price": round(old_entry, 4),
                                "new_entry_price": new_entry,
                                "new_stop_loss": new_sl,
                            }
                        )

            div_amount = float(ev.get("dividend", ev.get("div_amount", 0.0)) or 0.0)
            if math.isfinite(div_amount) and div_amount > 0.0 and not pos.do_not_touch:
                div_key = f"DIV:{today_key}:{div_amount:.4f}"
                if not self._has_applied(wallet_id, norm_tk, div_key):
                    old_sl = float(pos.stop_loss)
                    if pos.stop_loss > 0.0:
                        pos.stop_loss = round(max(0.01, pos.stop_loss - div_amount), 2)
                        self._execute_db_update(
                            "UPDATE positions SET stop_loss = ? WHERE wallet_id = ? AND ticker = ?",
                            (pos.stop_loss, int(wallet_id), pos.ticker),
                            db_override=db,
                        )
                    self._mark_applied(wallet_id, norm_tk, div_key)
                    adjusted_dividends.append(
                        {
                            "user_id": int(user_id),
                            "wallet_id": int(wallet_id),
                            "ticker": norm_tk,
                            "dividend": round(div_amount, 4),
                            "old_stop_loss": round(old_sl, 2),
                            "new_stop_loss": round(pos.stop_loss, 2),
                        }
                    )

        return {
            "adjusted_dividends": adjusted_dividends,
            "adjusted_splits": adjusted_splits,
            "split_holds": split_holds,
        }
