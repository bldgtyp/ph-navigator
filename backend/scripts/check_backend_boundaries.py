"""Static backend architecture checks: feature shape, layer direction, SQL placement, size, logging.

This script is the authority for these rules; `context/CODING_STANDARDS.md` gives only their
reasons. Every message says how to fix the finding. An exemption needs a reason, and an exemption
that no longer matches anything is itself a finding, so the lists can only shrink.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FEATURES = ROOT / "features"

LAYER_FILES = ("routes.py", "models.py", "service.py", "repository.py")
MAX_MODULE_LINES = 1000

THIN_FEATURE_EXEMPTIONS = {
    "aperture_drift": "read-only computed route; persistence is delegated to project document readers",
    "aperture_hbjson_export": "export-only route with no repository",
    "aperture_u_value": "computed route with no persistence",
    "apertures": "document-backed command/computed surface with no relational repository",
    "apertures_mcp": "MCP adapters over aperture services",
    "schemas": "OpenAPI/schema export surface",
    "shared": "shared helpers, not a feature package",
    "system": "health/version route with no repository",
}

SQL_EXEMPTIONS = {
    "catalogs/_shared.py": "shared repository helpers for the three catalog packages",
    "datasets/material_vapor.py": "single-statement applier for one licensed seed dataset",
    "project_document/apertures/default_refs.py": "read-only catalog adapter behind DefaultsCatalogReader",
}

SIZE_EXEMPTIONS = {
    "envelope/condensation.py": "one ISO 13788 calculation; splitting it would hide the sequence",
    "mcp/server.py": "declarative tool registrations; behaviour lives in tools_*.py",
}

# Public paths the frontend already calls; new actions use the slash style.
COLON_ACTION_ROUTES = {
    "/draft/tables/{table_name}:preview-replace",
    "/draft/tables/{table_name}/custom-fields:mutate",
}

# Layer file -> module prefixes/suffixes it may not import, with the fix.
FORBIDDEN_IMPORTS: dict[str, tuple[tuple[str, str], ...]] = {
    "routes.py": (
        ("database", "open the connection in service.py and call that service function"),
        (".repository", "call a service function; service.py owns repository access"),
    ),
    "models.py": (
        ("fastapi", "models.py holds Pydantic types only; move HTTP wiring to routes.py"),
        ("database", "models.py holds Pydantic types only; move data access to repository.py"),
        (".service", "models.py is imported by service.py; move this logic into service.py"),
        (".repository", "models.py is imported by the other layers; move this logic into service.py"),
    ),
    "repository.py": (
        ("fastapi", "return rows or None and let service.py raise the API error"),
        ("features.shared.errors", "return rows or None and let service.py raise the API error"),
        (".service", "service.py calls repository.py, never the reverse"),
    ),
}

SQL_CALLS = {"execute", "executemany", "cursor"}
LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical"}
EVENT_NAME = re.compile(r"[a-z0-9_]+(\.[a-z0-9_]+)+")
UNLOGGABLE_FIELDS = {
    "email",
    "display_name",
    "password",
    "token",
    "secret",
    "cookie",
    "authorization",
    "body",
    "patch",
    "payload",
    "document",
}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    message: str

    def render(self) -> str:
        return f"features/{self.path}:{self.line}: {self.message}"


def main() -> None:
    findings = check_features(FEATURES, sql_exemptions=SQL_EXEMPTIONS, size_exemptions=SIZE_EXEMPTIONS)
    if findings:
        print("Backend boundary check failed:")
        for finding in findings:
            print(f"  - {finding.render()}")
        raise SystemExit(1)
    print("Backend boundary check passed.")


def check_features(
    features: Path,
    *,
    sql_exemptions: dict[str, str],
    size_exemptions: dict[str, str],
) -> list[Finding]:
    """Run every rule over one features tree; the root is a parameter so tests can plant violations."""
    findings = list(_check_feature_shape(features))
    sql_modules: set[str] = set()
    oversized: set[str] = set()
    for path in sorted(features.rglob("*.py")):
        name = path.relative_to(features).as_posix()
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        findings.extend(_check_layer_imports(name, tree))
        findings.extend(_check_log_calls(name, tree))
        if path.name == "routes.py":
            findings.extend(_check_route_paths(name, tree))

        sql_lines = [] if path.name.endswith("repository.py") else list(_sql_call_lines(tree))
        if sql_lines:
            sql_modules.add(name)
            if name not in sql_exemptions:
                findings.extend(
                    Finding(name, line, "SQL outside a repository; move it to this feature's repository.py")
                    for line in sql_lines
                )

        line_count = len(source.splitlines())
        if line_count > MAX_MODULE_LINES:
            oversized.add(name)
            if name not in size_exemptions:
                findings.append(
                    Finding(
                        name,
                        line_count,
                        f"{line_count} lines (limit {MAX_MODULE_LINES}); split by workflow, "
                        "or add a reasoned entry to SIZE_EXEMPTIONS",
                    )
                )
    for exemptions, used, label in (
        (sql_exemptions, sql_modules, "SQL_EXEMPTIONS"),
        (size_exemptions, oversized, "SIZE_EXEMPTIONS"),
    ):
        findings.extend(
            Finding(name, 1, f"stale exemption; delete this entry from {label}")
            for name in sorted(set(exemptions) - used)
        )
    return findings


def _check_feature_shape(features: Path) -> Iterator[Finding]:
    for package in sorted(path for path in features.iterdir() if path.is_dir() and not path.name.startswith("__")):
        if package.name in THIN_FEATURE_EXEMPTIONS:
            continue
        if not (package / "routes.py").exists() and not (package / "service.py").exists():
            continue
        for filename in LAYER_FILES:
            if not (package / filename).exists():
                yield Finding(
                    package.name,
                    1,
                    f"missing {filename}; every feature has {', '.join(LAYER_FILES)} even when one is thin",
                )
        if (package / "schemas.py").exists():
            yield Finding(f"{package.name}/schemas.py", 1, "rename to models.py, the one home for feature DTOs")


def _check_layer_imports(name: str, tree: ast.AST) -> Iterator[Finding]:
    layer = name.rsplit("/", 1)[-1]
    if layer.endswith("repository.py"):
        layer = "repository.py"
    for module, line in _imported_modules(tree):
        for banned, fix in FORBIDDEN_IMPORTS.get(layer, ()):
            hit = module.endswith(banned) if banned.startswith(".") else f"{module}.".startswith(f"{banned}.")
            if hit:
                yield Finding(name, line, f"{layer} must not import {module}; {fix}")


def _imported_modules(tree: ast.AST) -> Iterator[tuple[str, int]]:
    """Yield modules, counting `from pkg import repository` as an import of `pkg.repository`."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            yield module, node.lineno
            for alias in node.names:
                if alias.name in {"repository", "service"}:
                    yield f"{module}.{alias.name}", node.lineno


