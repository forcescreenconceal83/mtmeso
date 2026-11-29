from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from observability.auto_backup import EncryptedBackupService


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="restore_backup")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--verify-only", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    input_path: Path = args.input
    output_path: Path | None = None if args.verify_only else args.output

    if not args.verify_only and output_path is None:
        sys.stderr.write("Erro: informe --output <target.db> ou utilize --verify-only.\n")
        return 2

    service = EncryptedBackupService()
    try:
        report = service.decrypt_and_verify_snapshot(
            enc_path=input_path,
            out_db_path=output_path,
        )
        if output_path is not None:
            conn = sqlite3.connect(str(output_path), timeout=10.0)
            try:
                chk = conn.execute("PRAGMA integrity_check;").fetchone()
            finally:
                conn.close()
            if not chk or str(chk[0]).lower() != "ok":
                sys.stderr.write(f"Falha no PRAGMA integrity_check pós-restauração: {chk}\n")
                return 1
        sys.stdout.write(json.dumps(report, ensure_ascii=False) + "\n")
        return 0
    except Exception as exc:
        sys.stderr.write(f"Falha ao verificar/restaurar snapshot: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
