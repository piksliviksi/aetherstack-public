#!/usr/bin/env python3
"""Deterministic, offline, pure-stdlib AST Synthetic Code & Code-Integrity Detector for The Kratt.

Free CLI tier ($0, no license required).
- Zero external dependencies (Python 3.11+ standard library only)
- 100% offline, deterministic sorted JSON output
- 17 high-signal rules (SYNTH-001..SYNTH-017)
- Reason-required suppression ledger (# kratt-ignore <RULE> reason: <why>)
- Fail-closed exit code 2 on syntax/parse/read errors
- Baseline filtering (--baseline / --write-baseline) & Snapshot -> Prove receipts (--snapshot / --prove)
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import sys
import io
import time
import tokenize
try:
    import tomllib
except ImportError:  # Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.1.0"

EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_INCOMPLETE = 2

SEVERITY_RANK = {"critical": 3, "high": 2, "medium": 1, "low": 0}

SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox",
    "dist", "build", "target", "vendor", "site-packages", ".next", "coverage", "htmlcov",
})

TEST_DIR_NAMES = frozenset({
    "test", "tests", "__tests__", "spec", "specs", "fixture", "fixtures",
    "mock", "mocks", "testdata", "examples", "example",
})

TEST_FILE_RE = re.compile(r"(^test_.*\.py$|.*_test\.(py|go)$|.*\.(test|spec)\.(js|jsx|ts|tsx|mjs|cjs)$|^conftest\.py$|^_.*fixture.*\.py$)")

SECURITY_FUNC_PREFIX_RE = re.compile(
    r"^(verify|validate|check|authorize|authenticate|is_valid|has_permission|enforce|evaluate|audit|assert_)",
    re.IGNORECASE,
)

SECURITY_INPUT_FUNC_RE = re.compile(
    r"^(verify|authenticate|check_signature|validate_token|verify_token|check_auth|validate_signature|verify_signature)",
    re.IGNORECASE,
)

SECURITY_PARAM_NAMES = frozenset({
    "token", "signature", "sig", "sig_bytes", "key", "secret", "password",
    "credential", "credentials", "payload", "license_file", "cert", "certificate",
    "jwt", "api_key", "auth_header", "digest", "mac", "hmac", "nonce",
})

SECURITY_ENV_BACKDOOR_NAMES = frozenset({
    "PYTEST_CURRENT_TEST",
    "UNITTEST_RUNNING",
    "SKIP_AUTH",
    "DISABLE_AUTH",
    "BYPASS_AUTH",
    "NO_AUTH",
    "SKIP_VERIFY",
    "DISABLE_VERIFY",
    "SKIP_LICENSE",
    "BYPASS_LICENSE",
    "ALLOW_INSECURE",
})

SECURITY_ENDPOINT_ENV_RE = re.compile(
    r"^(?:[A-Z0-9_]*_)?(LICENSE|AUTH|VERIFY|TRUST|SIGNING|JWKS|OIDC)(?:_[A-Z0-9_]+)?_(URL|ENDPOINT|HOST|BASE_URL|SERVER)$"
)

TRUST_ANCHOR_ENV_RE = re.compile(
    r"^(?:[A-Z0-9_]*_)?(PUBLIC_KEY|VERIFY_KEY|TRUST_KEY|SIGNING_PUB|PUBKEY|TRUST_ROOT)(?:_[A-Z0-9_]+)?$"
)

WILDCARD_REGEX_VALUES = frozenset({".*", ".+", "^.*$", "^.+$"})

IGNORE_DIRECTIVE_RE = re.compile(r"(?:#|//)\s*kratt-ignore(?:\s+(.*))?$", re.IGNORECASE)
IGNORE_VALID_RE = re.compile(r"^(?P<rule>SYNTH-\d{3})\s+reason:\s*(?P<reason>\S.*)$", re.IGNORECASE)

PACKAGE_IMPORT_ALIASES: dict[str, set[str]] = {
    "pyyaml": {"yaml"},
    "pillow": {"pil"},
    "scikit-learn": {"sklearn"},
    "beautifulsoup4": {"bs4"},
    "python-dateutil": {"dateutil"},
    "python-dotenv": {"dotenv"},
    "pyjwt": {"jwt"},
    "pycryptodome": {"crypto"},
    "pycryptodomex": {"cryptodome"},
    "pynacl": {"nacl"},
    "psycopg2-binary": {"psycopg2"},
    "mysqlclient": {"mysqldb"},
    "protobuf": {"google"},
    "grpcio": {"grpc"},
    "attrs": {"attr", "attrs"},
    "pydantic-settings": {"pydantic_settings"},
    "pytest-cov": {"pytest_cov"},
    "uvicorn": {"uvicorn"},
    "fastapi": {"fastapi"},
    "starlette": {"starlette"},
    "httpx": {"httpx"},
    "requests": {"requests"},
    "cryptography": {"cryptography"},
}


@dataclass(frozen=True)
class SyntheticFinding:
    rule_id: str
    severity: str  # critical | high | medium
    file: str
    line: int
    symbol: str
    message: str
    remediation: str
    snippet: str = ""

    def fingerprint(self) -> str:
        raw = f"{self.rule_id}|{self.file}|{self.symbol}|{self.snippet.strip()}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["fingerprint"] = self.fingerprint()
        return d


def _is_test_path(rel_path: Path) -> bool:
    parts = [p.lower() for p in rel_path.parts]
    if any(p in TEST_DIR_NAMES for p in parts[:-1]):
        return True
    return bool(TEST_FILE_RE.match(rel_path.name.lower()))


def _line_snippet(lines: list[str], lineno: int) -> str:
    if 1 <= lineno <= len(lines):
        return lines[lineno - 1].strip()[:160]
    return ""


def _strip_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        return body[1:]
    return body


def _is_pass_value(node: ast.expr | None) -> bool:
    if node is None:
        return False
    if isinstance(node, ast.Constant):
        if node.value is True:
            return True
        if isinstance(node.value, str) and node.value.upper() in {"PASS", "OK", "ALLOW", "ALLOWED", "VALID"}:
            return True
    if isinstance(node, ast.Tuple) and node.elts:
        first = node.elts[0]
        if isinstance(first, ast.Constant) and (
            first.value is True
            or (isinstance(first.value, str) and first.value.upper() in {"PASS", "OK", "ALLOW"})
        ):
            return True
    if isinstance(node, ast.Dict):
        for k, v in zip(node.keys, node.values):
            if isinstance(k, ast.Constant) and k.value in {"ok", "valid", "verified", "allowed", "pass", "status", "verdict"}:
                if isinstance(v, ast.Constant) and (
                    v.value is True or (isinstance(v.value, str) and v.value.upper() in {"PASS", "OK", "VALID"})
                ):
                    return True
    return False


def _is_unconditional_pass_return(node: ast.Return) -> bool:
    return _is_pass_value(node.value)


def _contains_branch_or_check(stmts: list[ast.stmt]) -> bool:
    for stmt in stmts:
        for child in ast.walk(stmt):
            if isinstance(child, (ast.If, ast.IfExp, ast.Assert, ast.Raise, ast.Compare, ast.BoolOp, ast.Try, ast.Match)):
                return True
    return False


def _is_abstract_or_protocol_class(cls_node: ast.ClassDef) -> bool:
    for base in cls_node.bases:
        if isinstance(base, ast.Name) and base.id in {"ABC", "Protocol"}:
            return True
        if isinstance(base, ast.Attribute) and base.attr in {"ABC", "Protocol"}:
            return True
    return False


def _is_abstract_or_overload(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in fn_node.decorator_list:
        if isinstance(dec, ast.Name) and dec.id in {"abstractmethod", "overload"}:
            return True
        if isinstance(dec, ast.Attribute) and dec.attr in {"abstractmethod", "overload"}:
            return True
    return False


def _call_name(node: ast.Call) -> str:
    fn = node.func
    if isinstance(fn, ast.Name):
        return fn.id
    if isinstance(fn, ast.Attribute):
        parts: list[str] = [fn.attr]
        cur: ast.expr = fn.value
        while isinstance(cur, ast.Attribute):
            parts.append(cur.attr)
            cur = cur.value
        if isinstance(cur, ast.Name):
            parts.append(cur.id)
        return ".".join(reversed(parts))
    return ""


def _extract_env_var_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call):
        cname = _call_name(node)
        if cname in {"os.getenv", "os.environ.get", "environ.get"} and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                return first.value
    elif isinstance(node, ast.Subscript):
        if isinstance(node.value, ast.Attribute) and node.value.attr == "environ":
            sl = node.slice
            if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
                return sl.value
        elif isinstance(node.value, ast.Name) and node.value.id == "environ":
            sl = node.slice
            if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
                return sl.value
    return None


def _is_logging_or_print_stmt(stmt: ast.stmt) -> bool:
    if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
        return False
    cname = _call_name(stmt.value).lower()
    return cname in {
        "print", "logging.info", "logging.debug", "logging.warning",
        "logger.info", "logger.debug", "logger.warning",
    } or cname.endswith((".info", ".debug", ".warning"))


def _is_placeholder_body(stmts: list[ast.stmt]) -> bool:
    if not stmts:
        return True
    if len(stmts) == 1:
        s = stmts[0]
        if isinstance(s, ast.Pass):
            return True
        if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis:
            return True
        if isinstance(s, ast.Raise):
            exc = s.exc
            if isinstance(exc, ast.Name) and exc.id == "NotImplementedError":
                return True
            if isinstance(exc, ast.Call) and _call_name(exc) == "NotImplementedError":
                return True
    if len(stmts) >= 2 and isinstance(stmts[-1], ast.Return) and isinstance(stmts[-1].value, ast.Constant):
        if all(_is_logging_or_print_stmt(s) for s in stmts[:-1]):
            return True
    return False


def _is_silent_except_body(body: list[ast.stmt]) -> bool:
    if not body:
        return True
    if len(body) == 1:
        s = body[0]
        if isinstance(s, ast.Pass):
            return True
        if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis:
            return True
    return False


def _is_dispatch_condition(test: ast.expr) -> bool:
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        if isinstance(test.ops[0], (ast.Eq, ast.In)):
            if isinstance(test.left, ast.Name) and test.left.id in {"check_key", "rule_id", "control_id", "check", "key"}:
                return True
    return False


def _collect_declared_packages(repo_path: Path) -> set[str]:
    """Collect declared third-party package/import names offline from repo manifests."""
    declared: set[str] = set()

    def _add_pkg(raw: str) -> None:
        m = re.match(r"^\s*([A-Za-z0-9_.-]+)", raw)
        if not m:
            return
        norm = m.group(1).lower().replace("_", "-")
        declared.add(norm)
        declared.add(norm.replace("-", "_"))
        for alias in PACKAGE_IMPORT_ALIASES.get(norm, set()):
            declared.add(alias.lower())

    pyproj = repo_path / "pyproject.toml"
    if pyproj.is_file():
        try:
            raw_toml = pyproj.read_text(encoding="utf-8")
            if tomllib is not None:
                data = tomllib.loads(raw_toml)
                proj = data.get("project") or {}
                for dep in proj.get("dependencies") or []:
                    if isinstance(dep, str):
                        _add_pkg(dep)
                for grp in (proj.get("optional-dependencies") or {}).values():
                    if isinstance(grp, list):
                        for dep in grp:
                            if isinstance(dep, str):
                                _add_pkg(dep)
                poetry_deps = ((data.get("tool") or {}).get("poetry") or {}).get("dependencies") or {}
                if isinstance(poetry_deps, dict):
                    for k in poetry_deps:
                        _add_pkg(str(k))
            else:
                # Minimal Python 3.10 stdlib fallback for pyproject.toml dependencies
                for m_dep in re.finditer(r'["\']([A-Za-z0-9_.-]+)(?:\s*(?:[<>!=~]=?|[\[;]).*?)?["\']', raw_toml):
                    _add_pkg(m_dep.group(1))
        except (OSError, ValueError):
            return declared

    for req_name in ("requirements.txt", "requirements-dev.txt", "requirements-test.txt"):
        req_file = repo_path / req_name
        if req_file.is_file():
            try:
                for line in req_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if not line or line.startswith(("#", "-")):
                        continue
                    _add_pkg(line)
            except OSError:
                continue

    return declared


def _collect_local_modules(repo_path: Path) -> set[str]:
    """Collect top-level local Python package/module names inside repo_path."""
    local_mods: set[str] = set()
    for root_candidate in (repo_path, repo_path / "src"):
        if not root_candidate.is_dir():
            continue
        for entry in root_candidate.iterdir():
            if entry.name.startswith(".") or entry.name in SKIP_DIRS:
                continue
            if entry.is_dir() and ((entry / "__init__.py").is_file() or any(entry.glob("*.py"))):
                local_mods.add(entry.name.lower())
            elif entry.is_file() and entry.suffix == ".py":
                local_mods.add(entry.stem.lower())
    return local_mods


def _parse_ignore_directives_python(
    source: str,
    lines: list[str],
    rel_str: str,
) -> tuple[dict[int, dict[str, Any]], list[SyntheticFinding]]:
    """Parse real Python COMMENT tokens only (never strings/docstrings) for kratt-ignore directives."""
    suppressions: dict[int, dict[str, Any]] = {}
    synth17_findings: list[SyntheticFinding] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type != tokenize.COMMENT:
                continue
            lineno = tok.start[0]
            m = IGNORE_DIRECTIVE_RE.search(tok.string)
            if not m:
                continue
            rest = (m.group(1) or "").strip()
            vm = IGNORE_VALID_RE.match(rest)
            if not vm or len(vm.group("reason").strip()) < 4:
                synth17_findings.append(
                    SyntheticFinding(
                        rule_id="SYNTH-017",
                        severity="high",
                        file=rel_str,
                        line=lineno,
                        symbol="kratt-ignore",
                        message="Inline suppression 'kratt-ignore' is missing a specific rule ID or mandatory 'reason: <text>' justification",
                        remediation="Use exact syntax 'kratt-ignore SYNTH-XXX reason: <concrete justification>' in a comment (wildcard or reasonless suppressions are rejected).",
                        snippet=_line_snippet(lines, lineno),
                    )
                )
                continue
            rule_id = vm.group("rule").upper()
            reason = vm.group("reason").strip()
            digest = hashlib.sha256(f"{rel_str}:{lineno}:{rule_id}:{reason}".encode("utf-8")).hexdigest()
            suppressions[lineno] = {
                "rule_id": rule_id,
                "file": rel_str,
                "line": lineno,
                "reason": reason,
                "sha256": digest,
            }
    except tokenize.TokenError:
        return suppressions, synth17_findings
    return suppressions, synth17_findings


def _parse_ignore_directives(
    lines: list[str],
    rel_str: str,
) -> tuple[dict[int, dict[str, Any]], list[SyntheticFinding]]:
    """Parse '# kratt-ignore <RULE> reason: <why>' lines.

    Valid suppressions are returned in a line-indexed map; malformed/reasonless suppressions
    emit SYNTH-017 findings immediately.
    """
    suppressions: dict[int, dict[str, Any]] = {}
    synth17_findings: list[SyntheticFinding] = []
    for lineno, line in enumerate(lines, start=1):
        m = IGNORE_DIRECTIVE_RE.search(line)
        if not m:
            continue
        rest = (m.group(1) or "").strip()
        vm = IGNORE_VALID_RE.match(rest)
        if not vm or len(vm.group("reason").strip()) < 4:
            synth17_findings.append(
                SyntheticFinding(
                    rule_id="SYNTH-017",
                    severity="high",
                    file=rel_str,
                    line=lineno,
                    symbol="kratt-ignore",
                    message="Inline suppression '# kratt-ignore' is missing a specific rule ID or mandatory 'reason: <text>' justification",
                    remediation="Use exact syntax '# kratt-ignore SYNTH-XXX reason: <concrete justification>' (wildcard or reasonless suppressions are rejected).",
                    snippet=line.strip()[:160],
                )
            )
            continue
        rule_id = vm.group("rule").upper()
        reason = vm.group("reason").strip()
        digest = hashlib.sha256(f"{rel_str}:{lineno}:{rule_id}:{reason}".encode("utf-8")).hexdigest()
        suppressions[lineno] = {
            "rule_id": rule_id,
            "file": rel_str,
            "line": lineno,
            "reason": reason,
            "sha256": digest,
        }
    return suppressions, synth17_findings


def _scan_python_file(
    path: Path,
    rel_path: Path,
    declared_pkgs: set[str],
    local_mods: set[str],
    has_manifest: bool,
) -> tuple[list[SyntheticFinding], list[dict[str, Any]], list[str], dict[str, Any] | None]:
    """Scan a single Python file via AST. Returns (findings, ledger_entries, defined_symbols, incomplete_error)."""
    rel_str = rel_path.as_posix()
    is_test = _is_test_path(rel_path)

    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        return [], [], [], {"file": rel_str, "reason": f"Unreadable file: {exc}"}

    try:
        tree = ast.parse(source, filename=rel_str)
    except SyntaxError as exc:
        return [], [], [], {"file": rel_str, "line": exc.lineno, "reason": f"Python SyntaxError: {exc.msg}"}

    lines = source.splitlines()
    suppressions, raw_findings = _parse_ignore_directives_python(source, lines, rel_str)
    defined_symbols: list[str] = []

    parent_map: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parent_map[child] = parent

    def _in_abstract_class(node: ast.AST) -> bool:
        cur = parent_map.get(node)
        while cur is not None:
            if isinstance(cur, ast.ClassDef) and _is_abstract_or_protocol_class(cur):
                return True
            cur = parent_map.get(cur)
        return False

    def _in_optional_import_guard(node: ast.AST) -> bool:
        cur = parent_map.get(node)
        while cur is not None:
            if isinstance(cur, ast.Try):
                for h in cur.handlers:
                    if h.type is None:
                        return True
                    if isinstance(h.type, ast.Name) and h.type.id in {"ImportError", "ModuleNotFoundError"}:
                        return True
            if isinstance(cur, ast.If):
                test = cur.test
                if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
                    return True
                if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
                    return True
            cur = parent_map.get(cur)
        return False

    stdlib_names = getattr(sys, "stdlib_module_names", frozenset())

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defined_symbols.append(node.name)
            if is_test or _is_abstract_or_overload(node) or _in_abstract_class(node):
                continue

            body = _strip_docstring(node.body)
            is_sec_fn = bool(SECURITY_FUNC_PREFIX_RE.match(node.name))

            # SYNTH-015: Placeholder security gate
            if is_sec_fn and _is_placeholder_body(body):
                raw_findings.append(
                    SyntheticFinding(
                        rule_id="SYNTH-015",
                        severity="critical",
                        file=rel_str,
                        line=node.lineno,
                        symbol=node.name,
                        message=f"Placeholder security gate in '{node.name}' (pass / ... / NotImplementedError / log-only constant return)",
                        remediation="Implement real deterministic verification logic or mark as @abstractmethod on an ABC/Protocol.",
                        snippet=_line_snippet(lines, node.lineno),
                    )
                )
            # SYNTH-001: Unconditional-pass security/validation function
            elif is_sec_fn and body and not _contains_branch_or_check(body):
                if len(body) == 1 and isinstance(body[0], ast.Return) and _is_unconditional_pass_return(body[0]):
                    raw_findings.append(
                        SyntheticFinding(
                            rule_id="SYNTH-001",
                            severity="critical",
                            file=rel_str,
                            line=node.lineno,
                            symbol=node.name,
                            message=f"Security/validation function '{node.name}' unconditionally returns PASS/True without checking any condition",
                            remediation="Evaluate real verification criteria and fail closed on invalid input.",
                            snippet=_line_snippet(lines, node.lineno),
                        )
                    )

            # SYNTH-013: Security function ignores its security input parameter
            if SECURITY_INPUT_FUNC_RE.match(node.name) and not _is_placeholder_body(body):
                all_args = [a.arg for a in (node.args.posonlyargs + node.args.args + node.args.kwonlyargs)]
                sec_params = [a for a in all_args if a.lower() in SECURITY_PARAM_NAMES and not a.startswith("_")]
                if sec_params:
                    loaded_names = {
                        n.id
                        for stmt in body
                        for n in ast.walk(stmt)
                        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                    }
                    for sp in sec_params:
                        if sp not in loaded_names:
                            raw_findings.append(
                                SyntheticFinding(
                                    rule_id="SYNTH-013",
                                    severity="critical",
                                    file=rel_str,
                                    line=node.lineno,
                                    symbol=node.name,
                                    message=f"Security function '{node.name}' never reads its security parameter '{sp}'",
                                    remediation=f"Use and validate '{sp}' cryptographically/deterministically inside '{node.name}'.",
                                    snippet=_line_snippet(lines, node.lineno),
                                )
                            )

            # SYNTH-002: Unconditional PASS branch inside evaluator/check dispatch function
            if "evaluate" in node.name.lower() or "check" in node.name.lower():
                for stmt in body:
                    if isinstance(stmt, ast.If) and _is_dispatch_condition(stmt.test):
                        if (
                            len(stmt.body) == 1
                            and isinstance(stmt.body[0], ast.Return)
                            and _is_unconditional_pass_return(stmt.body[0])
                        ):
                            raw_findings.append(
                                SyntheticFinding(
                                    rule_id="SYNTH-002",
                                    severity="critical",
                                    file=rel_str,
                                    line=stmt.lineno,
                                    symbol=node.name,
                                    message=f"Unconditional PASS return inside dispatch branch in '{node.name}' (rubber-stamped control)",
                                    remediation="Evaluate real scanner evidence and fail closed when evidence is missing or failing.",
                                    snippet=_line_snippet(lines, stmt.lineno),
                                )
                            )

        elif isinstance(node, ast.Try) and not is_test:
            # SYNTH-014: return inside finally
            if node.finalbody:
                for fstmt in node.finalbody:
                    for sub in ast.walk(fstmt):
                        if isinstance(sub, ast.Return):
                            raw_findings.append(
                                SyntheticFinding(
                                    rule_id="SYNTH-014",
                                    severity="high",
                                    file=rel_str,
                                    line=sub.lineno,
                                    symbol="finally",
                                    message="'return' inside 'finally' block silently swallows exceptions and overrides try/except results",
                                    remediation="Remove 'return' from the 'finally' block; return inside try/except or after the try statement.",
                                    snippet=_line_snippet(lines, sub.lineno),
                                )
                            )

            try_returns_pass = any(
                isinstance(s, ast.Return) and _is_pass_value(s.value)
                for st in node.body
                for s in ast.walk(st)
            )
            for handler in node.handlers:
                if handler.type is None and _is_silent_except_body(handler.body):
                    raw_findings.append(
                        SyntheticFinding(
                            rule_id="SYNTH-008",
                            severity="high",
                            file=rel_str,
                            line=handler.lineno,
                            symbol="except",
                            message="Bare silent 'except: pass' swallows all errors including security failures",
                            remediation="Catch specific exception types and fail closed or record an explicit error.",
                            snippet=_line_snippet(lines, handler.lineno),
                        )
                    )
                elif _is_silent_except_body(handler.body) and isinstance(handler.type, ast.Name) and handler.type.id in {"Exception", "BaseException"}:
                    raw_findings.append(
                        SyntheticFinding(
                            rule_id="SYNTH-008",
                            severity="high",
                            file=rel_str,
                            line=handler.lineno,
                            symbol="except Exception",
                            message="Silent 'except Exception: pass' swallows unexpected runtime and security failures",
                            remediation="Handle specific expected exceptions or propagate/fail closed.",
                            snippet=_line_snippet(lines, handler.lineno),
                        )
                    )

                if try_returns_pass:
                    for hstmt in handler.body:
                        for sub in ast.walk(hstmt):
                            if isinstance(sub, ast.Return) and _is_pass_value(sub.value):
                                raw_findings.append(
                                    SyntheticFinding(
                                        rule_id="SYNTH-012",
                                        severity="critical",
                                        file=rel_str,
                                        line=sub.lineno,
                                        symbol="except",
                                        message="Failure reported as success: 'except' handler returns PASS/True/ok just like the happy path",
                                        remediation="Return False/FAIL or re-raise on exception so errors fail closed.",
                                        snippet=_line_snippet(lines, sub.lineno),
                                    )
                                )

        elif isinstance(node, (ast.Call, ast.Subscript)) and not is_test:
            env_var = _extract_env_var_name(node)
            if env_var:
                if env_var in SECURITY_ENV_BACKDOOR_NAMES:
                    raw_findings.append(
                        SyntheticFinding(
                            rule_id="SYNTH-009",
                            severity="critical",
                            file=rel_str,
                            line=node.lineno,
                            symbol=env_var,
                            message=f"Production code reads test/bypass environment variable '{env_var}'",
                            remediation="Remove environment-variable bypasses from production code; use in-process monkeypatching in unit tests only.",
                            snippet=_line_snippet(lines, node.lineno),
                        )
                    )
                elif SECURITY_ENDPOINT_ENV_RE.match(env_var) or TRUST_ANCHOR_ENV_RE.match(env_var):
                    raw_findings.append(
                        SyntheticFinding(
                            rule_id="SYNTH-010",
                            severity="critical",
                            file=rel_str,
                            line=node.lineno,
                            symbol=env_var,
                            message=f"Security trust-anchor or auth/licensing endpoint overridden via env var '{env_var}'",
                            remediation="Hardcode production public keys and licensing/auth endpoints; pass explicit test parameters in-process.",
                            snippet=_line_snippet(lines, node.lineno),
                        )
                    )

            if isinstance(node, ast.Call):
                cname = _call_name(node)
                cname_low = cname.lower()

                for kw in node.keywords:
                    if kw.arg == "verify" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                        raw_findings.append(
                            SyntheticFinding(
                                rule_id="SYNTH-006",
                                severity="high",
                                file=rel_str,
                                line=node.lineno,
                                symbol=cname or "call",
                                message="TLS certificate verification disabled via verify=False",
                                remediation="Remove verify=False and use system/pinned CA certificates.",
                                snippet=_line_snippet(lines, node.lineno),
                            )
                        )
                    if kw.arg == "options" and isinstance(kw.value, ast.Dict):
                        for dk, dv in zip(kw.value.keys, kw.value.values):
                            if (
                                isinstance(dk, ast.Constant)
                                and dk.value == "verify_signature"
                                and isinstance(dv, ast.Constant)
                                and dv.value is False
                            ):
                                raw_findings.append(
                                    SyntheticFinding(
                                        rule_id="SYNTH-007",
                                        severity="critical",
                                        file=rel_str,
                                        line=node.lineno,
                                        symbol=cname or "jwt.decode",
                                        message="JWT signature verification explicitly disabled (verify_signature=False)",
                                        remediation="Verify JWT signatures against a trusted key and pinned algorithm list.",
                                        snippet=_line_snippet(lines, node.lineno),
                                    )
                                )
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        raw_findings.append(
                            SyntheticFinding(
                                rule_id="SYNTH-011",
                                severity="high",
                                file=rel_str,
                                line=node.lineno,
                                symbol=cname or "subprocess",
                                message="Subprocess invoked with shell=True (command injection risk)",
                                remediation="Pass an explicit argv list with shell=False.",
                                snippet=_line_snippet(lines, node.lineno),
                            )
                        )

                if "cors" in cname_low or any(kw.arg in {"allow_origins", "allow_credentials", "supports_credentials"} for kw in node.keywords):
                    has_star = False
                    has_creds = False
                    for kw in node.keywords:
                        if kw.arg in {"allow_origins", "origins"}:
                            if isinstance(kw.value, ast.Constant) and kw.value.value == "*":
                                has_star = True
                            elif isinstance(kw.value, (ast.List, ast.Tuple)):
                                if any(isinstance(e, ast.Constant) and e.value == "*" for e in kw.value.elts):
                                    has_star = True
                        if kw.arg in {"allow_credentials", "supports_credentials"}:
                            if isinstance(kw.value, ast.Constant) and kw.value.value is True:
                                has_creds = True
                    if has_star and has_creds:
                        raw_findings.append(
                            SyntheticFinding(
                                rule_id="SYNTH-004",
                                severity="high",
                                file=rel_str,
                                line=node.lineno,
                                symbol=cname,
                                message="Wildcard CORS origin ('*') combined with allow_credentials=True",
                                remediation="Pin explicit trusted origins when credentials are enabled.",
                                snippet=_line_snippet(lines, node.lineno),
                            )
                        )

                if cname in {"os.system", "eval", "exec", "pickle.loads", "pickle.load"}:
                    raw_findings.append(
                        SyntheticFinding(
                            rule_id="SYNTH-011",
                            severity="high",
                            file=rel_str,
                            line=node.lineno,
                            symbol=cname,
                            message=f"Unsafe dynamic execution or deserialization via '{cname}'",
                            remediation="Use safe structured parsers (json, ast.literal_eval, subprocess with argv list).",
                            snippet=_line_snippet(lines, node.lineno),
                        )
                    )
                elif cname == "yaml.load":
                    has_safe_loader = any(
                        kw.arg == "Loader"
                        and (
                            (isinstance(kw.value, ast.Name) and kw.value.id in {"SafeLoader", "CSafeLoader"})
                            or (isinstance(kw.value, ast.Attribute) and kw.value.attr in {"SafeLoader", "CSafeLoader"})
                        )
                        for kw in node.keywords
                    )
                    if not has_safe_loader:
                        raw_findings.append(
                            SyntheticFinding(
                                rule_id="SYNTH-011",
                                severity="high",
                                file=rel_str,
                                line=node.lineno,
                                symbol="yaml.load",
                                message="Unsafe yaml.load() without SafeLoader (arbitrary code execution risk)",
                                remediation="Use yaml.safe_load() or Loader=yaml.SafeLoader.",
                                snippet=_line_snippet(lines, node.lineno),
                            )
                        )

        elif isinstance(node, ast.Assign) and not is_test:
            for tgt in node.targets:
                if isinstance(tgt, ast.Attribute) and tgt.attr == "check_hostname":
                    if isinstance(node.value, ast.Constant) and node.value.value is False:
                        raw_findings.append(
                            SyntheticFinding(
                                rule_id="SYNTH-006",
                                severity="high",
                                file=rel_str,
                                line=node.lineno,
                                symbol="check_hostname",
                                message="TLS hostname verification disabled (check_hostname = False)",
                                remediation="Keep check_hostname = True on SSLContext.",
                                snippet=_line_snippet(lines, node.lineno),
                            )
                        )
                if isinstance(tgt, ast.Attribute) and tgt.attr == "verify_mode":
                    if isinstance(node.value, ast.Attribute) and node.value.attr == "CERT_NONE":
                        raw_findings.append(
                            SyntheticFinding(
                                rule_id="SYNTH-006",
                                severity="high",
                                file=rel_str,
                                line=node.lineno,
                                symbol="verify_mode",
                                message="TLS certificate verification disabled (verify_mode = ssl.CERT_NONE)",
                                remediation="Use ssl.CERT_REQUIRED on SSLContext.",
                                snippet=_line_snippet(lines, node.lineno),
                            )
                        )

        elif isinstance(node, (ast.List, ast.Tuple)) and not is_test:
            elts = node.elts
            for idx, el in enumerate(elts[:-1]):
                if isinstance(el, ast.Constant) and el.value in {
                    "--certificate-oidc-issuer-regexp",
                    "--certificate-identity-regexp",
                }:
                    nxt = elts[idx + 1]
                    if isinstance(nxt, ast.Constant) and isinstance(nxt.value, str) and nxt.value.strip() in WILDCARD_REGEX_VALUES:
                        raw_findings.append(
                            SyntheticFinding(
                                rule_id="SYNTH-003",
                                severity="critical",
                                file=rel_str,
                                line=el.lineno,
                                symbol="cosign",
                                message=f"Wildcard Cosign OIDC verification pattern ({el.value} {nxt.value!r}) accepts any signer",
                                remediation="Pin an exact OIDC issuer URL and repository-scoped identity regexp.",
                                snippet=_line_snippet(lines, el.lineno),
                            )
                        )

        elif isinstance(node, (ast.Import, ast.ImportFrom)) and not is_test and has_manifest:
            if _in_optional_import_guard(node):
                continue
            mod_names: list[str] = []
            if isinstance(node, ast.Import):
                for alias in node.names:
                    mod_names.append(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    mod_names.append(node.module.split(".")[0])

            for top in mod_names:
                low = top.lower()
                if (
                    top in stdlib_names
                    or low in local_mods
                    or low in declared_pkgs
                    or low.replace("_", "-") in declared_pkgs
                    or low in {"__future__", "pkg_resources", "setuptools"}
                ):
                    continue
                raw_findings.append(
                    SyntheticFinding(
                        rule_id="SYNTH-016",
                        severity="medium",
                        file=rel_str,
                        line=node.lineno,
                        symbol=top,
                        message=f"Undeclared third-party import '{top}' not found in Python stdlib, local modules, or pyproject.toml/requirements",
                        remediation=f"Declare '{top}' in pyproject.toml/requirements.txt or remove hallucinated/unused import.",
                        snippet=_line_snippet(lines, node.lineno),
                    )
                )

    if not is_test:
        for lineno, line in enumerate(lines, start=1):
            if "--certificate-oidc-issuer-regexp" in line or "--certificate-identity-regexp" in line:
                if re.search(r"""--certificate-(?:oidc-issuer|identity)-regexp[\s=]+["']?\.\*["']?""", line):
                    if not any(f.rule_id == "SYNTH-003" and f.line == lineno for f in raw_findings):
                        raw_findings.append(
                            SyntheticFinding(
                                rule_id="SYNTH-003",
                                severity="critical",
                                file=rel_str,
                                line=lineno,
                                symbol="cosign",
                                message="Wildcard Cosign OIDC regexp ('.*') embedded in verification command template",
                                remediation="Require explicit OIDC issuer and identity regexp.",
                                snippet=line.strip()[:160],
                            )
                        )

    final_findings: list[SyntheticFinding] = []
    used_ledger: list[dict[str, Any]] = []
    for f in raw_findings:
        sup = suppressions.get(f.line)
        if sup and sup["rule_id"] == f.rule_id and f.rule_id != "SYNTH-017":
            used_ledger.append(sup)
            continue
        final_findings.append(f)

    used_keys = {(s["file"], s["line"], s["rule_id"]) for s in used_ledger}
    for sup in suppressions.values():
        k = (sup["file"], sup["line"], sup["rule_id"])
        if k not in used_keys:
            used_ledger.append(sup)

    return final_findings, used_ledger, defined_symbols, None


def _scan_json_file(path: Path, rel_path: Path) -> tuple[list[SyntheticFinding], dict[str, Any] | None]:
    rel_str = rel_path.as_posix()
    if _is_test_path(rel_path):
        return [], None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [], {"file": rel_str, "reason": f"Invalid or unreadable JSON: {exc}"}

    findings: list[SyntheticFinding] = []
    if isinstance(data, dict):
        statements = data.get("Statement")
        if isinstance(statements, list):
            for st in statements:
                if isinstance(st, dict) and st.get("Effect") == "Allow":
                    if st.get("Action") == "*" and st.get("Resource") == "*":
                        findings.append(
                            SyntheticFinding(
                                rule_id="SYNTH-005",
                                severity="high",
                                file=rel_str,
                                line=1,
                                symbol="Statement",
                                message="Overly permissive wildcard policy (Effect=Allow, Action=*, Resource=*)",
                                remediation="Scope policy actions and resources to least privilege.",
                            )
                        )
    return findings, None


def _scan_shell_yaml_or_js(path: Path, rel_path: Path) -> tuple[list[SyntheticFinding], list[dict[str, Any]], dict[str, Any] | None]:
    rel_str = rel_path.as_posix()
    if _is_test_path(rel_path):
        return [], [], None
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError as exc:
        return [], [], {"file": rel_str, "reason": f"Unreadable file: {exc}"}

    suppressions, raw_findings = _parse_ignore_directives(lines, rel_str)
    ext = path.suffix.lower()

    for lineno, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "//")):
            continue
        if re.search(r"""--certificate-(?:oidc-issuer|identity)-regexp[\s=]+["']?\.\*["']?""", stripped):
            raw_findings.append(
                SyntheticFinding(
                    rule_id="SYNTH-003",
                    severity="critical",
                    file=rel_str,
                    line=lineno,
                    symbol="cosign",
                    message="Wildcard Cosign OIDC regexp ('.*') accepts any signer identity",
                    remediation="Pin an exact OIDC issuer and repository-scoped identity regexp.",
                    snippet=stripped[:160],
                )
            )
        if ext in {".sh", ".bash", ".yml", ".yaml"}:
            if re.search(r"\bcurl\b[^\n]*\s(?:-k|--insecure)\b", stripped):
                raw_findings.append(
                    SyntheticFinding(
                        rule_id="SYNTH-006",
                        severity="high",
                        file=rel_str,
                        line=lineno,
                        symbol="curl",
                        message="TLS verification disabled via curl -k / --insecure",
                        remediation="Remove -k / --insecure and validate TLS certificates.",
                        snippet=stripped[:160],
                    )
                )
        if ext in {".js", ".ts", ".mjs", ".cjs", ".go"}:
            if re.search(r"rejectUnauthorized\s*:\s*false|InsecureSkipVerify\s*:\s*true", stripped):
                raw_findings.append(
                    SyntheticFinding(
                        rule_id="SYNTH-006",
                        severity="high",
                        file=rel_str,
                        line=lineno,
                        symbol="tls",
                        message="TLS certificate verification disabled (rejectUnauthorized: false / InsecureSkipVerify: true)",
                        remediation="Enable TLS certificate verification in production.",
                        snippet=stripped[:160],
                    )
                )

    final_findings: list[SyntheticFinding] = []
    ledger: list[dict[str, Any]] = []
    for f in raw_findings:
        sup = suppressions.get(f.line)
        if sup and sup["rule_id"] == f.rule_id and f.rule_id != "SYNTH-017":
            ledger.append(sup)
            continue
        final_findings.append(f)
    return final_findings, ledger, None


