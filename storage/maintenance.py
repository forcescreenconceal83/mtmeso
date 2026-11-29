from __future__ import annotations

from datetime import timedelta
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any

from config.settings import settings
from domain.b3_rules import get_brt_now
from storage.connection import DatabaseConnection
from storage.market_hub_repo import MarketHubRepository


class DatabaseMaintenanceService:
    def __init__(self, db: DatabaseConnection | None = None) -> None:
        self.db = db or DatabaseConnection()

    def downsample_old_equity_snapshots(self, keep_intraday_days: int = 7) -> int:
        safe_days = max(1, int(keep_intraday_days))
        cutoff_date = (get_brt_now().date() - timedelta(days=safe_days)).isoformat()
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                DELETE FROM equity_snapshots
                WHERE snapshot_date < ?
                  AND id NOT IN (
                      SELECT MAX(id)
                      FROM equity_snapshots
                      WHERE snapshot_date < ?
                      GROUP BY user_id, wallet_id, snapshot_date
                  )
                """,
                (cutoff_date, cutoff_date),
            )
            return int(cur.rowcount or 0)

    def prune_expired_sessions(self) -> int:
        now = get_brt_now()
        now_iso = now.isoformat()
        idle_cutoff_iso = (
            now - timedelta(seconds=max(60, int(settings.AUTH_MAX_IDLE_SECONDS)))
        ).isoformat()
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                DELETE FROM sessions
                WHERE expires_at <= ? OR last_active_at < ?
                """,
                (now_iso, idle_cutoff_iso),
            )
            return int(cur.rowcount or 0)

    def prune_central_logs(
        self,
        central_log_db_path: str | None = None,
        retention_days: int = 60,
    ) -> int:
        raw_path = central_log_db_path if central_log_db_path is not None else settings.CENTRAL_LOG_DB
        if not raw_path:
            return 0
        target = Path(raw_path)
        if (
            central_log_db_path is None
            and sys.platform == "win32"
            and str(raw_path).startswith("/var/log/projetos")
            and not target.exists()
        ):
            target = settings.LOG_DIR / "logs.db"

        if not target.exists() or not target.is_file() or not os.access(target, os.W_OK):
            return 0

        cutoff_iso = (
            get_brt_now() - timedelta(days=max(1, int(retention_days)))
        ).isoformat(timespec="seconds")
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(str(target), timeout=5.0)
            conn.execute("PRAGMA busy_timeout=3000;")
            has_logs = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'logs'"
            ).fetchone()
            if has_logs is None:
                return 0
            cur = conn.execute("DELETE FROM logs WHERE timestamp < ?", (cutoff_iso,))
            deleted = int(cur.rowcount or 0)
            conn.commit()
            return deleted
        except Exception:
            return 0
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def run_daily_housekeeping(
        self,
        keep_intraday_days: int = 7,
        log_retention_days: int = 60,
    ) -> dict[str, Any]:
        hub_pruned = MarketHubRepository(self.db).prune_old_records(
            retention_days=int(getattr(settings, "DECISION_RETENTION_DAYS", 180))
        )
        downsampled = self.downsample_old_equity_snapshots(keep_intraday_days=keep_intraday_days)
        expired_sessions = self.prune_expired_sessions()
        pruned_logs = self.prune_central_logs(
            central_log_db_path=None,
            retention_days=log_retention_days,
        )

        wal_checkpoint_ok = False
        with self.db._lock:
            conn = self.db._raw_connect(query_only=False)
            try:
                conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
                conn.execute("PRAGMA optimize;")
                wal_checkpoint_ok = True
            except Exception:
                wal_checkpoint_ok = False
            finally:
                conn.close()

        return {
            "market_hub_pruned": hub_pruned,
            "downsampled_equity_snapshots": downsampled,
            "pruned_expired_sessions": expired_sessions,
            "pruned_central_logs": pruned_logs,
            "wal_checkpoint_ok": wal_checkpoint_ok,
            "timestamp": get_brt_now().isoformat(),
        }
