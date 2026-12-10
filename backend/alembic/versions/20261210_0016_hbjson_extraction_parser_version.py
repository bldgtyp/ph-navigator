"""Record the parser versions behind a failed HBJSON extraction.

Revision ID: 20261210_0016
Revises: 20261202_0015
Create Date: 2026-12-10

A parse failure is permanent only for the parser that produced it (D-16).
`extraction_parser_version` holds the honeybee-core/-energy/-ph versions of
that parser; a failure recorded under other versions is retried on the next
model-data read. Existing failed rows have none, so each is retried once.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20261210_0016"
down_revision: str | None = "20261202_0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE project_hbjson_files ADD COLUMN extraction_parser_version text")


def downgrade() -> None:
    op.execute("ALTER TABLE project_hbjson_files DROP COLUMN extraction_parser_version")
