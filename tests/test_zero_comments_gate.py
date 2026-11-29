# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import ast
import io
from pathlib import Path
import re
import tokenize

PROJECT_ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS = {
    ".venv",
    "venv",
    "env",
    ".pytest_cache",
    "__pycache__",
    "GIT",
    ".git",
    "backups",
    "data",
    "logs",
    ".gradle",
    ".kotlin",
    "build",
    "wrapper",
    "releases",
    "keystore",
}

_JS_REGEX_KW = frozenset(
    {
        "return",
        "typeof",
        "instanceof",
        "in",
        "of",
        "void",
        "delete",
        "throw",
        "case",
        "new",
        "await",
        "yield",
    }
)

_SQL_HEAD_RE = re.compile(
    r"^\s*(?:SELECT|INSERT|UPDATE|DELETE|CREATE\s+(?:UNIQUE\s+)?(?:TABLE|INDEX)|ALTER\s+TABLE|DROP\s+TABLE|PRAGMA|WITH)\b",
    re.IGNORECASE,
)


def _iter_project_files():
    for path in PROJECT_ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(PROJECT_ROOT).parts
        if any(p in SKIP_DIRS for p in rel_parts):
            continue
        yield path


def _has_c_style_comments(
    source: str,
    is_mql5: bool = False,
    allow_single_quote: bool = True,
    is_js: bool = False,
) -> str | None:
    n = len(source)
    i = 0
    in_single = False
    in_double = False
    in_template = False
    in_regex = False
    in_regex_class = False
    line_num = 1
    last_sig_char = ""
    last_word = ""

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if (i + 1) < n else ""
        if ch == "\n":
            line_num += 1
            in_regex = False
            in_regex_class = False
            i += 1
            continue

        if in_single:
            if ch == "\\":
                i += 2
                continue
            if ch == "'":
                in_single = False
                last_sig_char = "'"
                last_word = ""
            i += 1
            continue

        if in_double:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_double = False
                last_sig_char = '"'
                last_word = ""
            i += 1
            continue

        if in_template:
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                in_template = False
                last_sig_char = "`"
                last_word = ""
            i += 1
            continue

        if in_regex:
            if ch == "\\":
                i += 2
                continue
            if ch == "[":
                in_regex_class = True
            elif ch == "]" and in_regex_class:
                in_regex_class = False
            elif ch == "/" and not in_regex_class:
                in_regex = False
                last_sig_char = "/"
                last_word = ""
            i += 1
            continue

        if allow_single_quote and ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if not is_mql5 and ch == "`":
            in_template = True
            i += 1
            continue

        if ch == "/" and nxt == "/":
            return f"line {line_num}: '//' comment found"
        if ch == "/" and nxt == "*":
            return f"line {line_num}: '/* */' block comment found"

        if is_js and ch == "/":
            allows_rx = (
                not last_sig_char
                or last_sig_char in ("(", ",", "=", ":", "[", "!", "&", "|", "?", "{", "}", ";", "+", "-", "~", "^", "%", "<", ">")
                or last_word in _JS_REGEX_KW
            )
            if allows_rx:
                in_regex = True
                in_regex_class = False
                i += 1
                continue

        if ch.isalnum() or ch in ("_", "$"):
            last_word += ch
            last_sig_char = ch
        elif not ch.isspace():
            last_sig_char = ch
            last_word = ""
        i += 1
    return None


def _has_sql_comments(sql_text: str) -> str | None:
    n = len(sql_text)
    i = 0
    in_sq = False
    in_dq = False
    while i < n:
        ch = sql_text[i]
        nxt = sql_text[i + 1] if (i + 1) < n else ""
        if in_sq:
            if ch == "'" and nxt == "'":
                i += 2
                continue
            if ch == "'":
                in_sq = False
            i += 1
            continue
        if in_dq:
            if ch == '"':
                in_dq = False
            i += 1
            continue
        if ch == "'":
            in_sq = True
            i += 1
            continue
        if ch == '"':
            in_dq = True
            i += 1
            continue
        if ch == "-" and nxt == "-":
            return "SQL '--' comment found"
        if ch == "/" and nxt == "*":
            return "SQL '/* */' block comment found"
        i += 1
    return None


