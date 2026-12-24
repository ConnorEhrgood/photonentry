"""The installer's lockdown test, before a door is signed off (review of ENT-1 and ENT-8, 2026-12-23): each test and what came of it, a site admin's
agreement to one at a door that is in use, and the test on the sign-off it was made for

Revision ID: 0026
Revises: 0025

- `lockdown_test`: started by admins at their sites, in their own name, at a door and a controller of that site (as 0024a does for commands); ended by
  whoever may end a lockdown; how it ended is the controller's word, written by the system only.
- `link_command`: the new command, and how long it lasts.

Additive only. The release before this one keeps working; its controllers refuse the new command, which then locks nothing.
"""
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

KINDS = "'access', 'lock', 'unlock', 'lockdown', 'lockdown_release', 'override_access'"
MY_SITES = "site_id IN (SELECT en_sites_with(ARRAY['viewer', 'operator', 'admin', 'owner']))"
OPERATOR_SITES = "site_id IN (SELECT en_sites_with(ARRAY['operator', 'admin', 'owner']))"
ADMIN_SITES = "site_id IN (SELECT en_sites_with(ARRAY['admin', 'owner']))"
OWN_DOOR = ("EXISTS (SELECT 1 FROM door d JOIN controller c ON c.id = d.controller_id WHERE d.id = lockdown_test.door_id AND c.id = lockdown_test.controller_id "
            "AND d.site_id = lockdown_test.site_id AND c.site_id = lockdown_test.site_id AND c.tenant_id = lockdown_test.tenant_id)")
TABLE = """
CREATE TABLE lockdown_test (
  id uuid PRIMARY KEY, tenant_id uuid NOT NULL, site_id uuid NOT NULL, door_id uuid NOT NULL, controller_id uuid NOT NULL, controller_door varchar(64) NOT NULL,
  exit_path varchar(12) NOT NULL CHECK (exit_path IN ('mechanical', 'power_cut')), seconds integer NOT NULL CHECK (seconds BETWEEN 1 AND 120),
  allowed_by varchar(200) NOT NULL DEFAULT '', command varchar(40) NOT NULL, started_by uuid NOT NULL, started_by_label varchar(200) NOT NULL,
  started_by_source varchar(10) NOT NULL DEFAULT 'direct', started_at timestamptz NOT NULL DEFAULT now(), end_command varchar(40) NOT NULL DEFAULT '',
  ended_at timestamptz, ended_why varchar(20) NOT NULL DEFAULT '', opened_after_s integer,
  got_out boolean, answered_at timestamptz, answered_by_label varchar(200) NOT NULL DEFAULT '')
"""


def _kinds(values: str) -> None:
    op.execute("ALTER TABLE link_command DROP CONSTRAINT IF EXISTS link_command_kind_check")
    op.execute(f"ALTER TABLE link_command ADD CONSTRAINT link_command_kind_check CHECK (kind IN ({values}))")


def upgrade() -> None:
    op.execute("ALTER TABLE link_command ADD COLUMN seconds integer")
    _kinds(KINDS + ", 'lockdown_test'")
    op.execute(TABLE)
    op.execute("CREATE INDEX ix_lockdown_test_tenant_id ON lockdown_test (tenant_id)")
    op.execute("CREATE INDEX ix_lockdown_test_door_id ON lockdown_test (door_id, started_at)")
    op.execute("CREATE INDEX ix_lockdown_test_open ON lockdown_test (site_id) WHERE ended_at IS NULL")
    op.execute("GRANT SELECT, INSERT, UPDATE (end_command, got_out, answered_at, answered_by_label) ON lockdown_test TO entry_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON lockdown_test TO entry_system")
    op.execute("ALTER TABLE lockdown_test ENABLE ROW LEVEL SECURITY")
    op.execute('CREATE POLICY "lockdown_test_system" ON lockdown_test FOR ALL TO entry_system USING (true) WITH CHECK (true)')
    op.execute(f'CREATE POLICY "lockdown_test_read" ON lockdown_test FOR SELECT TO entry_app USING ({MY_SITES})')
    op.execute(f'CREATE POLICY "lockdown_test_add" ON lockdown_test FOR INSERT TO entry_app WITH CHECK ({ADMIN_SITES} AND started_by = en_pid() AND {OWN_DOOR})')
    op.execute(f'CREATE POLICY "lockdown_test_change" ON lockdown_test FOR UPDATE TO entry_app USING ({OPERATOR_SITES}) WITH CHECK ({OPERATOR_SITES})')
    op.execute("ALTER TABLE door ADD COLUMN test_allowed_until timestamptz, ADD COLUMN test_allowed_by varchar(200) NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE commissioning ADD COLUMN lockdown_test_id uuid, ADD COLUMN exit_lockdown_how varchar(200) NOT NULL DEFAULT ''")


def downgrade() -> None:
    op.execute("ALTER TABLE commissioning DROP COLUMN lockdown_test_id, DROP COLUMN exit_lockdown_how")
    op.execute("ALTER TABLE door DROP COLUMN test_allowed_until, DROP COLUMN test_allowed_by")
    op.execute("DROP TABLE lockdown_test")
    op.execute("DELETE FROM link_command WHERE kind = 'lockdown_test'")
    _kinds(KINDS)
    op.execute("ALTER TABLE link_command DROP COLUMN seconds")
    # The release before this one knows no such reason, and would not show the site's lockdowns.
    op.execute("""UPDATE lockdown SET skipped = replace(skipped::text, '"test_failed"', '"exit_unknown"')::jsonb WHERE skipped::text LIKE '%"test_failed"%'""")
