"""Catalog option cascade rewrite and persistence tests."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from fastapi import HTTPException
from psycopg import Connection, OperationalError

from database import connection, transaction
from features.auth.service import create_or_update_user
from features.catalogs import option_jobs_repository, option_jobs_service
from features.catalogs.option_jobs_models import (
    CatalogOptionCascadeTotals,
    CatalogOptionJob,
    CatalogOptionOperation,
    CatalogOptionProjectResult,
)
from features.catalogs.option_jobs_service import (
    begin_option_edit,
    create_job,
    get_job,
    get_unresolved_job,
    preview_cascade,
    rewrite_document_options,
    run_job,
)
from features.project_document import repository as document_repository
from features.project_document.document import (
    CatalogOrigin,
    ManufacturerFilters,
    ProjectDocumentV1,
    ProjectFrame,
)
from features.project_document.validation import document_etag, enforce_document_body_size, next_draft_etag
from features.projects import repository as projects_repository
from features.projects.models import CreateProjectRequest
from features.projects.service import empty_project_document


def _payload(bt_number: str = "2426") -> CreateProjectRequest:
    return CreateProjectRequest(
        name=f"Project {bt_number}",
        bt_number=bt_number,
        client=None,
        cert_programs=["phi"],
        phius_number=None,
        phius_dropbox_url=None,
    )


def _origin(record_id: str = "recFrame000000001") -> CatalogOrigin:
    return CatalogOrigin(
        catalog_table="frame_types",
        catalog_record_id=record_id,
        catalog_version_id=None,
        catalog_schema_version=1,
        synced_at=datetime(2026, 7, 17, tzinfo=UTC),
        local_overrides=[],
    )


def _body(bt_number: str = "2426") -> ProjectDocumentV1:
    body = empty_project_document(_payload(bt_number))
    body.tables.project_frames = [
        ProjectFrame(
            id="pfrm_catalog",
            name="Old Window",
            manufacturer="Old",
            operation="Casement",
            catalog_origin=_origin(),
        ),
        ProjectFrame(
            id="pfrm_manual",
            name="Manual Old Window",
            manufacturer="Old",
            operation="Casement",
            catalog_origin=None,
        ),
        ProjectFrame(
            id="pfrm_override",
            name="Overridden Window",
            manufacturer="Custom",
            operation="Casement",
            catalog_origin=_origin("recFrame000000002").model_copy(update={"local_overrides": ["manufacturer"]}),
        ),
    ]
    body.tables.manufacturer_filters = ManufacturerFilters(frame_manufacturers_enabled=["Old", "New", "Other"])
    return body


def _rename() -> list[CatalogOptionOperation]:
    return [CatalogOptionOperation(kind="rename", old_label="Old", new_label="New")]


def test_rename_rewrites_matching_catalog_refs_and_deduplicates_filters() -> None:
    body = _body()

    rewritten, stats = rewrite_document_options(
        body,
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
    )

    assert stats.refs_rewritten == 1
    assert stats.filters_rewritten == 1
    assert rewritten.tables.project_frames[0].manufacturer == "New"
    assert rewritten.tables.project_frames[0].catalog_origin == body.tables.project_frames[0].catalog_origin
    assert rewritten.tables.project_frames[1].manufacturer == "Old"
    assert rewritten.tables.project_frames[2].manufacturer == "Custom"
    assert rewritten.tables.project_frames[2].catalog_origin is not None
    assert rewritten.tables.project_frames[2].catalog_origin.local_overrides == ["manufacturer"]
    assert rewritten.tables.manufacturer_filters is not None
    assert rewritten.tables.manufacturer_filters.frame_manufacturers_enabled == ["New", "Other"]
    assert body.tables.project_frames[0].manufacturer == "Old"


def test_merge_rewrites_filters_but_leaves_refs_for_drift_review() -> None:
    rewritten, stats = rewrite_document_options(
        _body(),
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=[CatalogOptionOperation(kind="merge", old_label="Old", new_label="New")],
    )

    assert stats.refs_rewritten == 0
    assert stats.filters_rewritten == 1
    assert rewritten.tables.project_frames[0].manufacturer == "Old"
    assert rewritten.tables.manufacturer_filters is not None
    assert rewritten.tables.manufacturer_filters.frame_manufacturers_enabled == ["New", "Other"]


def test_non_manufacturer_rename_updates_only_matching_catalog_refs_and_is_idempotent() -> None:
    body = _body()
    operations = [CatalogOptionOperation(kind="rename", old_label="Casement", new_label="Tilt-turn")]
    rewritten, first = rewrite_document_options(
        body,
        catalog_table="frame_types",
        field_key="operation",
        operations=operations,
    )
    rerun, second = rewrite_document_options(
        rewritten,
        catalog_table="frame_types",
        field_key="operation",
        operations=operations,
    )

    assert first.refs_rewritten == 2
    assert first.filters_rewritten == 0
    assert rewritten.tables.project_frames[0].operation == "Tilt-turn"
    assert rewritten.tables.project_frames[1].operation == "Casement"
    assert second.refs_rewritten == 0
    assert rerun == rewritten


def _insert_project(body: ProjectDocumentV1, user_id: UUID) -> tuple[UUID, UUID]:
    serialized = enforce_document_body_size(body)
    with transaction() as conn:
        project = projects_repository.insert_project_with_initial_version(
            conn,
            _payload(body.project.bt_number),
            user_id,
            body,
            serialized.size_bytes,
            serialized_body=serialized,
        )
    return UUID(str(project["id"])), UUID(str(project["active_version_id"]))


def test_job_appends_version_when_active_version_has_no_draft(clean_document_tables: None) -> None:
    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    project_id, original_version_id = _insert_project(_body(), user.id)
    job = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )

    completed = run_job(job.id)

    assert completed.status == "completed"
    assert completed.progress == 100
    assert completed.result.projects_touched == 1
    assert completed.result.refs_rewritten == 1
    assert completed.result.filters_rewritten == 1
    assert completed.result.versions_created == 1
    with connection() as conn:
        versions = conn.execute(
            "SELECT id, parent_version_id, name, body, created_by FROM project_versions "
            "WHERE project_id = %s ORDER BY created_at",
            (project_id,),
        ).fetchall()
        active = conn.execute("SELECT active_version_id FROM projects WHERE id = %s", (project_id,)).fetchone()
    assert len(versions) == 2
    assert versions[0]["id"] == original_version_id
    assert versions[0]["body"]["tables"]["project_frames"][0]["manufacturer"] == "Old"
    assert versions[1]["parent_version_id"] == original_version_id
    assert versions[1]["name"] == "Catalog rename: Old → New"
    assert versions[1]["created_by"] == user.id
    assert versions[1]["body"]["tables"]["project_frames"][0]["manufacturer"] == "New"
    assert active is not None and active["active_version_id"] == versions[1]["id"]

    rerun = run_job(job.id)
    assert rerun.result == completed.result
    with connection() as conn:
        count = conn.execute(
            "SELECT count(*) AS count FROM project_versions WHERE project_id = %s", (project_id,)
        ).fetchone()
    assert count is not None and count["count"] == 2


def test_preview_counts_active_project_documents_that_need_rewrite(clean_document_tables: None) -> None:
    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    _insert_project(_body(), user.id)

    assert (
        preview_cascade(
            catalog_table="frame_types",
            field_key="manufacturer",
            operations=_rename(),
        )
        == 1
    )


def test_job_rewrites_existing_draft_and_bumps_etag_without_new_version(
    clean_document_tables: None,
) -> None:
    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    project_id, version_id = _insert_project(_body(), user.id)
    body = _body()
    original_draft_etag = next_draft_etag(body)
    with transaction() as conn:
        document_repository.upsert_draft(
            conn,
            version_id,
            user.id,
            body,
            document_etag(body),
            original_draft_etag,
        )
    job = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )

    completed = run_job(job.id)

    assert completed.result.drafts_rewritten == 1
    assert completed.result.versions_created == 0
    with connection() as conn:
        draft = document_repository.get_draft(conn, version_id, user.id)
        count = conn.execute(
            "SELECT count(*) AS count FROM project_versions WHERE project_id = %s", (project_id,)
        ).fetchone()
    assert draft is not None
    assert draft["draft_etag"] != original_draft_etag
    assert draft["body"]["tables"]["project_frames"][0]["manufacturer"] == "New"
    assert count is not None and count["count"] == 1


def test_job_leaves_historical_version_drafts_untouched(clean_document_tables: None) -> None:
    """A relabel changes the current working surface, never version history."""

    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    project_id, historical_version_id = _insert_project(_body(), user.id)
    historical_draft = _body()
    current_body = _body()
    current_serialized = enforce_document_body_size(current_body)
    with transaction() as conn:
        document_repository.upsert_draft(
            conn,
            historical_version_id,
            user.id,
            historical_draft,
            document_etag(historical_draft),
            next_draft_etag(historical_draft),
        )
        document_repository.insert_version_from_body(
            conn,
            project_id,
            historical_version_id,
            user.id,
            "Current",
            "working",
            False,
            current_body,
            current_serialized.size_bytes,
            serialized_body=current_serialized,
        )

    job = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )
    completed = run_job(job.id)

    with connection() as conn:
        untouched = document_repository.get_draft(conn, historical_version_id, user.id)
    assert completed.status == "completed"
    assert completed.result.versions_created == 1
    assert untouched is not None
    assert untouched["body"]["tables"]["project_frames"][0]["manufacturer"] == "Old"


def test_create_job_rejects_empty_operations(clean_document_tables: None) -> None:
    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    with pytest.raises(ValueError, match="at least one operation"):
        create_job(
            catalog_table="frame_types",
            field_key="manufacturer",
            operations=[],
            created_by=user.id,
        )


def test_unresolved_job_blocks_every_option_edit(clean_document_tables: None) -> None:
    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )

    with transaction() as conn, pytest.raises(HTTPException) as error:
        begin_option_edit(conn, "frame_types")

    assert error.value.status_code == 409
    assert isinstance(error.value.detail, dict)
    assert error.value.detail["error_code"] == "catalog_option_cascade_running"


def test_unresolved_job_is_available_to_a_returning_catalog_editor(clean_document_tables: None) -> None:
    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    created = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )

    unresolved = get_unresolved_job("frame_types")

    assert unresolved is not None
    assert unresolved.id == created.id
    assert unresolved.status == "pending"


def test_expired_running_job_becomes_retryable(clean_document_tables: None) -> None:
    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    job = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )
    with transaction() as conn:
        conn.execute(
            """
            UPDATE catalog_option_jobs
            SET status = 'running', heartbeat_at = now() - INTERVAL '6 minutes'
            WHERE id = %(job_id)s
            """,
            {"job_id": job.id},
        )

    recovered = get_job(job.id)
    assert recovered is not None
    assert recovered.status == "failed"
    assert recovered.error == "Catalog cascade worker lease expired; retry the job."
    assert run_job(job.id).status == "completed"


@pytest.mark.parametrize(("age", "expected"), [("6 minutes", "failed"), ("4 minutes", "pending")])
def test_job_that_never_started_becomes_retryable(clean_document_tables: None, age: str, expected: str) -> None:
    """The API can stop after a rename is saved but before its background task runs."""

    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    job = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )
    with transaction() as conn:
        conn.execute(
            "UPDATE catalog_option_jobs SET created_at = now() - %s::interval WHERE id = %s",
            (age, job.id),
        )

    unresolved = get_unresolved_job("frame_types")

    assert unresolved is not None
    assert unresolved.status == expected
    assert unresolved.error == ("Catalog cascade never started; retry the job." if expected == "failed" else None)
    # A task that was only slow to start still completes the job.
    assert run_job(job.id).status == "completed"


class _ProcessStopped(BaseException):
    """Stands in for the API process dying, which no ``except Exception`` can handle."""


def _expire(job_id: str) -> None:
    with transaction() as conn:
        conn.execute(
            "UPDATE catalog_option_jobs SET heartbeat_at = now() - INTERVAL '6 minutes' WHERE id = %s", (job_id,)
        )
    expired = get_job(job_id)
    assert expired is not None and expired.status == "failed"


def _active_manufacturers(project_id: UUID) -> list[str | None]:
    """The project's catalog-linked frame manufacturers, from its active version."""

    with connection() as conn:
        row = conn.execute(
            "SELECT v.body FROM projects p JOIN project_versions v ON v.id = p.active_version_id WHERE p.id = %s",
            (project_id,),
        ).fetchone()
    assert row is not None
    frames = row["body"]["tables"]["project_frames"]
    return [frame["manufacturer"] for frame in frames if frame["catalog_origin"] is not None]


