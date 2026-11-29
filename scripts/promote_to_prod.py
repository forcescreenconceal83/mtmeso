# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import argparse
import ast
from datetime import datetime
import hashlib
import io
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import tokenize
import zipfile
from zoneinfo import ZoneInfo

BRT = ZoneInfo("America/Sao_Paulo")

DEFAULT_PROD_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HOMOLOG_ROOT = DEFAULT_PROD_ROOT.parent / "cortex-ia-homolog"

ALLOWED_SHARED_DIRS: frozenset[str] = frozenset(
    {
        "bi",
        "config",
        "domain",
        "security",
        "observability",
        "notifications",
        "powerbi",
        "quant",
        "engine",
        "storage",
        "market",
        "wallets",
        "web",
        "scripts",
        "tests",
    }
)

ALLOWED_SHARED_FILES: frozenset[str] = frozenset(
    {
        "requirements.txt",
    }
)

FORBIDDEN_EXACT_REL_PATHS: frozenset[str] = frozenset(
    {
        ".env",
        "config/env_profile.py",
        "wallets/capital_service.py",
        "storage/capital_repo.py",
        "market/providers/mt5_prov.py",
        "web/routers/capital_routes.py",
    }
)

FORBIDDEN_TOP_DIRS: frozenset[str] = frozenset(
    {
        "brokers",
        "infra",
        "backtest",
        "mobile",
        "mobile_charts",
        "data",
        "backups",
        "logs",
        "releases",
        "GIT",
        ".git",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
    }
)

BACKUP_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        "GIT",
        ".git",
        "backups",
        "logs",
        "releases",
        "mobile_charts",
        "keystore",
        ".gradle",
        ".kotlin",
        "build",
    }
)

BACKUP_SKIP_SUFFIXES: frozenset[str] = frozenset(
    {
        ".apk",
        ".aab",
        ".jks",
        ".keystore",
    }
)

C_STYLE_COMMENT_SUFFIXES: frozenset[str] = frozenset(
    {
        ".js",
        ".css",
        ".mq5",
        ".kt",
        ".kts",
        ".pq",
    }
)


def is_promotable_rel_path(rel_posix: str) -> bool:
    clean = rel_posix.strip().lstrip("/").replace("\\", "/")
    if not clean:
        return False
    parts = clean.split("/")
    if any(p in ("__pycache__", ".pytest_cache", ".git", ".venv") for p in parts):
        return False
    if clean.endswith(
        (
            ".pyc",
            ".pyo",
            ".pyd",
            ".db",
            ".db-wal",
            ".db-shm",
            ".sqlite",
            ".sqlite3",
            ".enc",
            ".key",
            ".apk",
            ".aab",
            ".jks",
            ".keystore",
        )
    ):
        return False
    if parts[0].startswith(".env"):
        return False
    if parts[0] in FORBIDDEN_TOP_DIRS:
        return False
    if clean in FORBIDDEN_EXACT_REL_PATHS:
        return False
    if len(parts) == 1:
        return clean in ALLOWED_SHARED_FILES
    return parts[0] in ALLOWED_SHARED_DIRS


def _scan_c_style_comments(text: str, display_rel: str, is_css: bool = False) -> list[str]:
    i = 0
    n = len(text)
    line_no = 1
    quote_kind: str | None = None

    while i < n:
        ch = text[i]
        if ch == "\n":
            line_no += 1
            if quote_kind in ('"', "'"):
                quote_kind = None
            i += 1
            continue

        if quote_kind is not None:
            if quote_kind == '"""':
                if text.startswith('"""', i):
                    quote_kind = None
                    i += 3
                    continue
                i += 1
                continue
            if ch == "\\":
                if i + 1 < n and text[i + 1] == "\n":
                    line_no += 1
                i += 2
                continue
            if ch == quote_kind:
                quote_kind = None
            i += 1
            continue

        if not is_css and text.startswith('"""', i):
            quote_kind = '"""'
            i += 3
            continue
        if ch in ('"', "'", "`"):
            quote_kind = ch
            i += 1
            continue
        if text.startswith("/*", i):
            return [f"{display_rel}:{line_no} contem comentario '/*' proibido"]
        if text.startswith("//", i):
            if is_css and i > 0 and text[i - 1] == ":":
                i += 2
                continue
            return [f"{display_rel}:{line_no} contem comentario '//' proibido"]
        i += 1

    return []


