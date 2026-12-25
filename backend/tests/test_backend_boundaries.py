"""Each architecture rule must fire on a planted violation and name the fix.

The rules replaced prose in the agent docs, so a rule that silently stops matching would leave
nothing enforcing it. The real tree must also pass, which runs the checker inside hosted CI.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import check_backend_boundaries
from scripts.check_backend_boundaries import (
    COLON_ACTION_ROUTES,
    FEATURES,
    SIZE_EXEMPTIONS,
    SQL_EXEMPTIONS,
    THIN_FEATURE_EXEMPTIONS,
    check_features,
)

LAYERS = {"routes.py": "", "models.py": "", "service.py": "", "repository.py": ""}


def _messages(root: Path, files: dict[str, str], **exemptions: dict[str, str]) -> list[str]:
    package = root / "widgets"
    package.mkdir(parents=True)
    for name, source in (LAYERS | files).items():
        (package / name).write_text(source, encoding="utf-8")
    findings = check_features(
        root,
        sql_exemptions=exemptions.get("sql", {}),
        size_exemptions=exemptions.get("size", {}),
    )
    return [finding.render() for finding in findings]


def test_real_features_tree_passes() -> None:
    findings = check_features(FEATURES, sql_exemptions=SQL_EXEMPTIONS, size_exemptions=SIZE_EXEMPTIONS)
    assert [finding.render() for finding in findings] == []


@pytest.mark.parametrize(
    ("filename", "source", "location", "fix"),
    [
        ("routes.py", "from database import transaction\n", "routes.py:1", "service.py"),
        ("routes.py", "from features.widgets import repository\n", "routes.py:1", "call a service function"),
        ("models.py", "from features.widgets.service import x\n", "models.py:1", "move this logic into service.py"),
        ("repository.py", "from fastapi import Request\n", "repository.py:1", "let service.py raise"),
        ("repository.py", "from features.shared.errors import api_error\n", "repository.py:1", "let service.py raise"),
        ("repository.py", "from features.widgets.service import x\n", "repository.py:1", "never the reverse"),
        ("service.py", "def f(conn):\n    conn.execute('SELECT 1')\n", "service.py:2", "repository.py"),
        ("service.py", "def f(db):\n    db.cursor()\n", "service.py:2", "repository.py"),
        ("service.py", "x = 1\n" * 1001, "service.py:1001", "split by workflow"),
        ("service.py", "log.info(f'saved {x}')\n", "service.py:1", "project_document.saved"),
        ("service.py", "log.info('Widget was saved')\n", "service.py:1", "project_document.saved"),
        ("service.py", "log.info('widget.saved', email=e)\n", "service.py:1", "log an id"),
        ("routes.py", "@router.post('/items/{id}:archive')\ndef f(): ...\n", "routes.py:1", "with a slash"),
        ("routes.py", "@jobs_router.post(path='/items/{id}:run')\ndef f(): ...\n", "routes.py:1", "with a slash"),
        ("routes.py", "from .repository import load\n", "routes.py:1", "call a service function"),
        ("routes.py", "from . import repository\n", "routes.py:1", "call a service function"),
        ("models.py", "from .service import x\n", "models.py:1", "move this logic into service.py"),
        ("jobs_routes.py", "from .jobs_repository import load\n", "jobs_routes.py:1", "call a service function"),
        ("service.py", "log.info('widget.saved', access_token=t)\n", "service.py:1", "log an id"),
        ("service.py", "log.info('widget.saved', request_body=b)\n", "service.py:1", "log an id"),
        ("service.py", "log.info('widget.saved', raw_session_id=s)\n", "service.py:1", "log an id"),
        ("service.py", "log.info('widget.saved', password_hash=h)\n", "service.py:1", "log an id"),
        ("schemas.py", "", "schemas.py:1", "models.py"),
    ],
)
def test_planted_violation_is_reported_with_its_fix(
    tmp_path: Path, filename: str, source: str, location: str, fix: str
) -> None:
    messages = _messages(tmp_path, {filename: source})
    assert len(messages) == 1, messages
    assert f"features/widgets/{location}" in messages[0]
    assert fix in messages[0]


def test_missing_layer_is_reported(tmp_path: Path) -> None:
    (tmp_path / "widgets").mkdir()
    (tmp_path / "widgets" / "service.py").write_text("", encoding="utf-8")
    findings = check_features(tmp_path, sql_exemptions={}, size_exemptions={})
    assert [finding.message.split(";")[0] for finding in findings] == [
        "missing routes.py",
        "missing models.py",
        "missing repository.py",
    ]


def test_nested_feature_needs_every_layer(tmp_path: Path) -> None:
    nested = tmp_path / "catalogs" / "widgets"
    nested.mkdir(parents=True)
    (nested / "routes.py").write_text("", encoding="utf-8")
    findings = check_features(tmp_path, sql_exemptions={}, size_exemptions={})
    assert {finding.path for finding in findings} == {"catalogs/widgets"}
    assert len(findings) == 3


@pytest.mark.parametrize(
    ("list_name", "entries"),
    [("THIN_FEATURE_EXEMPTIONS", [*THIN_FEATURE_EXEMPTIONS]), ("COLON_ACTION_ROUTES", [*COLON_ACTION_ROUTES])],
)
def test_every_exemption_is_still_needed(monkeypatch: pytest.MonkeyPatch, list_name: str, entries: list[str]) -> None:
    monkeypatch.setattr(check_backend_boundaries, list_name, {})
    findings = check_features(FEATURES, sql_exemptions=SQL_EXEMPTIONS, size_exemptions=SIZE_EXEMPTIONS)
    reported = " ".join(finding.render() for finding in findings)
    assert [entry for entry in entries if entry not in reported] == [], "delete these unused entries"


def test_savepoints_and_well_formed_logs_are_allowed(tmp_path: Path) -> None:
    service = (
        "def f(conn):\n    conn.execute('SAVEPOINT a')\n"
        "    log.info('widget.saved', widget_id=1, token_id=2, payload_parse_ms=3)\n"
    )
    assert _messages(tmp_path, {"service.py": service}) == []


def test_exemption_is_honoured_while_used_and_reported_once_stale(tmp_path: Path) -> None:
    exemption = {"sql": {"widgets/service.py": "why"}}
    used = _messages(tmp_path / "used", {"service.py": "conn.execute('SELECT 1')\n"}, **exemption)
    stale = _messages(tmp_path / "stale", {}, **exemption)
    assert used == []
    assert len(stale) == 1
    assert "stale exemption" in stale[0]