def test_interrupted_chained_rename_moves_each_label_once(
    clean_document_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rewrite whose result was never saved must not be there for Retry to rewrite again (#191)."""

    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    body = _body()
    body.tables.project_frames[2].manufacturer = "New"
    project_id, _ = _insert_project(body, user.id)
    job = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=[*_rename(), CatalogOptionOperation(kind="rename", old_label="New", new_label="Final")],
        created_by=user.id,
    )

    def stop(*args: object, **kwargs: object) -> None:
        raise _ProcessStopped

    with monkeypatch.context() as patch:
        patch.setattr(option_jobs_repository, "save_project_result", stop)
        with pytest.raises(_ProcessStopped):
            run_job(job.id)
    _expire(job.id)
    retried = run_job(job.id)

    assert (retried.status, retried.result.refs_rewritten) == ("completed", 2)
    assert _active_manufacturers(project_id) == ["New", "Final"]


@pytest.mark.parametrize("retry_finished", [False, True])
def test_stalled_run_stops_once_a_retry_has_claimed_its_job(
    clean_document_tables: None, monkeypatch: pytest.MonkeyPatch, retry_finished: bool
) -> None:
    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    project_id, _ = _insert_project(_body(), user.id)
    job = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )
    real_process_project = option_jobs_service._process_project
    after_retry: list[CatalogOptionJob | None] = []

    def resume_after_retry(*args: Any, **kwargs: Any) -> CatalogOptionProjectResult:
        monkeypatch.setattr(option_jobs_service, "_process_project", real_process_project)
        _expire(job.id)
        if retry_finished:
            run_job(job.id)
        else:
            with transaction() as conn:
                assert option_jobs_repository.claim_job(conn, job.id) is not None
        after_retry.append(get_job(job.id))
        return real_process_project(*args, **kwargs)

    monkeypatch.setattr(option_jobs_service, "_process_project", resume_after_retry)

    stalled = run_job(job.id)

    assert after_retry[0] is not None
    assert after_retry[0].status == ("completed" if retry_finished else "running")
    # The stalled run changed neither the job nor the project.
    assert stalled == after_retry[0] == get_job(job.id)
    assert _active_manufacturers(project_id) == (["New", "Custom"] if retry_finished else ["Old", "Custom"])


