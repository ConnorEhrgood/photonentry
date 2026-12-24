"""HTTPS from an intercom to entry-link, switched on per intercom (audits ENT-B-2)

Revision ID: 0027
Revises: 0026

- `relay_tls`: `off` (the default, as before), `on` (encrypted), `pinned` (and the intercom accepts only its controller's certificate).
- `relay_tls_at`: since when it is so. `relay_tls_seen_at`: when its controller said that the intercom really came over HTTPS; written by the
  system only.

Additive only. Before going back to the release before this one, switch it off at every intercom and wait until each has fetched its settings: the
site's published settings name it, and the older release does not read them.
"""
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE intercom ADD COLUMN relay_tls varchar(6) NOT NULL DEFAULT 'off' CHECK (relay_tls IN ('off', 'on', 'pinned')), "
               "ADD COLUMN relay_tls_at timestamptz, ADD COLUMN relay_tls_seen_at timestamptz")
    op.execute("GRANT UPDATE (relay_tls, relay_tls_at) ON intercom TO entry_app")


def downgrade() -> None:
    op.execute("ALTER TABLE intercom DROP COLUMN relay_tls, DROP COLUMN relay_tls_at, DROP COLUMN relay_tls_seen_at")
