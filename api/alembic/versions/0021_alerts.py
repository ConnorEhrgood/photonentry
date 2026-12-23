"""Telling a site's admins what needs someone (audit 2026-12-22, ENT-9), and each door's newest state in a table of its own (ENT-16)

Revision ID: 0021
Revises: 0020

- **site_alert:** what is wrong at a site now and what was, and who has been mailed about it (app/alerts.py). Read by everyone at the site and by
  the PhotonConsole feed; written by the worker only.
- **alert_cursor:** how far the worker has read each controller's events. **link_heartbeat:** since when the link service has been up, so that
  our own outage is not reported as every controller being offline.
- **door_state:** the newest mode, position, alarm and tamper state each controller reported for each door. The PhotonConsole feed used to read
  every event an organization ever had to find it. Filled here from the events, then kept by the link as events arrive.

Additive only: the release before this one keeps working (it does not fill door_state: deploy the API and the worker together).
"""
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

TABLES = """
CREATE TABLE site_alert (
  id uuid PRIMARY KEY, tenant_id uuid NOT NULL, site_id uuid NOT NULL, kind varchar(20) NOT NULL, subject varchar(120) NOT NULL,
  title varchar(300) NOT NULL, detail text NOT NULL DEFAULT '', since timestamptz NOT NULL, opened_at timestamptz NOT NULL, closed_at timestamptz,
  notified_at timestamptz, notified_to jsonb NOT NULL DEFAULT '[]', closed_notified_at timestamptz, closed_notified_to jsonb NOT NULL DEFAULT '[]');
CREATE UNIQUE INDEX uq_site_alert_open ON site_alert (site_id, kind, subject) WHERE closed_at IS NULL;
CREATE INDEX ix_site_alert_tenant_id ON site_alert (tenant_id);
CREATE TABLE alert_cursor (controller_id uuid PRIMARY KEY, tenant_id uuid NOT NULL, seq bigint NOT NULL DEFAULT 0);
CREATE INDEX ix_alert_cursor_tenant_id ON alert_cursor (tenant_id);
CREATE TABLE link_heartbeat (id integer PRIMARY KEY DEFAULT 1 CHECK (id = 1), at timestamptz NOT NULL, since timestamptz NOT NULL);
CREATE TABLE door_state (
  controller_id uuid NOT NULL, door varchar(64) NOT NULL, topic varchar(200) NOT NULL, tenant_id uuid NOT NULL, site_id uuid NOT NULL,
  data jsonb NOT NULL DEFAULT '{}', seq bigint NOT NULL, occurred_at timestamptz NOT NULL, PRIMARY KEY (controller_id, door, topic));
CREATE INDEX ix_door_state_tenant_id ON door_state (tenant_id)
"""
ANYONE = "site_id IN (SELECT en_sites_with(ARRAY['viewer', 'operator', 'admin', 'owner']))"
BACKFILL = (
    "INSERT INTO door_state (controller_id, door, topic, tenant_id, site_id, data, seq, occurred_at) "
    "SELECT DISTINCT ON (controller_id, left(source->>'DoorToken', 64), topic) controller_id, left(source->>'DoorToken', 64), topic, tenant_id, "
    "site_id, data, seq, occurred_at FROM door_event WHERE source ? 'DoorToken' AND topic IN ('Door/State/DoorMode', 'Door/State/DoorPhysicalState', "
    "'Door/State/DoorAlarm', 'Door/State/DoorTamper') ORDER BY controller_id, left(source->>'DoorToken', 64), topic, seq DESC")


def upgrade() -> None:
    for statement in TABLES.split(";"):
        op.execute(statement)
    op.execute(BACKFILL)
    for table in ("site_alert", "alert_cursor", "link_heartbeat", "door_state"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO entry_system")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f'CREATE POLICY "{table}_system" ON {table} FOR ALL TO entry_system USING (true) WITH CHECK (true)')
    for table in ("site_alert", "door_state"):
        op.execute(f"GRANT SELECT ON {table} TO entry_app")
        op.execute(f'CREATE POLICY "{table}_read" ON {table} FOR SELECT TO entry_app USING ({ANYONE})')
        op.execute(f'CREATE POLICY "{table}_feed" ON {table} FOR SELECT TO entry_app USING (tenant_id = en_feed_tenant())')


def downgrade() -> None:
    op.execute("DROP TABLE site_alert, alert_cursor, link_heartbeat, door_state")
