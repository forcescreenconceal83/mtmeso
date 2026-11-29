# free signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import hmac
import json
from typing import Any, Iterator

from domain.b3_rules import get_brt_now
from security.audit_chain import GENESIS_HASH, audit_chain
from storage.connection import DatabaseConnection


class AuditRepository:
    def __init__(self, db: DatabaseConnection | None = None) -> None:
        self.db = db or DatabaseConnection()

    def record_event(
        self,
        event_type: str,
        actor_user_id: int | None = None,
        target_wallet_id: int | None = None,
        ip_address: str = "",
        details: dict[str, Any] | None = None,
    ) -> int:
        ts = get_brt_now().isoformat()
        clean_ip = (ip_address or "")[:64]
        details_json = audit_chain.canonicalize_details(details or {})
        with self.db.transaction() as conn:
            last = conn.execute(
                "SELECT id, entry_hash FROM security_audit_log ORDER BY id DESC LIMIT 1"
            ).fetchone()
            prev_hash = str(last["entry_hash"]) if last is not None else GENESIS_HASH
            seq_id = (int(last["id"]) + 1) if last is not None else 1
            entry_hash = audit_chain.compute_entry_hash(
                seq_id=seq_id,
                timestamp=ts,
                event_type=event_type,
                actor_user_id=actor_user_id,
                target_wallet_id=target_wallet_id,
                ip_address=clean_ip,
                details_json=details_json,
                prev_hash=prev_hash,
            )
            conn.execute(
                """
                INSERT INTO security_audit_log (
                    id, timestamp, event_type, actor_user_id, target_wallet_id,
                    ip_address, details_json, prev_hash, entry_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    seq_id,
                    ts,
                    event_type,
                    actor_user_id,
                    target_wallet_id,
                    clean_ip,
                    details_json,
                    prev_hash,
                    entry_hash,
                ),
            )
            return seq_id

    def verify_integrity(self, batch_size: int = 1000) -> dict[str, Any]:
        step = max(1, int(batch_size))
        expected_prev = GENESIS_HASH
        expected_id = 1
        checked = 0
        with self.db.readonly() as conn:
            cur = conn.execute(
                """
                SELECT id, timestamp, event_type, actor_user_id, target_wallet_id,
                       ip_address, details_json, prev_hash, entry_hash
                FROM security_audit_log
                ORDER BY id ASC
                """
            )
            while True:
                batch = cur.fetchmany(step)
                if not batch:
                    break
                for r in batch:
                    seq_id = int(r["id"])
                    row_prev = str(r["prev_hash"] or "")
                    row_hash = str(r["entry_hash"] or "")
                    if not hmac.compare_digest(row_prev, expected_prev):
                        return {
                            "valid": False,
                            "checked_count": checked,
                            "broken_at_id": seq_id,
                            "reason": "prev_hash_mismatch",
                        }
                    if seq_id != expected_id:
                        return {
                            "valid": False,
                            "checked_count": checked,
                            "broken_at_id": seq_id,
                            "reason": "sequence_gap",
                        }
                    calc_hash = audit_chain.compute_entry_hash(
                        seq_id=seq_id,
                        timestamp=str(r["timestamp"]),
                        event_type=str(r["event_type"]),
                        actor_user_id=(
                            int(r["actor_user_id"]) if r["actor_user_id"] is not None else None
                        ),
                        target_wallet_id=(
                            int(r["target_wallet_id"])
                            if r["target_wallet_id"] is not None
                            else None
                        ),
                        ip_address=str(r["ip_address"] or ""),
                        details_json=str(r["details_json"] or "{}"),
                        prev_hash=expected_prev,
                    )
                    if not hmac.compare_digest(row_hash, calc_hash):
                        return {
                            "valid": False,
                            "checked_count": checked,
                            "broken_at_id": seq_id,
                            "reason": "entry_hash_tampered",
                        }
                    expected_prev = row_hash
                    expected_id += 1
                    checked += 1
        return {
            "valid": True,
            "checked_count": checked,
            "broken_at_id": None,
            "head_hash": expected_prev,
        }

    def iter_events_for_export(
        self,
        limit: int = 5000,
        since_iso: str | None = None,
        batch_size: int = 500,
    ) -> Iterator[dict[str, Any]]:
        capped = max(1, min(int(limit), 50000))
        step = max(1, min(int(batch_size), 1000))
        clean_since = (since_iso or "").strip()
        with self.db.readonly() as conn:
            if clean_since:
                cur = conn.execute(
                    """
                    SELECT * FROM security_audit_log
                    WHERE timestamp >= ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (clean_since, capped),
                )
            else:
                cur = conn.execute(
                    """
                    SELECT * FROM security_audit_log
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (capped,),
                )
            while True:
                rows = cur.fetchmany(step)
                if not rows:
                    break
                for r in rows:
                    item = dict(r)
                    try:
                        item["details"] = json.loads(item.get("details_json") or "{}")
                    except Exception:
                        item["details"] = {}
                    yield item

    def list_events(
        self,
        limit: int = 100,
        wallet_id: int | None = None,
        actor_user_id: int | None = None,
    ) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 500))
        clauses: list[str] = []
        params: list[Any] = []
        if wallet_id is not None:
            clauses.append("target_wallet_id = ?")
            params.append(int(wallet_id))
        if actor_user_id is not None:
            clauses.append("actor_user_id = ?")
            params.append(int(actor_user_id))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(capped)
        with self.db.readonly() as conn:
            rows = conn.execute(
                f"SELECT * FROM security_audit_log {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            try:
                item["details"] = json.loads(item.get("details_json") or "{}")
            except Exception:
                item["details"] = {}
            out.append(item)
        return out
