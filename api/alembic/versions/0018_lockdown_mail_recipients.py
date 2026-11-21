"""Who has been mailed about a lockdown, per notice (audit 2026-11-17, ENT-A-10): a mail service that fails partway no longer sends the
notice again to those who already had it

Revision ID: 0018
Revises: 0017
"""
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE lockdown ADD COLUMN start_notified_to jsonb NOT NULL DEFAULT '[]', ADD COLUMN end_notified_to jsonb NOT NULL DEFAULT '[]'")


def downgrade() -> None:
    op.execute("ALTER TABLE lockdown DROP COLUMN start_notified_to, DROP COLUMN end_notified_to")