def _has_unquoted_hash_comment(line: str, is_shell: bool = False) -> bool:
    in_sq = False
    in_dq = False
    brace_depth = 0
    n = len(line)
    i = 0
    while i < n:
        ch = line[i]
        prev = line[i - 1] if i > 0 else ""
        nxt = line[i + 1] if (i + 1) < n else ""
        if in_sq:
            if ch == "'":
                in_sq = False
            i += 1
            continue
        if in_dq:
            if ch == "\\":
                i += 2
                continue
            if is_shell and ch == "$" and nxt == "{":
                brace_depth += 1
                i += 2
                continue
            if brace_depth > 0 and ch == "}":
                brace_depth -= 1
                i += 1
                continue
            if ch == '"':
                in_dq = False
            i += 1
            continue
        if ch == "\\" and is_shell:
            i += 2
            continue
        if ch == "'":
            in_sq = True
            i += 1
            continue
        if ch == '"':
            in_dq = True
            i += 1
            continue
        if is_shell and ch == "$" and nxt == "{":
            brace_depth += 1
            i += 2
            continue
        if brace_depth > 0 and ch == "}":
            brace_depth = max(0, brace_depth - 1)
            i += 1
            continue
        if brace_depth == 0 and ch == "#":
            if is_shell and prev == "$":
                i += 1
                continue
            if i == 0 or prev in (" ", "\t"):
                return True
        i += 1
    return False


def test_zero_python_comments_and_docstrings():
    violations: list[str] = []
    for path in _iter_project_files():
        if path.suffix != ".py":
            continue
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                violations.append(f"{rel}:{tok.start[0]} -> Python '#' comment")
                break
        tree = ast.parse(text, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if ast.get_docstring(node, clean=False) is not None:
                    lineno = getattr(node, "lineno", 1)
                    violations.append(f"{rel}:{lineno} -> Python docstring found")
                    break
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if _SQL_HEAD_RE.match(node.value):
                    sql_err = _has_sql_comments(node.value)
                    if sql_err is not None:
                        lineno = getattr(node, "lineno", 1)
                        violations.append(f"{rel}:{lineno} -> {sql_err}")
                        break
    assert not violations, "Violations in Python Zero-Comments Gate:\n" + "\n".join(violations)


def test_zero_web_mql5_kotlin_and_config_comments():
    violations: list[str] = []
    hash_config_names = {
        "Dockerfile",
        "docker-compose.yml",
        "requirements.txt",
        ".env",
        ".env.example",
        "pytest.ini",
        ".gitignore",
        ".dockerignore",
        "gradle.properties",
        "libs.versions.toml",
    }
    hash_config_suffixes = {
        ".yml",
        ".yaml",
        ".toml",
        ".ini",
        ".cfg",
        ".properties",
        ".service",
        ".pro",
    }

    for path in _iter_project_files():
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        suf = path.suffix.lower()
        if suf in (".js", ".css", ".kt", ".kts", ".mq5"):
            text = path.read_text(encoding="utf-8")
            err = _has_c_style_comments(
                text,
                is_mql5=(suf == ".mq5"),
                is_js=(suf == ".js"),
            )
            if err:
                violations.append(f"{rel} -> {err}")
        elif suf == ".pq":
            text = path.read_text(encoding="utf-8")
            err = _has_c_style_comments(text, is_mql5=True, allow_single_quote=False)
            if err:
                violations.append(f"{rel} -> {err}")
        elif suf == ".dax":
            text = path.read_text(encoding="utf-8")
            err = _has_c_style_comments(text, is_mql5=True, allow_single_quote=True)
            if err:
                violations.append(f"{rel} -> {err}")
            for idx, ln in enumerate(text.splitlines(), start=1):
                if ln.lstrip().startswith("--"):
                    violations.append(f"{rel}:line {idx}: '--' DAX comment found")
                    break
        elif suf in (".html", ".xml"):
            text = path.read_text(encoding="utf-8")
            if "<!--" in text:
                violations.append(f"{rel} -> HTML/XML '<!--' comment found")
        elif suf == ".sh" or path.name == "gradlew":
            lines = path.read_text(encoding="utf-8").splitlines()
            for idx, ln in enumerate(lines, start=1):
                stripped = ln.strip()
                if idx == 1 and stripped.startswith("#!"):
                    continue
                if _has_unquoted_hash_comment(ln, is_shell=True):
                    violations.append(f"{rel}:{idx} -> shell '#' comment found")
                    break
        elif suf in (".bat", ".cmd"):
            lines = path.read_text(encoding="utf-8").splitlines()
            for idx, ln in enumerate(lines, start=1):
                cleaned = ln.lstrip()
                if cleaned.startswith("::"):
                    violations.append(f"{rel}:{idx} -> batch '::' comment found")
                    break
                no_at = cleaned[1:].lstrip() if cleaned.startswith("@") else cleaned
                low = no_at.lower()
                if low == "rem" or low.startswith("rem ") or low.startswith("rem\t"):
                    violations.append(f"{rel}:{idx} -> batch 'rem' comment found")
                    break
        elif suf in hash_config_suffixes or path.name in hash_config_names:
            lines = path.read_text(encoding="utf-8").splitlines()
            for idx, ln in enumerate(lines, start=1):
                if _has_unquoted_hash_comment(ln, is_shell=False):
                    violations.append(f"{rel}:{idx} -> config '#' comment found")
                    break
    assert not violations, "Violations in Multi-Language Zero-Comments Gate:\n" + "\n".join(violations)
