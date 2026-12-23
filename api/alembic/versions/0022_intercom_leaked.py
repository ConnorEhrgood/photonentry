"""An intercom whose setup address or passwords were seen by someone (audit 2026-12-22, ENT-12; ENT-B-2 of November)

Revision ID: 0022
Revises: 0021

- `admin_password_prev_sealed`: the password its web page still takes until it has fetched the new settings: the installer needs it to type a new
  address in.
- `sip_seen_at`: its phone password was seen and is still in use. Cleared when a new one arrives.
- `own_network`: the installer says that it is on a network of its own (its opening key crosses the local network unencrypted).

Additive only: the release before this one keeps working.
"""
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE intercom ADD COLUMN admin_password_prev_sealed text NOT NULL DEFAULT '', ADD COLUMN sip_seen_at timestamptz, "
               "ADD COLUMN own_network boolean NOT NULL DEFAULT false")
    op.execute("GRANT UPDATE (admin_password_prev_sealed, sip_seen_at, own_network) ON intercom TO entry_app")


def downgrade() -> None:
    op.execute("ALTER TABLE intercom DROP COLUMN admin_password_prev_sealed, DROP COLUMN sip_seen_at, DROP COLUMN own_network")
