"""Leaving is always possible (audit 2026-12-22, ENT-1, ENT-5, ENT-7): how people leave through a door, on its sign-off; the doors a lockdown
left alone, and why; doors added to a lockdown that is on; the owner's override as a command of its own; a controller on its way out of
service, which still takes its last (empty) settings

Revision ID: 0019
Revises: 0018
"""
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

OPERATOR_SITES = "site_id IN (SELECT en_sites_with(ARRAY['operator', 'admin', 'owner']))"
KINDS = "'access', 'lock', 'unlock', 'lockdown', 'lockdown_release'"
STATES = "'pending', 'claimed', 'disabled'"


def _check(table: str, column: str, values: str) -> None:
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {table}_{column}_check")
    op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {table}_{column}_check CHECK ({column} IN ({values}))")


def _change_policy(check: str) -> None:
    op.execute('DROP POLICY IF EXISTS "lockdown_change" ON lockdown')
    op.execute(f'CREATE POLICY "lockdown_change" ON lockdown FOR UPDATE TO entry_app USING ({OPERATOR_SITES}) WITH CHECK ({OPERATOR_SITES} AND {check})')


def upgrade() -> None:
    op.execute("ALTER TABLE commissioning ADD COLUMN exit_path varchar(12) NOT NULL DEFAULT '' "
               "CHECK (exit_path IN ('', 'mechanical', 'power_cut', 'controller'))")
    op.execute("ALTER TABLE lockdown ADD COLUMN skipped jsonb NOT NULL DEFAULT '[]'")
    op.execute("GRANT UPDATE (door_ids, start_commands, skipped, whole_site) ON lockdown TO entry_app")      # doors added while it is on
    _change_policy("(ended_by = en_pid() OR ended_at IS NULL)")
    _check("link_command", "kind", KINDS + ", 'override_access'")
    _check("controller", "state", STATES + ", 'retiring'")


def downgrade() -> None:
    op.execute("UPDATE controller SET state = 'disabled' WHERE state = 'retiring'")
    _check("controller", "state", STATES)
    op.execute("DELETE FROM link_command WHERE kind = 'override_access'")
    _check("link_command", "kind", KINDS)
    _change_policy("ended_by = en_pid()")
    op.execute("REVOKE UPDATE (door_ids, start_commands, skipped, whole_site) ON lockdown FROM entry_app")
    op.execute("ALTER TABLE lockdown DROP COLUMN skipped")
    op.execute("ALTER TABLE commissioning DROP COLUMN exit_path")
