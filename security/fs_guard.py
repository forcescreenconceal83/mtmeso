# free signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import os
from pathlib import Path
import sys


def _chmod_file_0600(file_path: Path, status_report: dict[str, str]) -> None:
    if not file_path.exists() or not file_path.is_file():
        return
    if sys.platform != "win32":
        try:
            os.chmod(file_path, 0o600)
            status_report[str(file_path)] = "0600"
        except OSError:
            status_report[str(file_path)] = "chmod_skipped"
    else:
        status_report[str(file_path)] = "windows_acl"


def secure_sqlite_db_files(
    db_path: Path,
    status_report: dict[str, str] | None = None,
) -> dict[str, str]:
    report = status_report if status_report is not None else {}
    base = Path(db_path)
    for candidate in (base, Path(f"{base}-wal"), Path(f"{base}-shm")):
        _chmod_file_0600(candidate, report)
    return report


def enforce_secure_permissions(
    data_dir: Path,
    keys_dir: Path,
    backups_dir: Path,
    project_root: Path,
    db_path: Path | None = None,
) -> dict[str, str]:
    status_report: dict[str, str] = {}
    for directory in (data_dir, keys_dir, backups_dir):
        directory.mkdir(parents=True, exist_ok=True)
        if sys.platform != "win32":
            try:
                os.chmod(directory, 0o700)
                status_report[str(directory)] = "0700"
            except OSError:
                status_report[str(directory)] = "chmod_skipped"
        else:
            status_report[str(directory)] = "windows_acl"

    db_files: set[Path] = {data_dir / "cortex.db"}
    if db_path is not None:
        db_files.add(Path(db_path))
    if data_dir.exists():
        db_files.update(data_dir.glob("*.db"))

    for db_candidate in sorted(db_files, key=str):
        secure_sqlite_db_files(db_candidate, status_report)

    sensitive_files: list[Path] = [project_root / ".env"]
    if keys_dir.exists():
        sensitive_files.extend(keys_dir.glob("*.key"))
    if backups_dir.exists():
        sensitive_files.extend(backups_dir.glob("*.enc"))

    for file_path in sensitive_files:
        _chmod_file_0600(file_path, status_report)
    return status_report
