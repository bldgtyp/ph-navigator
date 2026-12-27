"""Catalog imports and option edits that overlap (#183).

An import commit shares the option editor's per-catalog lock, and refuses rows
whose labels stopped being options after the preview.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from mcp.server.fastmcp.exceptions import ToolError

from database import connection, transaction
from features.auth.service import create_or_update_user
from features.catalogs import _options_repository as options_repository
from features.catalogs.frame_types.import_export import service as frame_import
from features.catalogs.glazing_types.import_export import service as glazing_import
from features.catalogs.option_jobs_models import CatalogOptionOperation, CatalogOptionTable
from features.catalogs.option_jobs_service import create_job
from features.mcp.server import build_mcp_server
from tests.test_catalogs_import_row_rules import _options as options
from tests.test_catalogs_import_row_rules import _preview as preview
from tests.test_catalogs_import_row_rules import clean_catalogs, clean_mcp_tables, client
from tests.test_mcp import ORIGIN

__all__ = ["clean_catalogs", "clean_mcp_tables", "client"]

SERVICES = {"frame-types": frame_import, "glazing-types": glazing_import}
TABLES: dict[str, CatalogOptionTable] = {"frame-types": "frame_types", "glazing-types": "glazing_types"}
BOTH_CATALOGS = pytest.mark.parametrize("catalog", list(SERVICES))
WAIT_SECONDS = 10


def _commit(client: TestClient, catalog: str, token: str) -> Response:
    return client.post(f"/api/v1/catalogs/{catalog}/import/commit", headers={"Origin": ORIGIN}, json={"token": token})


def _items(client: TestClient, catalog: str) -> list[dict[str, Any]]:
    return client.get(f"/api/v1/catalogs/{catalog}").json()["items"]


def _add_option(catalog: str, label: str) -> None:
    """Add a manufacturer option the way another import would."""
    with transaction() as conn:
        options_repository.append_options(
            conn, catalog_table=TABLES[catalog], field_key="manufacturer", new_labels=[label]
        )


def _edit_manufacturers(
    client: TestClient, catalog: str, change: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
) -> None:
    """Replace the manufacturer list through the option editor's own route."""
    stored = client.get(f"/api/v1/catalogs/{catalog}/options").json()["fields"]["manufacturer"]
    response = client.put(
        f"/api/v1/catalogs/{catalog}/options",
        headers={"Origin": ORIGIN},
        json={"field_key": "manufacturer", "options": change(stored)},
    )
    assert response.status_code == 200, response.text


def _unfinished_rename(catalog: str, status: str) -> str:
    user = create_or_update_user(email="ed@example.com", display_name="Ed May", password="password")
    job = create_job(
        catalog_table=TABLES[catalog],
        field_key="manufacturer",
        operations=[CatalogOptionOperation(kind="rename", old_label="Old", new_label="New")],
        created_by=user.id,
    )
    with transaction() as conn:
        conn.execute("UPDATE catalog_option_jobs SET status = %s WHERE id = %s", (status, job.id))
    return job.id


def _abandoned_rename(catalog: str, status: str) -> str:
    """A rename whose API process stopped before (`pending`) or while (`running`) it ran."""
    job_id = _unfinished_rename(catalog, status)
    clock = "created_at" if status == "pending" else "heartbeat_at"
    with transaction() as conn:
        conn.execute(
            f"UPDATE catalog_option_jobs SET {clock} = now() - INTERVAL '6 minutes' WHERE id = %s",
            (job_id,),
        )
    return job_id


def _stored_status(job_id: str) -> str:
    """Read the row itself: reading through the service would recover it."""
    with connection() as conn:
        row = conn.execute("SELECT status FROM catalog_option_jobs WHERE id = %s", (job_id,)).fetchone()
    assert row is not None
    return str(row["status"])


