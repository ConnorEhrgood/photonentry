"""An intercom's secrets can be made new (audit 2026-11-17, ENT-B-2): the previous provisioning address keeps working for a week, so the
intercom can fetch the settings that move it to the new one

Revision ID: 0017
Revises: 0016
"""
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE intercom ADD COLUMN provision_prev_hash varchar(64), ADD COLUMN provision_prev_until timestamptz, "
               "ADD COLUMN rotated_at timestamptz")
    op.execute("CREATE UNIQUE INDEX ix_intercom_provision_prev_hash ON intercom (provision_prev_hash) WHERE provision_prev_hash IS NOT NULL")
    op.execute("GRANT UPDATE (relay_secret_sealed, admin_password_sealed, provision_token_sealed, provision_token_hash, provision_prev_hash, "
               "provision_prev_until, rotated_at) ON intercom TO entry_app")


def downgrade() -> None:
    op.execute("ALTER TABLE intercom DROP COLUMN provision_prev_hash, DROP COLUMN provision_prev_until, DROP COLUMN rotated_at")
