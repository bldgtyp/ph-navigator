"""Allow the user-token-only catalog:write scope without rewriting rows.

Revision ID: 20261227_0017
Revises: 20261210_0016
Create Date: 2026-12-27

`catalog:write` lets a user-scoped agent token import rows into the shared
material, frame, and glazing catalogs. Like `project:create` it is never valid
on a project-scoped token, so a CHECK pins it to rows whose `project_id` is
null. Existing grants are untouched and do not gain the scope.

Downgrade revokes new-scope grants by deleting them before restoring the old
constraints, as 20261202_0015 does for project:create.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20261227_0017"
down_revision: str | None = "20261210_0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

USER_ONLY_CONSTRAINT = "ck_mcp_tokens_catalog_write_user_only"


def _replace_constraints(*, catalog_write: bool) -> None:
    scopes = (
        "'project:read'::text, 'project:write'::text, 'asset:read'::text, 'asset:write'::text, "
        "'catalog:read'::text, 'project:create'::text"
    )
    if catalog_write:
        scopes += ", 'catalog:write'::text"
    for table in ("mcp_tokens", "mcp_device_authorizations"):
        constraint = f"ck_{table}_scopes_allowed"
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {constraint}")
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {constraint} CHECK (scopes <@ ARRAY[{scopes}])")


def upgrade() -> None:
    _replace_constraints(catalog_write=True)
    op.execute(
        f"ALTER TABLE mcp_tokens ADD CONSTRAINT {USER_ONLY_CONSTRAINT} "
        "CHECK (project_id IS NULL OR NOT ('catalog:write' = ANY(scopes)))"
    )


def downgrade() -> None:
    op.execute(f"ALTER TABLE mcp_tokens DROP CONSTRAINT {USER_ONLY_CONSTRAINT}")
    op.execute("DELETE FROM mcp_device_authorizations WHERE 'catalog:write' = ANY(scopes)")
    op.execute("DELETE FROM mcp_tokens WHERE 'catalog:write' = ANY(scopes)")
    _replace_constraints(catalog_write=False)
