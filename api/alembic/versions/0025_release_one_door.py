"""One door out of a lockdown that is on (review of ENT-1 and ENT-7, 2026-12-23): who released it, when and why, and its release command

Revision ID: 0025
Revises: 0024a

`lockdown.released`: the doors taken out since it began, each with its commands; a door that goes back in leaves the list. The door is no longer
in `door_ids`. Additive only: the release before this one keeps working, but it knows nothing of these releases: do not go back while a lockdown
is on, or before every release is confirmed.
"""
from alembic import op

revision = "0025"
down_revision = "0024a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE lockdown ADD COLUMN released jsonb NOT NULL DEFAULT '[]'")
    op.execute("GRANT UPDATE (released) ON lockdown TO entry_app")


def downgrade() -> None:
    op.execute("ALTER TABLE lockdown DROP COLUMN released")