def _wait_until_done_or_blocked(future: Future[Any]) -> None:
    """Return once the commit has finished, or is waiting for the option-edit lock."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        with connection() as conn:
            blocked = conn.execute(
                """
                SELECT 1 FROM pg_locks
                WHERE locktype = 'advisory' AND NOT granted
                  AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
                """
            ).fetchone()
        if blocked or future.done():
            return
        time.sleep(0.02)
    raise AssertionError("The second commit neither finished nor waited for the lock.")


@BOTH_CATALOGS
def test_overlapping_imports_keep_both_new_options(
    client: TestClient, catalog: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = create_or_update_user(email="ed@example.com", display_name="Ed May", password="password")
    first = preview(client, catalog, [{"manufacturer": "First Co"}])["token"]
    second = preview(client, catalog, [{"manufacturer": "Second Co"}])["token"]
    first_has_read, let_first_write = threading.Event(), threading.Event()
    real_list_options = options_repository.list_options

    def pause_the_first_reader(*args: Any, **kwargs: Any) -> Any:
        rows = real_list_options(*args, **kwargs)
        if not first_has_read.is_set():
            first_has_read.set()
            assert let_first_write.wait(WAIT_SECONDS)
        return rows

    monkeypatch.setattr(options_repository, "list_options", pause_the_first_reader)
    commit = SERVICES[catalog].commit_import
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            first_commit = pool.submit(commit, first, user, None)
            assert first_has_read.wait(WAIT_SECONDS)
            second_commit = pool.submit(commit, second, user, None)
            _wait_until_done_or_blocked(second_commit)
        finally:
            let_first_write.set()
        assert first_commit.result(WAIT_SECONDS).inserted == 1
        assert second_commit.result(WAIT_SECONDS).inserted == 1

    assert {"First Co", "Second Co"} <= set(options(client, catalog, "manufacturer"))
    for item in _items(client, catalog):
        edited = client.patch(
            f"/api/v1/catalogs/{catalog}/{item['id']}",
            headers={"Origin": ORIGIN},
            json={"manufacturer": item["manufacturer"]},
        )
        assert edited.status_code == 200, edited.text


@BOTH_CATALOGS
@pytest.mark.parametrize("change", ["renamed", "removed", "other_spelling_added"])
def test_label_that_is_no_longer_an_option_refuses_the_commit(client: TestClient, catalog: str, change: str) -> None:
    if change != "other_spelling_added":
        _add_option(catalog, "Synthetic Co")
    token = preview(client, catalog, [{"manufacturer": "Synthetic Co"}, {"manufacturer": "Brand New Co"}])["token"]
    if change == "renamed":
        _edit_manufacturers(
            client,
            catalog,
            lambda stored: [
                {**option, "label": "Renamed Co"} if option["label"] == "Synthetic Co" else option for option in stored
            ],
        )
    elif change == "removed":
        _edit_manufacturers(
            client, catalog, lambda stored: [option for option in stored if option["label"] != "Synthetic Co"]
        )
    else:
        _add_option(catalog, "SYNTHETIC CO")

    refused = _commit(client, catalog, token)

    assert refused.status_code == 410, refused.text
    assert refused.json()["error_code"] == "catalog_import_preview_stale"
    assert refused.json()["details"] == {"stale": [{"field": "manufacturer", "value": "Synthetic Co"}]}
    # The refused preview is used up.
    assert _commit(client, catalog, token).json()["error_code"] == "catalog_import_token_missing"
    # Nothing was saved: neither the good row nor its new option.
    assert _items(client, catalog) == []
    assert "Brand New Co" not in options(client, catalog, "manufacturer")


@BOTH_CATALOGS
def test_import_blocked_by_an_unfinished_rename_keeps_its_preview(client: TestClient, catalog: str) -> None:
    token = preview(client, catalog, [{"manufacturer": "Synthetic Co"}])["token"]
    _unfinished_rename(catalog, "running")

    blocked = _commit(client, catalog, token)
    with transaction() as conn:
        conn.execute("UPDATE catalog_option_jobs SET status = 'completed'")
    allowed = _commit(client, catalog, token)

    assert (blocked.status_code, blocked.json()["error_code"]) == (409, "catalog_option_cascade_running")
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["inserted"] == 1


@BOTH_CATALOGS
@pytest.mark.parametrize("status", ["pending", "running"])
def test_import_recovers_an_abandoned_rename_and_commits_after_its_retry(
    client: TestClient, catalog: str, status: str
) -> None:
    token = preview(client, catalog, [{"manufacturer": "Synthetic Co"}])["token"]
    job_id = _abandoned_rename(catalog, status)

    blocked = _commit(client, catalog, token)

    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["details"] == {"job_id": job_id, "status": "failed"}
    assert _stored_status(job_id) == "failed"

    retried = client.post(f"/api/v1/catalogs/option-jobs/{job_id}/retry", headers={"Origin": ORIGIN})
    assert retried.status_code == 202, retried.text
    assert _stored_status(job_id) == "completed"
    allowed = _commit(client, catalog, token)
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["inserted"] == 1


@BOTH_CATALOGS
@pytest.mark.parametrize("status", ["pending", "running"])
def test_option_edit_recovers_an_abandoned_rename(client: TestClient, catalog: str, status: str) -> None:
    job_id = _abandoned_rename(catalog, status)

    blocked = client.put(
        f"/api/v1/catalogs/{catalog}/options",
        headers={"Origin": ORIGIN},
        json={"field_key": "manufacturer", "options": []},
    )

    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["details"] == {"job_id": job_id, "status": "failed"}
    assert _stored_status(job_id) == "failed"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("change", "code", "recoverability"),
    [
        ("stale", "catalog_import_preview_stale", "refresh"),
        ("running", "catalog_option_cascade_running", "retry"),
        # Only a person can restart a failed rename, so an agent must not loop.
        ("failed", "catalog_option_cascade_running", "fatal"),
        ("abandoned", "catalog_option_cascade_running", "fatal"),
    ],
)
async def test_mcp_commit_says_whether_trying_again_can_help(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, change: str, code: str, recoverability: str
) -> None:
    issued = client.post(
        "/api/v1/agent-tokens",
        headers={"Origin": ORIGIN},
        json={"label": "Importer", "scopes": ["project:read", "catalog:write"]},
    )
    monkeypatch.setenv("PHN_MCP_TOKEN", issued.json()["token"])
    token = preview(client, "frame-types", [{"manufacturer": "Synthetic Co"}])["token"]
    if change == "stale":
        _add_option("frame-types", "SYNTHETIC CO")
    elif change == "abandoned":
        _abandoned_rename("frame-types", "pending")
    else:
        _unfinished_rename("frame-types", change)

    with pytest.raises(ToolError) as excinfo:
        await build_mcp_server(allow_env_token=True).call_tool(
            "commit_catalog_import", {"catalog": "frame_types", "preview_token": token}
        )

    error = json.loads(str(excinfo.value).removeprefix("Error executing tool commit_catalog_import: "))
    assert (error["code"], error["recoverability"]) == (code, recoverability)
    assert cast(dict[str, object], error["details"])
