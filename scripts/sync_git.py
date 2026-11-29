# free signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import argparse
import ast
import hashlib
import io
from pathlib import Path
import re
import shutil
import sys
import tokenize

DEFAULT_SOURCE_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_GIT_WORKTREE = DEFAULT_SOURCE_ROOT / "GIT"

EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "GIT",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        "backups",
        "logs",
        "data",
        ".gradle",
        ".kotlin",
        "build",
        "keystore",
        "releases",
        "mobile_charts",
    }
)

EXCLUDED_SUFFIXES: frozenset[str] = frozenset(
    {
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
        ".pem",
        ".jks",
        ".keystore",
        ".apk",
        ".aab",
        ".zip",
        ".gz",
        ".tar",
        ".ex5",
        ".log",
    }
)

EXCLUDED_EXACT_NAMES: frozenset[str] = frozenset(
    {
        ".env",
        "local.properties",
        "keystore.properties",
        "Thumbs.db",
        ".DS_Store",
    }
)

ALLOWED_SERVERS_DAT_REL = "infra/docker/servers.dat"

TEXT_SCAN_SUFFIXES: frozenset[str] = frozenset(
    {
        ".py",
        ".md",
        ".txt",
        ".json",
        ".toml",
        ".ini",
        ".cfg",
        ".properties",
        ".yml",
        ".yaml",
        ".sh",
        ".bat",
        ".cmd",
        ".ps1",
        ".service",
        ".html",
        ".css",
        ".js",
        ".kt",
        ".kts",
        ".xml",
        ".pro",
        ".mq5",
        ".pq",
        ".dax",
        ".pbids",
        ".example",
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

_OCT_1 = str(41 * 2)
_OCT_2 = str(56 * 2)
_VPS_IP_GATE_RE = re.compile(r"\b" + _OCT_1 + r"\." + _OCT_2 + r"\.\d{1,3}\.\d{1,3}\b")

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Telegram Bot Token", re.compile(r"\b(?:bot)?\d{7,12}:AA[A-Za-z0-9_-]{30,}\b")),
    ("Google/Gemini API Key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("Google AQ Key", re.compile(r"\bAQ\.Ab8[0-9A-Za-z_-]{8,}\b")),
    ("Private Key PEM", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("GitHub Token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{30,}\b")),
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Cortex BI Bearer Token", re.compile(r"\bctx_bi_[A-Za-z0-9_-]{32,}\b")),
    ("Cortex Mobile Bearer Token", re.compile(r"\bctx_mob_[A-Za-z0-9_-]{32,}\b")),
)


def should_include_path(rel_path: Path) -> bool:
    parts = rel_path.parts
    if not parts:
        return False
    if any(p in EXCLUDED_DIRS for p in parts):
        return False
    name = rel_path.name
    rel_posix = rel_path.as_posix()
    if name == "servers.dat" and rel_posix != ALLOWED_SERVERS_DAT_REL:
        return False
    if name in EXCLUDED_EXACT_NAMES:
        return False
    if name.startswith(".env") and name != ".env.example":
        return False
    lower_name = name.lower()
    if any(lower_name.endswith(suf) for suf in EXCLUDED_SUFFIXES):
        return False
    return True


def scan_text_for_secrets_and_ip(text: str, display_rel: str) -> list[str]:
    findings: list[str] = []
    ip_match = _VPS_IP_GATE_RE.search(text)
    if ip_match is not None:
        line_no = text.count("\n", 0, ip_match.start()) + 1
        findings.append(f"{display_rel}:{line_no} bloqueado pelo Zero-VPS-IP Gate")
    for label, pattern in _SECRET_PATTERNS:
        m = pattern.search(text)
        if m is not None:
            line_no = text.count("\n", 0, m.start()) + 1
            findings.append(f"{display_rel}:{line_no} bloqueado pelo Zero-Secrets Gate ({label})")
    return findings


def scan_c_style_zero_comments(text: str, display_rel: str, is_css: bool = False) -> list[str]:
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
            return [f"{display_rel}:{line_no} bloqueado pelo Zero-Comments Gate ('/*')"]
        if text.startswith("//", i):
            if is_css and i > 0 and text[i - 1] == ":":
                i += 2
                continue
            return [f"{display_rel}:{line_no} bloqueado pelo Zero-Comments Gate ('//')"]
        i += 1

    return []


def scan_python_zero_comments(text: str, display_rel: str) -> list[str]:
    findings: list[str] = []
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT:
            findings.append(f"{display_rel}:{tok.start[0]} bloqueado pelo Zero-Comments Gate ('#')")
            break
    tree = ast.parse(text, filename=display_rel)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if ast.get_docstring(node, clean=False) is not None:
                lineno = getattr(node, "lineno", 1)
                findings.append(f"{display_rel}:{lineno} bloqueado pelo Zero-Comments Gate (docstring)")
                break
    return findings


def scan_non_python_zero_comments(path: Path, text: str, display_rel: str) -> list[str]:
    findings: list[str] = []
    suf = path.suffix.lower()
    if suf in (".html", ".xml") and "<!--" in text:
        findings.append(f"{display_rel} bloqueado pelo Zero-Comments Gate ('<!--')")
    elif suf in C_STYLE_COMMENT_SUFFIXES:
        findings.extend(scan_c_style_zero_comments(text, display_rel, is_css=(suf == ".css")))
    elif suf in (".bat", ".cmd"):
        for idx, ln in enumerate(text.splitlines(), start=1):
            cleaned = ln.lstrip()
            no_at = cleaned[1:].lstrip() if cleaned.startswith("@") else cleaned
            low = no_at.lower()
            if cleaned.startswith("::") or low == "rem" or low.startswith("rem ") or low.startswith("rem\t"):
                findings.append(f"{display_rel}:{idx} bloqueado pelo Zero-Comments Gate ('rem/::')")
                break
    elif suf == ".sh" or path.name == "gradlew":
        for idx, ln in enumerate(text.splitlines(), start=1):
            stripped = ln.strip()
            if idx == 1 and stripped.startswith("#!"):
                continue
            if stripped.startswith("#"):
                findings.append(f"{display_rel}:{idx} bloqueado pelo Zero-Comments Gate ('#')")
                break
    elif suf in (".yml", ".yaml", ".toml", ".ini", ".cfg", ".properties", ".service", ".pro") or path.name in (
        "Dockerfile",
        ".gitignore",
        ".dockerignore",
        ".env.example",
        "requirements.txt",
        "pytest.ini",
    ):
        for idx, ln in enumerate(text.splitlines(), start=1):
            if ln.lstrip().startswith("#"):
                findings.append(f"{display_rel}:{idx} bloqueado pelo Zero-Comments Gate ('#')")
                break
    elif suf == ".dax":
        if "/*" in text:
            findings.append(f"{display_rel} bloqueado pelo Zero-Comments Gate ('/*')")
        else:
            for idx, ln in enumerate(text.splitlines(), start=1):
                if ln.lstrip().startswith("--") or ln.lstrip().startswith("//"):
                    findings.append(f"{display_rel}:{idx} bloqueado pelo Zero-Comments Gate (DAX)")
                    break
    return findings


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_scannable_text_file(path: Path) -> bool:
    if path.suffix.lower() in TEXT_SCAN_SUFFIXES:
        return True
    return path.name in (
        "Dockerfile",
        "gradlew",
        ".gitignore",
        ".dockerignore",
        ".env.example",
        "LICENSE",
    )


def _remove_empty_dirs(git_dir: Path) -> int:
    if not git_dir.exists():
        return 0
    removed = 0
    dirs = sorted(
        (d for d in git_dir.rglob("*") if d.is_dir()),
        key=lambda p: len(p.parts),
        reverse=True,
    )
    for d in dirs:
        rel_parts = d.relative_to(git_dir).parts
        if ".git" in rel_parts:
            continue
        try:
            if not any(d.iterdir()):
                d.rmdir()
                removed += 1
        except OSError:
            continue
    return removed


def sync_to_git_worktree(
    source_root: Path,
    git_dir: Path,
    dry_run: bool = False,
    prune: bool = True,
) -> int:
    if not source_root.exists():
        sys.stderr.write(f"Diretório fonte inexistente: {source_root}\n")
        return 1

    included_files: list[Path] = []
    gate_violations: list[str] = []

    for item in sorted(source_root.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(source_root)
        if not should_include_path(rel):
            continue
        rel_posix = rel.as_posix()
        if _is_scannable_text_file(item):
            try:
                content = item.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                content = item.read_text(encoding="utf-8", errors="ignore")
            gate_violations.extend(scan_text_for_secrets_and_ip(content, rel_posix))
            if item.suffix.lower() == ".py":
                gate_violations.extend(scan_python_zero_comments(content, rel_posix))
            else:
                gate_violations.extend(scan_non_python_zero_comments(item, content, rel_posix))
        included_files.append(rel)

    if gate_violations:
        sys.stderr.write("Sincronização GIT abortada pelos Gates de Segurança/Qualidade:\n")
        for err in gate_violations:
            sys.stderr.write(f"  [BLOQUEIO] {err}\n")
        return 1

    expected_set = {r.as_posix() for r in included_files}
    to_copy: list[Path] = []
    for rel in included_files:
        dst = git_dir / rel
        src = source_root / rel
        if not dst.exists() or _sha256(src) != _sha256(dst):
            to_copy.append(rel)

    to_remove: list[Path] = []
    if prune and git_dir.exists():
        for existing in sorted(git_dir.rglob("*")):
            if not existing.is_file():
                continue
            rel_existing = existing.relative_to(git_dir)
            if ".git" in rel_existing.parts:
                continue
            if rel_existing.name == ".gitattributes":
                continue
            if rel_existing.as_posix() not in expected_set:
                to_remove.append(rel_existing)

    if dry_run:
        sys.stdout.write(
            f"[DRY-RUN] Gates aprovados ({len(included_files)} arquivos auditados). "
            f"Atualizar: {len(to_copy)}, Remover obsoletos: {len(to_remove)}.\n"
        )
        return 0

    git_dir.mkdir(parents=True, exist_ok=True)
    for rel in to_copy:
        src = source_root / rel
        dst = git_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    for rel_rm in to_remove:
        target = git_dir / rel_rm
        target.unlink(missing_ok=True)

    if prune:
        _remove_empty_dirs(git_dir)

    sys.stdout.write(
        f"GIT worktree sincronizado com sucesso: {len(to_copy)} copiados, "
        f"{len(to_remove)} obsoletos removidos, 0 segredos/IPs/comentários.\n"
    )
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sync_git")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE_ROOT)
    parser.add_argument("--git-dir", type=Path, default=DEFAULT_GIT_WORKTREE)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-prune", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    return sync_to_git_worktree(
        source_root=args.source,
        git_dir=args.git_dir,
        dry_run=bool(args.dry_run),
        prune=not bool(args.no_prune),
    )


if __name__ == "__main__":
    raise SystemExit(main())
