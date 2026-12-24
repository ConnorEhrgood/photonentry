"""A command and a settings version belong to the controller they name (attack test of 2026-12-23)

Revision ID: 0024a
Revises: 0024

The link hands both out by controller id alone. The row rules checked the site the row names and the person, but not that the controller is at that
site: a route that forgot its own check could have let an admin of one organization open a door, or replace the settings, of another. Every route
checks it today; now the database does as well.

(0024a, because the branch feature/lockdown-followups has 0025 and on. With both merged, its first one follows this one.)
"""
from alembic import op

revision = "0024a"
down_revision = "0024"
branch_labels = None
depends_on = None

OPERATOR_SITES = "site_id IN (SELECT en_sites_with(ARRAY['operator', 'admin', 'owner']))"
ADMIN_SITES = "site_id IN (SELECT en_sites_with(ARRAY['admin', 'owner']))"
OLD = {"link_command": f"{OPERATOR_SITES} AND actor_person_id = en_pid()", "settings_version": f"{ADMIN_SITES} AND created_by = en_pid()"}


def _own_controller(table: str) -> str:
    return (f"EXISTS (SELECT 1 FROM controller c WHERE c.id = {table}.controller_id AND c.site_id = {table}.site_id "
            f"AND c.tenant_id = {table}.tenant_id)")


def _set(table: str, check: str) -> None:
    op.execute(f'DROP POLICY IF EXISTS "{table}_add" ON "{table}"')
    op.execute(f'CREATE POLICY "{table}_add" ON "{table}" FOR INSERT TO entry_app WITH CHECK ({check})')


def upgrade() -> None:
    for table, check in OLD.items():
        _set(table, f"{check} AND {_own_controller(table)}")


def downgrade() -> None:
    for table, check in OLD.items():
        _set(table, check)
