"""Allow the user-token-only project:create scope without rewriting rows.

Revision ID: 20261202_0015
Revises: 20260909_0014
Create Date: 2026-12-02

`project:create` lets a user-scoped agent token create projects owned by its
issuer. It is never valid on a project-scoped token, so a second CHECK pins it
to rows whose `project_id` is null. Device authorizations always redeem into
user-scoped tokens and need only the allowed-values change. Existing grants
are untouched and do not gain the scope.

Downgrade revokes new-scope grants by deleting them before restoring the old
constraints, as 20260909_0014 does for catalog:read.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20261202_0015"
down_revision: str | None = "20260909_0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

USER_ONLY_CONSTRAINT = "ck_mcp_tokens_project_create_user_only"


def _replace_constraints(*, project_create: bool) -> None:
    scopes = (
        "'project:read'::text, 'project:write'::text, 'asset:read'::text, 'asset:write'::text, 'catalog:read'::text"
    )
    if project_create:
        scopes += ", 'project:create'::text"
    for table in ("mcp_tokens", "mcp_device_authorizations"):
        constraint = f"ck_{table}_scopes_allowed"
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {constraint}")
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {constraint} CHECK (scopes <@ ARRAY[{scopes}])")


def upgrade() -> None:
    _replace_constraints(project_create=True)
    op.execute(
        f"ALTER TABLE mcp_tokens ADD CONSTRAINT {USER_ONLY_CONSTRAINT} "
        "CHECK (project_id IS NULL OR NOT ('project:create' = ANY(scopes)))"
    )


def downgrade() -> None:
    op.execute(f"ALTER TABLE mcp_tokens DROP CONSTRAINT {USER_ONLY_CONSTRAINT}")
    op.execute("DELETE FROM mcp_device_authorizations WHERE 'project:create' = ANY(scopes)")
    op.execute("DELETE FROM mcp_tokens WHERE 'project:create' = ANY(scopes)")
    _replace_constraints(project_create=False)