def verify_zero_comments(file_path: Path, display_rel: str) -> list[str]:
    issues: list[str] = []
    suf = file_path.suffix.lower()
    text = file_path.read_text(encoding="utf-8")
    if suf == ".py":
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                issues.append(f"{display_rel}:{tok.start[0]} contem comentario '#' proibido")
                break
        tree = ast.parse(text, filename=display_rel)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if ast.get_docstring(node, clean=False) is not None:
                    lineno = getattr(node, "lineno", 1)
                    issues.append(f"{display_rel}:{lineno} contem docstring proibida")
                    break
    elif suf in (".html", ".xml") and "<!--" in text:
        issues.append(f"{display_rel} contem comentario HTML/XML proibido")
    elif suf in C_STYLE_COMMENT_SUFFIXES:
        issues.extend(_scan_c_style_comments(text, display_rel, is_css=(suf == ".css")))
    elif suf == ".dax":
        if "/*" in text:
            issues.append(f"{display_rel} contem comentario DAX '/*' proibido")
        else:
            for idx, ln in enumerate(text.splitlines(), start=1):
                if ln.lstrip().startswith("--") or ln.lstrip().startswith("//"):
                    issues.append(f"{display_rel}:{idx} contem comentario DAX proibido")
                    break
    elif file_path.name == "requirements.txt":
        for idx, ln in enumerate(text.splitlines(), start=1):
            if ln.lstrip().startswith("#"):
                issues.append(f"{display_rel}:{idx} contem comentario '#' proibido")
                break
    return issues


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _extract_prod_version(prod_root: Path) -> str:
    settings_path = prod_root / "config" / "settings.py"
    if not settings_path.exists():
        return "0.3.0"
    try:
        tree = ast.parse(settings_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Attribute):
                if node.target.attr == "VERSION" and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    return node.value.value
    except Exception:
        pass
    return "0.3.0"


def _write_sqlite_consistent_to_zip(zf: zipfile.ZipFile, db_file: Path, arcname: str) -> None:
    tmp_dir = db_file.parent
    fd, tmp_db_str = tempfile.mkstemp(prefix=".tmp_promo_", suffix=".db", dir=str(tmp_dir))
    os.close(fd)
    tmp_db = Path(tmp_db_str)
    try:
        src_conn = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True, timeout=10.0)
        dst_conn = sqlite3.connect(str(tmp_db), timeout=10.0)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()
        zf.write(tmp_db, arcname=arcname)
    except Exception:
        zf.write(db_file, arcname=arcname)
    finally:
        tmp_db.unlink(missing_ok=True)


def create_prod_backup_zip(prod_root: Path) -> Path:
    backups_dir = prod_root / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    version = _extract_prod_version(prod_root)
    stamp = datetime.now(tz=BRT).strftime("%Y-%m-%d_%H%M%S")
    zip_path = backups_dir / f"backup_v{version}_pre_promotion_{stamp}.zip"
    with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in prod_root.rglob("*"):
            if not item.is_file():
                continue
            rel = item.relative_to(prod_root)
            if any(p in BACKUP_SKIP_DIRS for p in rel.parts):
                continue
            if item.name.startswith(".tmp_promo_"):
                continue
            if item.name.endswith(("-wal", "-shm")):
                continue
            if item.suffix.lower() in BACKUP_SKIP_SUFFIXES:
                continue
            arcname = rel.as_posix()
            if item.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
                _write_sqlite_consistent_to_zip(zf, item, arcname)
            else:
                zf.write(item, arcname=arcname)
    try:
        os.chmod(zip_path, 0o600)
    except OSError:
        pass
    return zip_path


def collect_promotion_candidates(
    source_root: Path,
    target_root: Path,
) -> tuple[list[str], list[str], list[str]]:
    changed_or_new: list[str] = []
    orphans_in_target: list[str] = []
    violations: list[str] = []
    source_promotable_set: set[str] = set()
    checked_suffixes = {".py", ".html", ".xml", ".dax"} | set(C_STYLE_COMMENT_SUFFIXES)

    for src_file in sorted(source_root.rglob("*")):
        if not src_file.is_file():
            continue
        rel_posix = src_file.relative_to(source_root).as_posix()
        if not is_promotable_rel_path(rel_posix):
            continue
        if rel_posix in FORBIDDEN_EXACT_REL_PATHS or rel_posix.split("/")[0] in FORBIDDEN_TOP_DIRS:
            violations.append(f"Caminho bloqueado detectado: {rel_posix}")
            continue
        source_promotable_set.add(rel_posix)
        if src_file.suffix.lower() in checked_suffixes or src_file.name == "requirements.txt":
            violations.extend(verify_zero_comments(src_file, rel_posix))
        dst_file = target_root / rel_posix
        if not dst_file.exists() or _sha256_file(src_file) != _sha256_file(dst_file):
            changed_or_new.append(rel_posix)

    for dst_existing in sorted(target_root.rglob("*")):
        if not dst_existing.is_file():
            continue
        rel_dst = dst_existing.relative_to(target_root).as_posix()
        if not is_promotable_rel_path(rel_dst):
            continue
        if rel_dst not in source_promotable_set:
            orphans_in_target.append(rel_dst)

    return changed_or_new, orphans_in_target, violations


