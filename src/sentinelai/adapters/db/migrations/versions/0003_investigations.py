"""Investigations: frozen evidence bundles and evidence-cited reports.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-02

Lean MVP increment 5. Same discipline as 0001/0002:
- Tenant-scoped with RLS ENABLED + FORCED and a composite foreign key to incidents.
- The evidence bundle and its manifest hash are immutable after insert. No role has UPDATE
  on those columns (authority matrix: `update_columns`), so a report can never be re-pointed
  at different evidence.
Grants are frozen output of `sentinelai db grants-sql --table investigations`.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None

TABLE_SQL = """
CREATE TABLE investigations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  incident_id uuid NOT NULL,
  status text NOT NULL DEFAULT 'running'
    CHECK (status IN ('running', 'completed', 'failed')),
  outcome text,
  mode text NOT NULL CHECK (mode IN ('llm', 'deterministic')),
  provider text, model text,
  bundle jsonb NOT NULL,
  bundle_sha256 char(64) NOT NULL CHECK (bundle_sha256 ~ '^[0-9a-f]{64}$'),
  report jsonb, report_md text,
  usage jsonb NOT NULL DEFAULT '{}',
  error text,
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, incident_id) REFERENCES incidents (tenant_id, id))
"""

GRANTS_SQL = """
REVOKE ALL ON TABLE investigations FROM PUBLIC
GRANT SELECT ON TABLE investigations TO r_api
GRANT SELECT, INSERT ON TABLE investigations TO r_orch
GRANT UPDATE (status, outcome, mode, provider, model, report, report_md, usage, finished_at, error) ON TABLE investigations TO r_orch
GRANT SELECT ON TABLE investigations TO r_readonly
"""  # noqa: E501


def _run(*statements: str) -> None:
    for statement in statements:
        op.execute(statement)


def upgrade() -> None:
    _run(
        "SET LOCAL ROLE sentinel_owner",
        TABLE_SQL,
        "CREATE INDEX investigations_incident ON investigations (tenant_id, incident_id, "
        "started_at DESC)",
        "ALTER TABLE investigations ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE investigations FORCE ROW LEVEL SECURITY",
        "CREATE POLICY tenant_isolation ON investigations "
        "USING (tenant_id = current_tenant()) WITH CHECK (tenant_id = current_tenant())",
        *(line for line in GRANTS_SQL.strip().splitlines() if line.strip()),
        "RESET ROLE",
    )


def downgrade() -> None:
    _run("DROP TABLE IF EXISTS investigations")
