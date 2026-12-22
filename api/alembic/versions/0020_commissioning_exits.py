"""What the installer tried before signing a door off (audit 2026-12-22, ENT-8): leaving with the power off, with the controller off and during
a lockdown; and why a record names another state than the site's address

Revision ID: 0020
Revises: 0018 (0019 is taken by the door and controller fixes of the same audit: point this at 0019 when both are merged)

The exit columns stay NULL on records signed before they were asked. Additive only: the release before this one keeps working.
"""
from alembic import op

revision = "0020"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE commissioning ADD COLUMN exit_power_off boolean, ADD COLUMN exit_controller_off boolean, "
               "ADD COLUMN exit_lockdown boolean, ADD COLUMN state_reason varchar(300) NOT NULL DEFAULT ''")


def downgrade() -> None:
    op.execute("ALTER TABLE commissioning DROP COLUMN exit_power_off, DROP COLUMN exit_controller_off, DROP COLUMN exit_lockdown, "
               "DROP COLUMN state_reason")