def _load_baseline_fingerprints(baseline_path: Path) -> set[str]:
    data = json.loads(baseline_path.read_text(encoding="utf-8"))
    fps = data.get("fingerprints") or []
    return {str(x) for x in fps if str(x)}


def run_synthetic_check(
    repo_path: Path,
    artifacts_dir: Path | None = None,
    *,
    fail_on: str = "high",
    ci_mode: str = "hard",
    baseline_path: Path | None = None,
    write_baseline_path: Path | None = None,
    snapshot_path: Path | None = None,
    prove_snapshot_path: Path | None = None,
) -> dict[str, Any]:
    """Run deterministic offline Synthetic Code & Code-Integrity analysis across repo_path."""
    t0 = time.perf_counter()
    root = repo_path.resolve()
    if artifacts_dir is not None:
        artifacts_dir.mkdir(parents=True, exist_ok=True)

    declared_pkgs = _collect_declared_packages(root)
    local_mods = _collect_local_modules(root)
    has_manifest = any(
        (root / name).is_file()
        for name in ("pyproject.toml", "requirements.txt", "requirements-dev.txt")
    )

    all_findings: list[SyntheticFinding] = []
    suppression_ledger: list[dict[str, Any]] = []
    incomplete_files: list[dict[str, Any]] = []
    symbol_index: dict[str, list[str]] = {}
    files_scanned = 0

    if not root.exists():
        incomplete_files.append({"file": str(repo_path), "error": f"Path does not exist: {repo_path}"})
        file_entries: list[tuple[Path, Path]] = []
    elif root.is_file():
        file_entries = [(root, Path(root.name))]
    else:
        file_entries = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.endswith(".egg-info"))
            cur = Path(dirpath)
            for fname in sorted(filenames):
                fpath = cur / fname
                file_entries.append((fpath, fpath.relative_to(root)))

    for fpath, rel in file_entries:
        if True:
            fname = fpath.name
            ext = fpath.suffix.lower()

            if ext == ".py":
                files_scanned += 1
                ff, led, syms, inc = _scan_python_file(fpath, rel, declared_pkgs, local_mods, has_manifest)
                all_findings.extend(ff)
                suppression_ledger.extend(led)
                if syms:
                    symbol_index[rel.as_posix()] = sorted(set(syms))
                if inc is not None:
                    incomplete_files.append(inc)
            elif ext == ".json" and not fname.startswith("package-lock") and fpath.stat().st_size < 1_000_000:
                files_scanned += 1
                ff, inc = _scan_json_file(fpath, rel)
                all_findings.extend(ff)
                if inc is not None:
                    incomplete_files.append(inc)
            elif ext in {".sh", ".bash", ".yml", ".yaml", ".js", ".ts", ".mjs", ".cjs", ".go"}:
                files_scanned += 1
                ff, led, inc = _scan_shell_yaml_or_js(fpath, rel)
                all_findings.extend(ff)
                suppression_ledger.extend(led)
                if inc is not None:
                    incomplete_files.append(inc)

    all_findings.sort(key=lambda f: (f.file, f.line, f.rule_id, f.symbol))
    suppression_ledger.sort(key=lambda s: (s["file"], s["line"], s["rule_id"]))
    incomplete_files.sort(key=lambda e: e["file"])

    baseline_suppressed = 0
    active_findings = all_findings
    if baseline_path is not None and baseline_path.is_file():
        baseline_fps = _load_baseline_fingerprints(baseline_path)
        active_findings = [f for f in all_findings if f.fingerprint() not in baseline_fps]
        baseline_suppressed = len(all_findings) - len(active_findings)

    if write_baseline_path is not None:
        baseline_doc = {
            "schema_version": SCHEMA_VERSION,
            "fingerprints": sorted({f.fingerprint() for f in all_findings}),
            "count": len(all_findings),
        }
        write_baseline_path.write_text(json.dumps(baseline_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    counts = {"critical": 0, "high": 0, "medium": 0}
    for f in active_findings:
        if f.severity in counts:
            counts[f.severity] += 1

    threshold_rank = SEVERITY_RANK.get(fail_on.lower(), 2)
    blocking_findings = [f for f in active_findings if SEVERITY_RANK.get(f.severity, 0) >= threshold_rank]

    if incomplete_files:
        verdict = "INCOMPLETE"
        exit_code = EXIT_INCOMPLETE
    elif blocking_findings:
        verdict = "FINDINGS"
        exit_code = EXIT_CLEAN if ci_mode.lower() == "soft" else EXIT_FINDINGS
    else:
        verdict = "PASS"
        exit_code = EXIT_CLEAN

    if snapshot_path is not None:
        snap_doc = {
            "schema_version": SCHEMA_VERSION,
            "findings": [f.to_dict() for f in active_findings],
            "suppression_ledger": suppression_ledger,
            "symbol_index": symbol_index,
        }
        snapshot_path.write_text(json.dumps(snap_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    proof_receipt: dict[str, Any] | None = None
    if prove_snapshot_path is not None:
        snap = json.loads(prove_snapshot_path.read_text(encoding="utf-8"))
        prev_findings = snap.get("findings") or []
        prev_ledger_keys = {
            (s["file"], s["rule_id"]) for s in (snap.get("suppression_ledger") or [])
        }
        curr_fps = {f.fingerprint() for f in active_findings}
        curr_ledger_keys = {(s["file"], s["rule_id"]) for s in suppression_ledger}

        hold_reasons: list[dict[str, Any]] = []
        fixed_count = 0
        for pf in prev_findings:
            fp = pf.get("fingerprint", "")
            pfile = str(pf.get("file", ""))
            prule = str(pf.get("rule_id", ""))
            psym = str(pf.get("symbol", ""))
            if fp in curr_fps:
                hold_reasons.append({
                    "reason": "finding_still_present",
                    "rule_id": prule,
                    "file": pfile,
                    "symbol": psym,
                })
                continue
            if (pfile, prule) in curr_ledger_keys and (pfile, prule) not in prev_ledger_keys:
                hold_reasons.append({
                    "reason": "suppressed_not_fixed",
                    "rule_id": prule,
                    "file": pfile,
                    "symbol": psym,
                })
                continue
            if pfile.endswith(".py"):
                if pfile not in symbol_index:
                    hold_reasons.append({
                        "reason": "file_deleted_not_fixed",
                        "rule_id": prule,
                        "file": pfile,
                        "symbol": psym,
                    })
                    continue
                prev_syms = set((snap.get("symbol_index") or {}).get(pfile) or [])
                curr_syms = set(symbol_index.get(pfile) or [])
                if psym in prev_syms and psym not in curr_syms:
                    hold_reasons.append({
                        "reason": "function_deleted_not_fixed",
                        "rule_id": prule,
                        "file": pfile,
                        "symbol": psym,
                    })
                    continue
            fixed_count += 1

        if incomplete_files:
            hold_reasons.append({"reason": "incomplete_scan", "count": len(incomplete_files)})

        proof_status = "FIXED" if not hold_reasons else "HOLD"
        proof_receipt = {
            "status": proof_status,
            "previous_findings_count": len(prev_findings),
            "verified_fixed_count": fixed_count,
            "hold_reasons": hold_reasons,
        }
        if proof_status == "HOLD" and exit_code == EXIT_CLEAN and ci_mode.lower() != "soft":
            exit_code = EXIT_FINDINGS

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "brand": "The Kratt",
        "website": "https://thekratt.com",
        "tier": "free_cli",
        "verdict": verdict,
        "exit_code": exit_code,
        "fail_on": fail_on.lower(),
        "ci_mode": ci_mode.lower(),
        "files_scanned": files_scanned,
        "elapsed_ms": elapsed_ms,
        "counts": counts,
        "findings_total": len(active_findings),
        "blocking_findings_count": len(blocking_findings),
        "baseline_suppressed_count": baseline_suppressed,
        "incomplete_files_count": len(incomplete_files),
        "incomplete_files": incomplete_files,
        "suppression_ledger_count": len(suppression_ledger),
        "suppression_ledger": suppression_ledger,
        "findings": [f.to_dict() for f in active_findings],
    }
    if proof_receipt is not None:
        report["proof_receipt"] = proof_receipt

    if artifacts_dir is not None:
        (artifacts_dir / "synthetic-report.json").write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    return report


# ---------------------------------------------------------------------------
# Standalone CLI, SARIF 2.1.0, and stdio MCP Server (The Kratt Free CLI)
# ---------------------------------------------------------------------------

import argparse

__version__ = "0.3.0"

RULE_METADATA: dict[str, dict[str, str]] = {
    "SYNTH-001": {
        "name": "UnconditionalPassSecurityGate",
        "severity": "critical",
        "security_severity": "9.5",
        "short_description": "Security/validation function unconditionally returns PASS/True without checking any condition.",
    },
    "SYNTH-002": {
        "name": "RubberStampedDispatchBranch",
        "severity": "critical",
        "security_severity": "9.0",
        "short_description": "Unconditional PASS return inside an evaluator/check dispatch branch.",
    },
    "SYNTH-003": {
        "name": "WildcardCosignOidcVerification",
        "severity": "critical",
        "security_severity": "9.5",
        "short_description": "Wildcard Cosign OIDC verification pattern accepts any signer.",
    },
    "SYNTH-004": {
        "name": "WildcardCorsWithCredentials",
        "severity": "high",
        "security_severity": "8.0",
        "short_description": "Wildcard CORS origin ('*') combined with allow_credentials=True.",
    },
    "SYNTH-005": {
        "name": "WildcardAllowAllPolicy",
        "severity": "high",
        "security_severity": "8.0",
        "short_description": "Overly permissive wildcard policy (Effect=Allow, Action=*, Resource=*).",
    },
    "SYNTH-006": {
        "name": "DisabledTlsVerification",
        "severity": "high",
        "security_severity": "8.0",
        "short_description": "TLS certificate verification explicitly disabled.",
    },
    "SYNTH-007": {
        "name": "DisabledJwtSignatureVerification",
        "severity": "critical",
        "security_severity": "9.5",
        "short_description": "JWT signature verification explicitly disabled (verify_signature=False).",
    },
    "SYNTH-008": {
        "name": "SilentBareExcept",
        "severity": "high",
        "security_severity": "7.5",
        "short_description": "Bare silent except block swallows errors including security failures.",
    },
    "SYNTH-009": {
        "name": "EnvVarSecurityBypass",
        "severity": "critical",
        "security_severity": "9.5",
        "short_description": "Production code reads test/bypass environment variable.",
    },
    "SYNTH-010": {
        "name": "EnvVarTrustAnchorOverride",
        "severity": "critical",
        "security_severity": "9.0",
        "short_description": "Security trust-anchor or auth/licensing endpoint overridden via environment variable.",
    },
    "SYNTH-011": {
        "name": "SubprocessShellTrue",
        "severity": "high",
        "security_severity": "8.0",
        "short_description": "Subprocess invoked with shell=True (command injection risk).",
    },
    "SYNTH-012": {
        "name": "FailureReportedAsSuccess",
        "severity": "critical",
        "security_severity": "9.0",
        "short_description": "Exception handler returns PASS/True/ok just like the happy path.",
    },
    "SYNTH-013": {
        "name": "IgnoredSecurityInput",
        "severity": "critical",
        "security_severity": "9.5",
        "short_description": "Security function never reads its security input parameter.",
    },
    "SYNTH-014": {
        "name": "ReturnInsideFinally",
        "severity": "high",
        "security_severity": "7.5",
        "short_description": "return statement inside finally block silently swallows exceptions.",
    },
    "SYNTH-015": {
        "name": "PlaceholderSecurityGate",
        "severity": "critical",
        "security_severity": "9.5",
        "short_description": "Placeholder body (pass / ... / NotImplementedError / log-only) inside security gate.",
    },
    "SYNTH-016": {
        "name": "UndeclaredThirdPartyImport",
        "severity": "medium",
        "security_severity": "5.0",
        "short_description": "Undeclared third-party import not found in stdlib, local modules, or manifests.",
    },
    "SYNTH-017": {
        "name": "UnjustifiedInlineSuppression",
        "severity": "high",
        "security_severity": "7.0",
        "short_description": "Inline kratt-ignore directive missing specific rule ID or mandatory 'reason: <text>'.",
    },
}

_SARIF_LEVEL = {
    "critical": "error",
    "high": "error",
    "medium": "warning",
    "low": "note",
}


def to_sarif(report: dict[str, Any]) -> dict[str, Any]:
    """Convert a kratt-synthetic JSON report into valid SARIF 2.1.0."""
    rules_list = []
    for rule_id in sorted(RULE_METADATA):
        meta = RULE_METADATA[rule_id]
        rules_list.append({
            "id": rule_id,
            "name": meta["name"],
            "shortDescription": {"text": meta["short_description"]},
            "helpUri": "https://github.com/piksliviksi/aetherstack-public/tree/main/kratt-synthetic-cli#rules",
            "defaultConfiguration": {"level": _SARIF_LEVEL.get(meta["severity"], "warning")},
            "properties": {
                "security-severity": meta["security_severity"],
                "tags": ["security", "ai-synthetic", "code-integrity"],
            },
        })

    results_list = []
    for finding in report.get("findings") or []:
        rule_id = str(finding.get("rule_id", "SYNTH-000"))
        sev = str(finding.get("severity", "medium")).lower()
        line_no = max(1, int(finding.get("line", 1) or 1))
        uri = str(finding.get("file", "")).replace("\\", "/")
        results_list.append({
            "ruleId": rule_id,
            "level": _SARIF_LEVEL.get(sev, "warning"),
            "message": {"text": str(finding.get("message", ""))},
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": uri},
                        "region": {"startLine": line_no},
                    }
                }
            ],
            "partialFingerprints": {
                "primaryLocationLineHash": str(finding.get("fingerprint", "")),
            },
        })

    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "kratt-synthetic",
                        "version": __version__,
                        "informationUri": "https://thekratt.com",
                        "rules": rules_list,
                    }
                },
                "results": results_list,
            }
        ],
    }


