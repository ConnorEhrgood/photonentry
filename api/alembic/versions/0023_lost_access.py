"""A cardholder whose PhotonID person lost their access to PhotonEntry (audit 2026-12-22, PID-12): when, what the directory said about it, and
whether PhotonEntry suspended them for it

Revision ID: 0023
Revises: 0022

Additive only: the release before this one keeps working (it suspends the cards at once, as it did).
"""
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE cardholder ADD COLUMN access_lost_at timestamptz, ADD COLUMN access_lost_why varchar(10) NOT NULL DEFAULT '' "
               "CHECK (access_lost_why IN ('', 'unknown', 'app_only', 'kept')), ADD COLUMN access_asked_at timestamptz, "
               "ADD COLUMN suspended_why varchar(10) NOT NULL DEFAULT '' CHECK (suspended_why IN ('', 'left', 'app_access'))")
    op.execute("CREATE INDEX ix_cardholder_person_id ON cardholder (person_id) WHERE person_id IS NOT NULL")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_cardholder_person_id")
    op.execute("ALTER TABLE cardholder DROP COLUMN access_lost_at, DROP COLUMN access_lost_why, DROP COLUMN access_asked_at, DROP COLUMN suspended_why")
