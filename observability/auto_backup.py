# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
import sys
import tempfile
from typing import Any
import zlib

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from config.settings import settings
from domain.b3_rules import get_brt_now
from observability.logger import get_logger
from security.key_manager import key_manager

logger = get_logger("auto_backup")


class EncryptedBackupService:
    def __init__(
        self,
        db_path: Path | None = None,
        backups_dir: Path | None = None,
        master_key: bytes | None = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path is not None else settings.DB_PATH
        self.backups_dir = Path(backups_dir) if backups_dir is not None else settings.BACKUPS_DIR
        self._master_key = master_key

    def _active_key(self) -> bytes:
        return self._master_key if self._master_key is not None else key_manager.master_key

    @staticmethod
    def _chmod_600(target: Path) -> None:
        if sys.platform != "win32":
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass

    @staticmethod
    def _chmod_700(target: Path) -> None:
        if sys.platform != "win32":
            try:
                os.chmod(target, 0o700)
            except OSError:
                pass

    def create_verified_encrypted_snapshot(
        self,
        tag: str = "scheduled",
        keep_last: int = 20,
    ) -> Path | None:
        if not self.db_path.exists():
            return None
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self._chmod_700(self.backups_dir)

        fd, tmp_name = tempfile.mkstemp(
            prefix=".tmp_cxbk_",
            suffix=".db",
            dir=str(self.backups_dir),
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        self._chmod_600(tmp_path)
        try:
            src = sqlite3.connect(str(self.db_path), timeout=15.0)
            dst = sqlite3.connect(str(tmp_path), timeout=15.0)
            try:
                src.backup(dst)
                row = dst.execute("PRAGMA integrity_check;").fetchone()
                if not row or str(row[0]).lower() != "ok":
                    raise RuntimeError(f"integrity_check falhou: {row}")
            finally:
                dst.close()
                src.close()

            raw_bytes = tmp_path.read_bytes()
            compressed = zlib.compress(raw_bytes, level=6)
            safe_tag = re.sub(r"[^A-Za-z0-9_-]", "_", (tag or "scheduled").strip()) or "scheduled"
            now_brt = get_brt_now()

            meta = {
                "format": "CXBK2",
                "compression": "zlib",
                "environment": settings.ENVIRONMENT_ID,
                "version": settings.VERSION,
                "tag": safe_tag,
                "created_at": now_brt.isoformat(),
                "raw_size": len(raw_bytes),
                "raw_sha256": hashlib.sha256(raw_bytes).hexdigest(),
            }
            meta_json_bytes = json.dumps(meta, separators=(",", ":"), sort_keys=True).encode("utf-8")
            if len(meta_json_bytes) > 65535:
                raise ValueError("Metadados CXBK2 excedem limite de 65535 bytes.")
            meta_len = struct.pack(">H", len(meta_json_bytes))

            nonce = os.urandom(12)
            aad = meta_json_bytes
            ciphertext = AESGCM(self._active_key()).encrypt(nonce, compressed, aad)

            stamp = now_brt.strftime("%Y-%m-%d_%H%M%S")
            out_file = self.backups_dir / f"auto_db_v{settings.VERSION}_{safe_tag}_{stamp}.db.enc"
            if out_file.exists():
                out_file = (
                    self.backups_dir
                    / f"auto_db_v{settings.VERSION}_{safe_tag}_{stamp}_{now_brt.microsecond:06d}.db.enc"
                )
                seq = 1
                while out_file.exists():
                    out_file = (
                        self.backups_dir
                        / f"auto_db_v{settings.VERSION}_{safe_tag}_{stamp}_{now_brt.microsecond:06d}_{seq}.db.enc"
                    )
                    seq += 1

            out_file.write_bytes(b"CXBK2" + meta_len + meta_json_bytes + nonce + ciphertext)
            self._chmod_600(out_file)
            self._prune_old_snapshots(tag=safe_tag, keep_last=keep_last)
            logger.info("Snapshot criptografado CXBK2 gerado e verificado: %s", out_file.name)
            return out_file
        except Exception as exc:
            logger.error("Falha ao criar snapshot criptografado: %s", exc)
            return None
        finally:
            tmp_path.unlink(missing_ok=True)
            Path(f"{tmp_path}-wal").unlink(missing_ok=True)
            Path(f"{tmp_path}-shm").unlink(missing_ok=True)

    def decrypt_and_verify_snapshot(
        self,
        enc_path: Path | str,
        out_db_path: Path | str | None = None,
    ) -> dict[str, Any]:
        src_enc = Path(enc_path)
        if not src_enc.exists() or not src_enc.is_file():
            raise FileNotFoundError(f"Arquivo de backup criptografado não encontrado: {src_enc}")

        blob = src_enc.read_bytes()
        aes = AESGCM(self._active_key())

        if blob.startswith(b"CXBK2"):
            if len(blob) < 5 + 2 + 12 + 16:
                raise ValueError("Arquivo CXBK2 truncado ou corrompido.")
            meta_len = struct.unpack(">H", blob[5:7])[0]
            meta_end = 7 + meta_len
            if len(blob) < meta_end + 12 + 16:
                raise ValueError("Cabeçalho CXBK2 inválido ou truncado.")
            meta_json_bytes = blob[7:meta_end]
            meta: dict[str, Any] = json.loads(meta_json_bytes.decode("utf-8"))
            nonce = blob[meta_end : meta_end + 12]
            ciphertext = blob[meta_end + 12 :]
            decrypted = aes.decrypt(nonce, ciphertext, meta_json_bytes)
            comp = str(meta.get("compression") or "zlib").lower()
            raw_bytes = zlib.decompress(decrypted) if comp == "zlib" else decrypted
            expected_sha = str(meta.get("raw_sha256") or "").strip().lower()
            if expected_sha and hashlib.sha256(raw_bytes).hexdigest().lower() != expected_sha:
                raise ValueError("Divergência de hash SHA-256 no payload SQLite descriptografado.")
            fmt_label = "CXBK2"
        elif blob.startswith(b"CXBK1"):
            if len(blob) < 5 + 12 + 16:
                raise ValueError("Arquivo CXBK1 truncado ou corrompido.")
            nonce = blob[5:17]
            ciphertext = blob[17:]
            ver_candidates: list[str] = []
            m_ver = re.search(r"_v([0-9]+\.[0-9]+\.[0-9]+)_", src_enc.name)
            if m_ver:
                ver_candidates.append(m_ver.group(1))
            for v_cand in (settings.VERSION, "0.3.0", "0.2.3", "0.2.2", "0.2.1", "0.2.0", "0.1.0"):
                if v_cand not in ver_candidates:
                    ver_candidates.append(v_cand)
            env_candidates: list[str] = []
            for e_cand in (settings.ENVIRONMENT_ID, "production", "homologation"):
                if e_cand not in env_candidates:
                    env_candidates.append(e_cand)

            raw_bytes_opt: bytes | None = None
            matched_env = settings.ENVIRONMENT_ID
            matched_ver = settings.VERSION
            last_err: Exception | None = None
            for e_cand in env_candidates:
                for v_cand in ver_candidates:
                    aad_cand = f"cortex-db-backup:{e_cand}:v{v_cand}".encode("utf-8")
                    try:
                        raw_bytes_opt = aes.decrypt(nonce, ciphertext, aad_cand)
                        matched_env = e_cand
                        matched_ver = v_cand
                        break
                    except Exception as exc:
                        last_err = exc
                if raw_bytes_opt is not None:
                    break
            if raw_bytes_opt is None:
                raise ValueError("Falha de autenticação AES-GCM no snapshot CXBK1.") from last_err
            raw_bytes = raw_bytes_opt
            meta = {
                "format": "CXBK1",
                "compression": "none",
                "environment": matched_env,
                "version": matched_ver,
                "raw_size": len(raw_bytes),
            }
            fmt_label = "CXBK1"
        else:
            raise ValueError("Assinatura de cabeçalho inválida (esperado CXBK2 ou CXBK1).")

        if out_db_path is not None:
            target_db = Path(out_db_path)
            staging_dir = target_db.parent
            staging_dir.mkdir(parents=True, exist_ok=True)
        else:
            target_db = None
            staging_dir = self.backups_dir
            staging_dir.mkdir(parents=True, exist_ok=True)
            self._chmod_700(staging_dir)

        fd, verify_tmp_str = tempfile.mkstemp(
            prefix=".tmp_restore_",
            suffix=".db",
            dir=str(staging_dir),
        )
        os.close(fd)
        verify_tmp = Path(verify_tmp_str)
        self._chmod_600(verify_tmp)
        try:
            verify_tmp.write_bytes(raw_bytes)
            self._chmod_600(verify_tmp)
            conn = sqlite3.connect(str(verify_tmp), timeout=15.0)
            try:
                chk_row = conn.execute("PRAGMA integrity_check;").fetchone()
            finally:
                conn.close()
            if not chk_row or str(chk_row[0]).lower() != "ok":
                raise RuntimeError(f"PRAGMA integrity_check falhou no backup: {chk_row}")

            restored_to: str | None = None
            if target_db is not None:
                Path(f"{target_db}-wal").unlink(missing_ok=True)
                Path(f"{target_db}-shm").unlink(missing_ok=True)
                os.replace(str(verify_tmp), str(target_db))
                self._chmod_600(target_db)
                restored_to = str(target_db.resolve())

            return {
                "valid": True,
                "integrity_check": "ok",
                "format": fmt_label,
                "metadata": meta,
                "raw_size_bytes": len(raw_bytes),
                "restored_to": restored_to,
            }
        finally:
            verify_tmp.unlink(missing_ok=True)
            Path(f"{verify_tmp}-wal").unlink(missing_ok=True)
            Path(f"{verify_tmp}-shm").unlink(missing_ok=True)

    def _prune_old_snapshots(self, tag: str | None = None, keep_last: int = 20) -> None:
        safe_keep = max(1, int(keep_last))
        matched: set[Path] = set()
        matched.update(self.backups_dir.glob("auto_db_*.db.enc"))
        matched.update(self.backups_dir.glob("cortex_auto_*.db*"))
        items = sorted(
            (p for p in matched if p.is_file()),
            key=lambda p: (p.stat().st_mtime_ns, p.name),
        )
        if len(items) > safe_keep:
            for old in items[: len(items) - safe_keep]:
                old.unlink(missing_ok=True)