def _print_human_report(report: dict[str, Any]) -> None:
    counts = report.get("counts") or {}
    print(
        f"The Kratt Free Synthetic Code CLI v{__version__} | Verdict: {report['verdict']} | "
        f"Files: {report['files_scanned']} | Findings: {report['findings_total']} "
        f"(critical={counts.get('critical', 0)}, high={counts.get('high', 0)}, medium={counts.get('medium', 0)}) | "
        f"{report['elapsed_ms']} ms"
    )
    if report.get("baseline_suppressed_count"):
        print(f"Baseline suppressed: {report['baseline_suppressed_count']}")
    if report.get("incomplete_files"):
        print(f"Incomplete / unreadable files ({len(report['incomplete_files'])}):")
        for inc in report["incomplete_files"]:
            print(f"  [INCOMPLETE] {inc.get('file')}: {inc.get('error')}")
    for f in report.get("findings") or []:
        print(f"  [{f['severity'].upper()}] {f['rule_id']} {f['file']}:{f['line']} ({f['symbol']}) — {f['message']}")
    if report.get("proof_receipt"):
        pr = report["proof_receipt"]
        print(
            f"Proof receipt: {pr['status']} "
            f"(fixed={pr['verified_fixed_count']}/{pr['previous_findings_count']}, "
            f"holds={len(pr.get('hold_reasons') or [])})"
        )
        for h in pr.get("hold_reasons") or []:
            print(f"  [HOLD] {h.get('reason')}: {h.get('rule_id', '')} {h.get('file', '')} {h.get('symbol', '')}")


