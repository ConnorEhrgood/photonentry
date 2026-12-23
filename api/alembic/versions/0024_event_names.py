"""The event log as evidence (audit 2026-12-22, ENT-16): the door's and the person's names as they were when the event arrived

Revision ID: 0024
Revises: 0023

- `door_event.door_name`: the door's name then.
- **door_event_person:** who it was, by the name they had then: renaming or removing somebody does not change what the log says. A table of its own
  because names are not for everybody who sees events (operators and up), and never for the PhotonConsole feed.
- The system's login can no longer change an event, only add one (and delete, for the demo organization's 45 days).

Events from before get the names there are now, where there are any. Additive; the release before this one keeps working (it stores no names).
"""
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

NAMED = "site_id IN (SELECT en_sites_with(ARRAY['operator', 'admin', 'owner']))"


def upgrade() -> None:
    op.execute("ALTER TABLE door_event ADD COLUMN door_name varchar(64) NOT NULL DEFAULT ''")
    op.execute("CREATE TABLE door_event_person (controller_id uuid NOT NULL, seq bigint NOT NULL, tenant_id uuid NOT NULL, site_id uuid NOT NULL, "
               "cardholder_id uuid NOT NULL, name varchar(128) NOT NULL, PRIMARY KEY (controller_id, seq))")
    op.execute("CREATE INDEX ix_door_event_person_tenant_id ON door_event_person (tenant_id)")
    op.execute("CREATE INDEX ix_door_event_person_who ON door_event_person (site_id, cardholder_id)")
    op.execute("INSERT INTO door_event_person (controller_id, seq, tenant_id, site_id, cardholder_id, name) "
               "SELECT e.controller_id, e.seq, e.tenant_id, e.site_id, h.id, h.name FROM door_event e "
               "JOIN cardholder h ON h.tenant_id = e.tenant_id AND e.data->>'CredentialHolderName' = 'pe-u-' || h.id::text")
    op.execute("GRANT SELECT, INSERT, DELETE ON door_event_person TO entry_system")
    op.execute("GRANT SELECT ON door_event_person TO entry_app")
    op.execute("ALTER TABLE door_event_person ENABLE ROW LEVEL SECURITY")
    op.execute('CREATE POLICY "door_event_person_system" ON door_event_person FOR ALL TO entry_system USING (true) WITH CHECK (true)')
    op.execute(f'CREATE POLICY "door_event_person_read" ON door_event_person FOR SELECT TO entry_app USING ({NAMED})')
    op.execute("REVOKE UPDATE ON door_event FROM entry_system")


def downgrade() -> None:
    op.execute("GRANT UPDATE ON door_event TO entry_system")
    op.execute("DROP TABLE door_event_person")
    op.execute("ALTER TABLE door_event DROP COLUMN door_name")
