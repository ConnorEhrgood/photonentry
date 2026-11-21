"""Removals reach the doors without a publish (audit 2026-11-17, ENT-A-2): sites whose new settings could not be stored yet

Revision ID: 0016
Revises: 0015

Only the system writes it (app/revocation.py, in the API after a removal and in the worker); people read their sites' rows, so the app can say
"not yet at the doors".
"""
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

MY_SITES = "site_id IN (SELECT en_sites_with(ARRAY['viewer', 'operator', 'admin', 'owner']))"
ADMIN_SITES = "site_id IN (SELECT en_sites_with(ARRAY['admin', 'owner']))"


def upgrade() -> None:
    op.execute("CREATE TABLE pending_republish (site_id uuid PRIMARY KEY, tenant_id uuid NOT NULL, since timestamptz NOT NULL DEFAULT now(), "
               "error text NOT NULL DEFAULT '')")
    op.execute("CREATE INDEX ix_pending_republish_tenant_id ON pending_republish (tenant_id)")
    op.execute("GRANT SELECT, DELETE ON pending_republish TO entry_app")         # an admin's publish stores everything: nothing left waiting
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON pending_republish TO entry_system")
    op.execute("ALTER TABLE pending_republish ENABLE ROW LEVEL SECURITY")
    op.execute('CREATE POLICY "pending_republish_system" ON pending_republish FOR ALL TO entry_system USING (true) WITH CHECK (true)')
    op.execute(f'CREATE POLICY "pending_republish_read" ON pending_republish FOR SELECT TO entry_app USING ({MY_SITES})')
    op.execute(f'CREATE POLICY "pending_republish_remove" ON pending_republish FOR DELETE TO entry_app USING ({ADMIN_SITES})')


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS pending_republish")