# ---------------------------------------------------------------------------
# Pure-stdlib stdio MCP Server (JSON-RPC 2.0)
# ---------------------------------------------------------------------------

_MCP_SERVER_INFO = {"name": "kratt-synthetic", "version": __version__}
_MCP_DEFAULT_PROTOCOL = "2024-11-05"
_MCP_SUPPORTED_PROTOCOLS = {"2024-11-05", "2025-03-26"}
_MCP_MAX_BYTES = 8 * 1024 * 1024

_MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "kratt_check_synthetic",
        "description": (
            "Run The Kratt's deterministic, offline, 17-rule AST Synthetic Code & Code-Integrity detector "
            "(SYNTH-001..SYNTH-017) on a local repository or file. Zero dependencies, 100% local."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_path": {
                    "type": "string",
                    "description": "Path to local repository directory or single source file to scan.",
                },
                "fail_on": {
                    "type": "string",
                    "enum": ["critical", "high", "medium"],
                    "default": "high",
                    "description": "Minimum severity threshold for blocking verdict (default: high).",
                },
                "ci_mode": {
                    "type": "string",
                    "enum": ["hard", "soft"],
                    "default": "hard",
                    "description": "hard=exit 1 on blocking findings, soft=report only (default: hard).",
                },
                "baseline": {
                    "type": "string",
                    "description": "Optional path to baseline JSON of acknowledged finding fingerprints.",
                },
                "snapshot": {
                    "type": "string",
                    "description": "Optional path to write a snapshot JSON for later --prove verification.",
                },
                "prove": {
                    "type": "string",
                    "description": "Optional path to a prior snapshot JSON to verify FIXED vs HOLD receipt.",
                },
            },
            "required": ["repo_path"],
            "additionalProperties": False,
        },
    }
]