def test_stalled_run_holding_a_project_does_not_block_its_replacement(clean_document_tables: None) -> None:
    """The replacement holds the job row the stalled run needs next, so waiting here would deadlock."""

    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    project_id, _ = _insert_project(_body(), user.id)
    job = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )

    with transaction() as stalled, transaction() as replacement:
        assert option_jobs_repository.get_project_for_update(stalled, project_id) is not None
        replacement.execute("SET LOCAL lock_timeout = '1s'")
        option_jobs_repository.register_projects(replacement, job.id, [{"id": project_id, "name": "Project"}])
        assert option_jobs_repository.claim_project(replacement, job.id, project_id)


def test_result_that_was_saved_is_not_overwritten_by_a_late_error(
    clean_document_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The connection can drop after a commit lands but before the run hears that it did."""

    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    project_id, _ = _insert_project(_body(), user.id)
    job = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )
    real_transaction = option_jobs_service.transaction
    real_process_project = option_jobs_service._process_project
    rewritten: list[UUID] = []

    @contextmanager
    def drop_after_rewrite_commits() -> Iterator[Connection[Any]]:
        with real_transaction() as conn:
            yield conn
        if len(rewritten) == 1:
            rewritten.append(project_id)
            raise OperationalError("connection lost")

    def record_rewrite(*args: Any, **kwargs: Any) -> CatalogOptionProjectResult:
        rewritten.append(project_id)
        return real_process_project(*args, **kwargs)

    monkeypatch.setattr(option_jobs_service, "transaction", drop_after_rewrite_commits)
    monkeypatch.setattr(option_jobs_service, "_process_project", record_rewrite)

    finished = run_job(job.id)

    assert (finished.status, finished.processed_projects) == ("completed", 1)
    assert [result.status for result in finished.project_results] == ["completed"]
    assert _active_manufacturers(project_id) == ["New", "Custom"]


def test_saved_result_renews_the_lease_from_when_it_was_saved(clean_document_tables: None) -> None:
    """The rewrite can wait for a lock, and ``now()`` is when its transaction began."""

    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    project_id, _ = _insert_project(_body(), user.id)
    job = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )
    with transaction() as conn:
        option_jobs_repository.claim_job(conn, job.id)
        option_jobs_repository.register_projects(conn, job.id, [{"id": project_id, "name": "Project"}])
        option_jobs_repository.claim_project(conn, job.id, project_id)
        option_jobs_repository.save_project_result(
            conn,
            job_id=job.id,
            project_result=CatalogOptionProjectResult(
                project_id=project_id, project_name="Project", status="completed"
            ),
            totals=CatalogOptionCascadeTotals(),
        )
        row = conn.execute(
            """
            SELECT job.heartbeat_at > now() AS lease_is_late, project.finished_at > now() AS finish_is_late
            FROM catalog_option_jobs job
            JOIN catalog_option_job_projects project ON project.job_id = job.id
            WHERE job.id = %s
            """,
            (job.id,),
        ).fetchone()
    assert row == {"lease_is_late": True, "finish_is_late": True}


def test_job_that_stops_on_an_error_keeps_the_totals_it_reached(
    clean_document_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    _insert_project(_body("2426"), user.id)
    _insert_project(_body("2427"), user.id)
    job = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )
    real_claim_project = option_jobs_repository.claim_project
    claims: list[UUID] = []

    def fail_second_claim(conn: Connection[Any], job_id: str, project_id: UUID) -> bool:
        claims.append(project_id)
        if len(claims) == 2:
            raise OperationalError("connection lost")
        return real_claim_project(conn, job_id, project_id)

    monkeypatch.setattr(option_jobs_repository, "claim_project", fail_second_claim)

    failed = run_job(job.id)

    assert (failed.status, failed.error) == ("failed", "connection lost")
    assert (failed.result.projects_touched, failed.result.refs_rewritten) == (1, 1)


def test_retry_completes_when_its_failed_project_was_deleted(
    clean_document_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise the job fails on every retry and blocks its catalog (#196)."""

    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    project_id, _ = _insert_project(_body(), user.id)
    job = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )

    def fail(*args: object, **kwargs: object) -> None:
        raise ValueError("bad document")

    with monkeypatch.context() as patch:
        patch.setattr(option_jobs_service, "rewrite_document_options", fail)
        assert run_job(job.id).status == "failed"
    with transaction() as conn:
        conn.execute("UPDATE projects SET deleted_at = now() WHERE id = %s", (project_id,))

    retried = run_job(job.id)

    assert (retried.status, retried.result.failures) == ("completed", 0)
    assert [(result.status, result.error) for result in retried.project_results] == [("completed", None)]
    assert get_unresolved_job("frame_types") is None


def test_retry_closes_an_interrupted_project_that_no_longer_matches(
    clean_document_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = create_or_update_user(email="ed@example.com", display_name="Ed", password="password")
    project_id, version_id = _insert_project(_body(), user.id)
    job = create_job(
        catalog_table="frame_types",
        field_key="manufacturer",
        operations=_rename(),
        created_by=user.id,
    )

    def stop(*args: object, **kwargs: object) -> None:
        raise _ProcessStopped

    with monkeypatch.context() as patch:
        patch.setattr(option_jobs_service, "_process_project", stop)
        with pytest.raises(_ProcessStopped):
            run_job(job.id)
    _expire(job.id)
    relabelled = _body()
    relabelled.tables.project_frames = []
    relabelled.tables.manufacturer_filters = None
    with transaction() as conn:
        document_repository.upsert_draft(
            conn,
            version_id,
            user.id,
            relabelled,
            document_etag(relabelled),
            next_draft_etag(relabelled),
        )

    retried = run_job(job.id)

    assert (retried.status, retried.processed_projects) == ("completed", 1)
    assert [(result.project_id, result.status) for result in retried.project_results] == [(project_id, "completed")]
