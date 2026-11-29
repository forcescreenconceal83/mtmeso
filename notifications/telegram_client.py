# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import threading
import time
from typing import Any, Callable
import requests

from config.settings import settings
from observability.logger import get_logger

logger = get_logger("telegram")


class TelegramClient:
    def __init__(
        self,
        token: str | None = None,
        admin_chat_id: str | None = None,
        admin_user_ids: frozenset[int] | None = None,
    ) -> None:
        self.token = (token if token is not None else settings.TELEGRAM_TOKEN).strip()
        self.admin_chat_id = (admin_chat_id if admin_chat_id is not None else settings.TELEGRAM_CHAT_ID).strip()
        self.admin_user_ids = (
            admin_user_ids if admin_user_ids is not None else settings.TELEGRAM_ADMIN_USER_IDS
        )
        self._lock = threading.Lock()
        self._last_update_id: int = 0
        self._last_send_mono: dict[str, float] = {}
        self._max_tracked_chats: int = 512
        self._min_send_interval_sec: float = 0.05
        self._session = requests.Session()

    @property
    def is_bot_configured(self) -> bool:
        return bool(self.token)

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.admin_chat_id)

    def send_admin_alert(self, message: str) -> bool:
        if not self.enabled:
            return False
        return self.send_to_chat(self.admin_chat_id, message)

    def send_wallet_notification(self, wallet_chat_id: str | None, message: str) -> bool:
        target = (wallet_chat_id or "").strip()
        if not self.token or not target:
            return False
        return self.send_to_chat(target, message)

    def send_test_notification(self, chat_id: str | None = None) -> tuple[bool, str]:
        target = (chat_id if chat_id is not None else self.admin_chat_id or "").strip()
        if not self.is_bot_configured:
            return False, "Token do Bot Telegram (TELEGRAM_TOKEN) não está configurado no servidor."
        if not target:
            return False, "Informe um Chat ID válido para enviar a notificação de teste."
        test_msg = (
            f"[{settings.ENVIRONMENT_LABEL}] Córtex IA v{settings.VERSION} — "
            f"Teste de notificações ativo com sucesso para o chat {target}."
        )
        ok = self.send_to_chat(target, test_msg)
        if ok:
            return True, "Mensagem de teste entregue com sucesso no Telegram."
        return (
            False,
            "Não foi possível entregar a mensagem no Telegram. Confirme o Chat ID e se o bot recebeu /start.",
        )

    def send_to_chat(self, chat_id: str, text: str) -> bool:
        clean_chat = (chat_id or "").strip()
        if not self.token or not clean_chat or not text:
            return False
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        try:
            with self._lock:
                now_m = time.monotonic()
                prev_m = self._last_send_mono.get(clean_chat, 0.0)
                wait_s = self._min_send_interval_sec - (now_m - prev_m)
                if wait_s > 0.0:
                    time.sleep(min(wait_s, 0.25))
                resp = self._session.post(
                    url,
                    json={
                        "chat_id": clean_chat,
                        "text": text[:4000],
                        "disable_web_page_preview": True,
                    },
                    timeout=10,
                )
                if (
                    clean_chat not in self._last_send_mono
                    and len(self._last_send_mono) >= self._max_tracked_chats
                ):
                    oldest = sorted(self._last_send_mono.items(), key=lambda kv: kv[1])[
                        : max(1, self._max_tracked_chats // 4)
                    ]
                    for old_chat, _ in oldest:
                        self._last_send_mono.pop(old_chat, None)
                self._last_send_mono[clean_chat] = time.monotonic()
            return resp.status_code == 200
        except Exception as exc:
            logger.warning("Falha de envio Telegram: %s", exc)
            return False

    def is_authorized_luke_sender(self, update: dict[str, Any]) -> bool:
        if "channel_post" in update or "edited_channel_post" in update:
            return False
        msg = update.get("message")
        if not isinstance(msg, dict):
            return False
        sender = msg.get("from")
        chat = msg.get("chat")
        if not isinstance(sender, dict) or not isinstance(chat, dict):
            return False
        if bool(sender.get("is_bot", False)):
            return False
        sender_id = sender.get("id")
        if not isinstance(sender_id, int) or sender_id <= 0:
            return False
        if not self.admin_user_ids or sender_id not in self.admin_user_ids:
            return False
        if str(chat.get("type", "")) != "private":
            return False
        if self.admin_chat_id and str(chat.get("id", "")) != self.admin_chat_id:
            return False
        return True

    def poll_authorized_commands(
        self,
        handler: Callable[[str, list[str]], str | None],
    ) -> int:
        if not self.enabled or not self.admin_user_ids:
            return 0
        url = f"https://api.telegram.org/bot{self.token}/getUpdates"
        try:
            with self._lock:
                params: dict[str, Any] = {
                    "timeout": 0,
                    "allowed_updates": ["message"],
                }
                if self._last_update_id > 0:
                    params["offset"] = self._last_update_id + 1
                resp = self._session.get(url, params=params, timeout=8)
                if resp.status_code != 200:
                    return 0
                body = resp.json()
                updates = body.get("result", []) if isinstance(body, dict) else []
                max_uid = self._last_update_id
                for upd in updates:
                    if isinstance(upd, dict):
                        uid = int(upd.get("update_id", 0) or 0)
                        if uid > max_uid:
                            max_uid = uid
                self._last_update_id = max_uid
        except Exception:
            return 0

        processed = 0
        for upd in updates:
            if not isinstance(upd, dict):
                continue
            if not self.is_authorized_luke_sender(upd):
                continue
            text = str(upd.get("message", {}).get("text", "") or "").strip()
            if not text.startswith("/"):
                continue
            parts = text.split()
            cmd = parts[0].split("@")[0].lower()
            reply = handler(cmd, parts[1:])
            if reply:
                self.send_admin_alert(reply)
            processed += 1
        return processed

    def close(self) -> None:
        with self._lock:
            try:
                self._session.close()
            except Exception:
                pass