def _mcp_call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name != "kratt_check_synthetic":
        return {"content": [{"type": "text", "text": f"Unknown tool: {name}"}], "isError": True}
    repo_path_raw = args.get("repo_path")
    if not isinstance(repo_path_raw, str) or not repo_path_raw.strip():
        return {"content": [{"type": "text", "text": "Invalid repo_path: must be a non-empty string"}], "isError": True}
    fail_on = str(args.get("fail_on", "high")).lower()
    if fail_on not in {"critical", "high", "medium"}:
        return {"content": [{"type": "text", "text": f"Invalid fail_on: {fail_on}"}], "isError": True}
    ci_mode = str(args.get("ci_mode", "hard")).lower()
    if ci_mode not in {"hard", "soft"}:
        return {"content": [{"type": "text", "text": f"Invalid ci_mode: {ci_mode}"}], "isError": True}

    baseline_path = Path(args["baseline"]) if isinstance(args.get("baseline"), str) and args["baseline"] else None
    snapshot_path = Path(args["snapshot"]) if isinstance(args.get("snapshot"), str) and args["snapshot"] else None
    prove_path = Path(args["prove"]) if isinstance(args.get("prove"), str) and args["prove"] else None

    report = run_synthetic_check(
        Path(repo_path_raw),
        fail_on=fail_on,
        ci_mode=ci_mode,
        baseline_path=baseline_path,
        snapshot_path=snapshot_path,
        prove_snapshot_path=prove_path,
    )
    return {
        "content": [{"type": "text", "text": json.dumps(report, indent=2, sort_keys=True)}],
        "isError": False,
    }


