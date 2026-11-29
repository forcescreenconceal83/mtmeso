# free signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time

from config.settings import settings
from security.key_manager import KeyManager, key_manager


class StepUpAuthManager:
    def __init__(
        self,
        km: KeyManager | None = None,
        ttl_seconds: int | None = None,
        max_grants: int = 2048,
    ) -> None:
        self._km = km or key_manager
        self.ttl_seconds = int(ttl_seconds if ttl_seconds is not None else settings.STEP_UP_TTL_SECONDS)
        self.max_grants = max(64, int(max_grants))
        self._lock = threading.Lock()
        self._grants: dict[str, tuple[int, str, float]] = {}

    def _prune_locked(self, now: float, reserve_one: bool = False) -> None:
        expired = [tok for tok, (_, _, exp) in self._grants.items() if exp <= now]
        for tok in expired:
            self._grants.pop(tok, None)
        limit = self.max_grants - (1 if reserve_one else 0)
        if len(self._grants) > max(1, limit):
            ordered = sorted(self._grants.items(), key=lambda kv: kv[1][2])
            for tok, _ in ordered[: len(self._grants) - max(1, limit)]:
                self._grants.pop(tok, None)

    def issue_token(self, user_id: int, session_token_hash: str) -> dict[str, int | str]:
        nonce = secrets.token_urlsafe(24)
        now = time.time()
        exp = now + self.ttl_seconds
        payload = f"{int(user_id)}:{session_token_hash}:{int(exp)}:{nonce}"
        sig = hmac.new(self._km.csrf_key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        full_token = f"{nonce}.{sig[:32]}"
        token_hash = hashlib.sha256(full_token.encode("utf-8")).hexdigest()
        with self._lock:
            self._prune_locked(now, reserve_one=True)
            self._grants[token_hash] = (int(user_id), session_token_hash, exp)
        return {
            "step_up_token": full_token,
            "expires_in": self.ttl_seconds,
        }

    def verify_token(self, token: str, user_id: int, session_token_hash: str) -> bool:
        clean = (token or "").strip()
        if not clean:
            return False
        token_hash = hashlib.sha256(clean.encode("utf-8")).hexdigest()
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            grant = self._grants.get(token_hash)
            if grant is None:
                return False
            g_uid, g_sess_hash, g_exp = grant
            if g_exp <= now:
                self._grants.pop(token_hash, None)
                return False
            return g_uid == int(user_id) and hmac.compare_digest(g_sess_hash, session_token_hash)

    def revoke_for_user(self, user_id: int) -> None:
        with self._lock:
            to_drop = [k for k, (uid, _, _) in self._grants.items() if uid == int(user_id)]
            for k in to_drop:
                self._grants.pop(k, None)


step_up_manager = StepUpAuthManager()