def run_promotion(
    source_root: Path,
    target_root: Path,
    confirm_authorized: bool,
    dry_run: bool = False,
) -> int:
    if not confirm_authorized:
        sys.stderr.write(
            "BLOQUEADO PELA RULE[user_global] Seção 5 (Proteção Estrita de Produção vs. Homologação):\n"
            "A promoção de arquivos da Homologação para a Produção jamais pode ser executada sem "
            "autorização explícita do usuário ('aplique a homologação na produção').\n"
            "Quando expressamente autorizado pelo usuário, execute com a flag "
            "--confirm-authorized-promotion (e opcionalmente --dry-run).\n"
        )
        return 2

    if not source_root.exists() or not source_root.is_dir():
        sys.stderr.write(f"Diretório de Homologação não encontrado: {source_root}\n")
        return 1
    if not target_root.exists() or not target_root.is_dir():
        sys.stderr.write(f"Diretório de Produção não encontrado: {target_root}\n")
        return 1
    if source_root.resolve() == target_root.resolve():
        sys.stderr.write("Origem e destino não podem ser o mesmo diretório.\n")
        return 1

    candidates, orphans, violations = collect_promotion_candidates(source_root, target_root)
    if violations:
        sys.stderr.write("Falha no Gate Zero-Comments / Proteção de Escopo:\n")
        for v in violations:
            sys.stderr.write(f"  - {v}\n")
        return 1

    if not candidates and not orphans:
        sys.stdout.write("Nenhum arquivo compartilhado divergente entre Homologação e Produção.\n")
        return 0

    if dry_run:
        sys.stdout.write(
            f"[DRY-RUN] {len(candidates)} arquivo(s) para atualizar, {len(orphans)} órfão(s) para remover:\n"
        )
        for rel in candidates:
            sys.stdout.write(f"  ~ {rel}\n")
        for rel_o in orphans:
            sys.stdout.write(f"  - {rel_o}\n")
        return 0

    backup_zip = create_prod_backup_zip(target_root)
    sys.stdout.write(f"Backup pré-promoção criado: {backup_zip}\n")

    for rel in candidates:
        if rel in FORBIDDEN_EXACT_REL_PATHS or rel.split("/")[0] in FORBIDDEN_TOP_DIRS:
            raise RuntimeError(f"Tentativa bloqueada de sobrescrever arquivo proibido: {rel}")
        src = source_root / rel
        dst = target_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        sys.stdout.write(f"  + Promovido: {rel}\n")

    for rel_o in orphans:
        if rel_o in FORBIDDEN_EXACT_REL_PATHS or rel_o.split("/")[0] in FORBIDDEN_TOP_DIRS:
            continue
        orphan_path = target_root / rel_o
        orphan_path.unlink(missing_ok=True)
        parent = orphan_path.parent
        while parent != target_root and parent.exists():
            try:
                if not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent
                else:
                    break
            except OSError:
                break
        sys.stdout.write(f"  - Órfão removido: {rel_o}\n")

    sys.stdout.write(
        f"Promoção concluída com sucesso ({len(candidates)} sincronizado(s), {len(orphans)} órfão(s) removido(s)).\n"
    )
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="promote_to_prod")
    parser.add_argument("--source", type=Path, default=DEFAULT_HOMOLOG_ROOT)
    parser.add_argument("--target", type=Path, default=DEFAULT_PROD_ROOT)
    parser.add_argument("--confirm-authorized-promotion", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    return run_promotion(
        source_root=args.source,
        target_root=args.target,
        confirm_authorized=bool(args.confirm_authorized_promotion),
        dry_run=bool(args.dry_run),
    )


if __name__ == "__main__":
    raise SystemExit(main())