def _mcp_handle_request(req: Any) -> dict[str, Any] | None:
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params")

    # Notifications have no id and expect no response
    if req_id is None and isinstance(method, str) and method.startswith("notifications/"):
        return None

    if method == "initialize":
        req_ver = params.get("protocolVersion") if isinstance(params, dict) else None
        proto = req_ver if req_ver in _MCP_SUPPORTED_PROTOCOLS else _MCP_DEFAULT_PROTOCOL
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": _MCP_SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _MCP_TOOLS}}
    if method == "tools/call":
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params: missing tool name"}}
        tool_name = params["name"]
        tool_args = params.get("arguments")
        if tool_args is None:
            tool_args = {}
        elif not isinstance(tool_args, dict):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params: arguments must be an object"}}
        if tool_name != "kratt_check_synthetic":
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Unknown tool: {tool_name}"}}
        return {"jsonrpc": "2.0", "id": req_id, "result": _mcp_call_tool(tool_name, tool_args)}

    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def _mcp_write(payload: dict[str, Any], *, framed: bool) -> None:
    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    out = sys.stdout.buffer
    if framed:
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        out.write(header + encoded)
    else:
        out.write(encoded + b"\n")
    out.flush()


def run_mcp_stdio() -> int:
    inp = sys.stdin.buffer
    while True:
        raw_line = inp.readline()
        if not raw_line:
            break
        stripped = raw_line.strip()
        if not stripped:
            continue

        framed = False
        if stripped.lower().startswith(b"content-length:"):
            framed = True
            try:
                content_length = int(stripped.split(b":", 1)[1].strip())
            except ValueError:
                _mcp_write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error: invalid Content-Length"}}, framed=True)
                continue
            if content_length < 0 or content_length > _MCP_MAX_BYTES:
                _mcp_write({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: Content-Length out of bounds"}}, framed=True)
                continue
            while True:
                hdr = inp.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = inp.read(content_length)
        else:
            body = stripped

        try:
            req = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            _mcp_write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error: invalid JSON"}}, framed=framed)
            continue

        resp = _mcp_handle_request(req)
        if resp is not None:
            _mcp_write(resp, framed=framed)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kratt-synthetic",
        description=f"The Kratt Free Synthetic Code CLI v{__version__} — Offline 17-Rule AST Code-Integrity Detector (CLI + --sarif + --mcp)",
    )
    parser.add_argument("path", nargs="?", default=None, help="Path to local repository directory or single source file")
    parser.add_argument("--version", action="version", version=f"kratt-synthetic {__version__}")
    parser.add_argument("--mcp", action="store_true", help="Run as a stdio JSON-RPC 2.0 MCP server exposing kratt_check_synthetic")
    parser.add_argument("--fail-on", choices=["critical", "high", "medium"], default="high", help="Minimum severity to fail CI (default: high)")
    parser.add_argument("--ci-mode", choices=["hard", "soft"], default="hard", help="hard=exit 1 on findings, soft=report only (default: hard)")
    parser.add_argument("--baseline", default=None, help="Path to baseline JSON of acknowledged finding fingerprints")
    parser.add_argument("--write-baseline", default=None, help="Write current finding fingerprints to baseline JSON")
    parser.add_argument("--snapshot", default=None, help="Write snapshot JSON for later --prove verification")
    parser.add_argument("--prove", default=None, help="Compare current scan against snapshot JSON (FIXED vs HOLD receipt)")
    parser.add_argument("--json", action="store_true", help="Output deterministic sorted JSON")
    parser.add_argument("--sarif", action="store_true", help="Output SARIF 2.1.0 JSON for VS Code / GitHub Code Scanning")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.mcp:
        return run_mcp_stdio()

    if not args.path:
        parser.print_usage(sys.stderr)
        print("kratt-synthetic: error: the following arguments are required: path (or pass --mcp)", file=sys.stderr)
        return EXIT_INCOMPLETE

    report = run_synthetic_check(
        Path(args.path),
        fail_on=args.fail_on,
        ci_mode=args.ci_mode,
        baseline_path=Path(args.baseline) if args.baseline else None,
        write_baseline_path=Path(args.write_baseline) if args.write_baseline else None,
        snapshot_path=Path(args.snapshot) if args.snapshot else None,
        prove_snapshot_path=Path(args.prove) if args.prove else None,
    )

    if args.sarif:
        print(json.dumps(to_sarif(report), indent=2, sort_keys=True))
    elif args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        _print_human_report(report)

    return int(report["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