def _sql_call_lines(tree: ast.AST) -> Iterator[int]:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in SQL_CALLS:
            continue
        # Import/export services own per-row savepoints: that is transaction control, not a query.
        if any("SAVEPOINT" in ast.unparse(argument) for argument in node.args):
            continue
        yield node.lineno


def _check_route_paths(name: str, tree: ast.AST) -> Iterator[Finding]:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        path = node.args[0]
        if not (ast.unparse(node.func).startswith("router.") and isinstance(path, ast.Constant)):
            continue
        # FastAPI converters such as {name:path} are legal; a colon outside braces is the `:verb` style.
        if path.value in COLON_ACTION_ROUTES:
            continue
        if ":" in re.sub(r"\{[^}]*\}", "", str(path.value)):
            yield Finding(name, node.lineno, f"{path.value!r}: name actions with a slash, e.g. /items/{{id}}/archive")


def _check_log_calls(name: str, tree: ast.AST) -> Iterator[Finding]:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        receiver = node.func.value
        if (
            node.func.attr not in LOG_METHODS
            or not isinstance(receiver, ast.Name)
            or receiver.id not in {"log", "logger"}
        ):
            continue
        event = node.args[0] if node.args else None
        if not (isinstance(event, ast.Constant) and isinstance(event.value, str) and EVENT_NAME.fullmatch(event.value)):
            yield Finding(
                name,
                node.lineno,
                'log event must be a literal like "project_document.saved"; put the variable parts in keyword fields',
            )
        for keyword in node.keywords:
            if keyword.arg in UNLOGGABLE_FIELDS:
                yield Finding(
                    name,
                    node.lineno,
                    f"do not log {keyword.arg!r} (PII, credential or client data); log an id or a byte count",
                )


if __name__ == "__main__":
    main()
