"""Investigation transcripts: strict replay and resume without repeating model calls.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-15

- ``transcript``: the facts the run started from, every model call (request hash and result)
  and every sandbox call. It is written at insert and frozen like the bundle (no UPDATE
  grant). It lets ``sentinelai replay`` reproduce a report exactly (AT-WF-06), and lets a
  retried job resume an interrupted run without paying for its model calls twice (AT-WF-03).
- A failed run is stored too, with its partial transcript. It may not have a bundle yet, so
  bundle and hash become optional, but only for failed runs (CHECK constraint).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    for statement in (
        "SET LOCAL ROLE sentinel_owner",
        "ALTER TABLE investigations ADD COLUMN transcript jsonb NOT NULL DEFAULT '{}'",
        "ALTER TABLE investigations ALTER COLUMN bundle DROP NOT NULL",
        "ALTER TABLE investigations ALTER COLUMN bundle_sha256 DROP NOT NULL",
        "ALTER TABLE investigations ADD CONSTRAINT investigations_bundle_unless_failed "
        "CHECK (status = 'failed' OR (bundle IS NOT NULL AND bundle_sha256 IS NOT NULL))",
        "RESET ROLE",
    ):
        op.execute(statement)


def downgrade() -> None:
    for statement in (
        "DELETE FROM investigations WHERE bundle IS NULL",
        "ALTER TABLE investigations DROP CONSTRAINT IF EXISTS investigations_bundle_unless_failed",
        "ALTER TABLE investigations ALTER COLUMN bundle_sha256 SET NOT NULL",
        "ALTER TABLE investigations ALTER COLUMN bundle SET NOT NULL",
        "ALTER TABLE investigations DROP COLUMN IF EXISTS transcript",
    ):
        op.execute(statement)
