"""Site scope in row-level security (audit 2026-11-17, ENT-A-1 and ENT-A-7)

Revision ID: 0015
Revises: 0014

Two rules the API already applies, enforced again by the database:
- Organization-wide rows (the Guard, Vox and Console connections, the organization's own licenses, the audit trail) are for people whose role
  covers the **whole organization**: `en_tenants_all_with`, which counts only entries that cover every site. A site-limited admin is not an
  organization admin.
- A cardholder belongs to the sites of its access groups. It, and its cards and PINs, are changed only by someone who is an admin at every one of
  those sites, and read only by someone who reaches one of them (a cardholder with no groups is open to the organization's admins as before).
"""
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

ALL_WITH = (
    "CREATE FUNCTION en_tenants_all_with(roles text[]) RETURNS SETOF uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp "
    "AS $$ SELECT a.tenant_id FROM access a WHERE a.person_id = en_pid() AND (a.expires_at IS NULL OR a.expires_at > now()) AND ("
    "(a.role = ANY (roles) AND a.scope_all) OR EXISTS (SELECT 1 FROM jsonb_array_elements(a.others) o "
    "WHERE o->>'role' = ANY (roles) AND o->'scope'->>'type' = 'all')) $$")

ADMIN = "ARRAY['admin', 'owner']"
OPERATOR = "ARRAY['operator', 'admin', 'owner']"
ADMIN_TENANTS = f"tenant_id IN (SELECT en_tenants_with({ADMIN}))"
OPERATOR_TENANTS = f"tenant_id IN (SELECT en_tenants_with({OPERATOR}))"
ORG_ADMIN = f"tenant_id IN (SELECT en_tenants_all_with({ADMIN}))"
OWNERS = "tenant_id IN (SELECT en_tenants_all_with(ARRAY['owner']))"


def _outside(holder: str, roles: str) -> str:
    """The cardholder has an access group at a site where the person does not hold one of `roles`."""
    return (f"EXISTS (SELECT 1 FROM cardholder_group m WHERE m.cardholder_id = {holder} "
            f"AND m.site_id NOT IN (SELECT en_sites_with({roles})))")


def _inside_or_none(holder: str, roles: str) -> str:
    """The cardholder has no access group, or one at a site where the person holds one of `roles`."""
    return (f"(NOT EXISTS (SELECT 1 FROM cardholder_group m WHERE m.cardholder_id = {holder}) OR EXISTS (SELECT 1 FROM cardholder_group m "
            f"WHERE m.cardholder_id = {holder} AND m.site_id IN (SELECT en_sites_with({roles}))))")


HOLDER_WRITE = f"{ADMIN_TENANTS} AND NOT {_outside('cardholder.id', ADMIN)}"
CREDENTIAL_WRITE = f"{ADMIN_TENANTS} AND NOT {_outside('credential.cardholder_id', ADMIN)}"
WRITE_LICENSE = f"{ORG_ADMIN} OR partner_id IN (SELECT en_partners_staffed())"

# (table, policy, command, USING, WITH CHECK): each replaces the policy of that name.
NEW = [
    ("cardholder", "read", "SELECT", f"{OPERATOR_TENANTS} AND {_inside_or_none('cardholder.id', OPERATOR)}", None),
    ("cardholder", "change", "UPDATE", HOLDER_WRITE, HOLDER_WRITE),
    ("cardholder", "remove", "DELETE", HOLDER_WRITE, None),
    ("credential", "read", "SELECT", f"{ADMIN_TENANTS} AND {_inside_or_none('credential.cardholder_id', ADMIN)}", None),
    ("credential", "add", "INSERT", None, CREDENTIAL_WRITE),
    ("credential", "change", "UPDATE", CREDENTIAL_WRITE, CREDENTIAL_WRITE),
    ("credential", "remove", "DELETE", CREDENTIAL_WRITE, None),
    ("guard_link", "read", "SELECT", ORG_ADMIN, None),
    ("guard_link", "add", "INSERT", None, f"{ORG_ADMIN} AND created_by = en_pid()"),
    ("guard_link", "change", "UPDATE", ORG_ADMIN, ORG_ADMIN),
    ("guard_link", "remove", "DELETE", ORG_ADMIN, None),
    ("console_feed_token", "read", "SELECT", ORG_ADMIN, None),
    ("console_feed_token", "add", "INSERT", None, f"{ORG_ADMIN} AND created_by = en_pid()"),
    ("console_feed_token", "change", "UPDATE", ORG_ADMIN, ORG_ADMIN),
    ("vox_link", "read", "SELECT", ORG_ADMIN, None),
    ("vox_link", "add", "INSERT", None, f"{ORG_ADMIN} AND created_by = en_pid()"),
    ("vox_link", "change", "UPDATE", ORG_ADMIN, ORG_ADMIN),
    ("vox_link", "remove", "DELETE", ORG_ADMIN, None),
    ("license", "add", "INSERT", None, f"({WRITE_LICENSE}) AND created_by = en_pid()"),
    ("license", "change", "UPDATE", WRITE_LICENSE, WRITE_LICENSE),
    ("audit_log", "read", "SELECT", f"{OWNERS} OR (tenant_id IS NULL AND en_privileged())", None),
]

# What 0001, 0002, 0005 and 0007 made, for the downgrade.
OLD_HOLDER_WRITE = ADMIN_TENANTS
OLD_WRITE_LICENSE = f"{ADMIN_TENANTS} OR partner_id IN (SELECT en_partners_staffed())"
OLD = [
    ("cardholder", "read", "SELECT", OPERATOR_TENANTS, None),
    ("cardholder", "change", "UPDATE", ADMIN_TENANTS, ADMIN_TENANTS),
    ("cardholder", "remove", "DELETE", ADMIN_TENANTS, None),
    ("credential", "read", "SELECT", ADMIN_TENANTS, None),
    ("credential", "add", "INSERT", None, ADMIN_TENANTS),
    ("credential", "change", "UPDATE", ADMIN_TENANTS, ADMIN_TENANTS),
    ("credential", "remove", "DELETE", ADMIN_TENANTS, None),
    ("guard_link", "read", "SELECT", ADMIN_TENANTS, None),
    ("guard_link", "add", "INSERT", None, f"{ADMIN_TENANTS} AND created_by = en_pid()"),
    ("guard_link", "change", "UPDATE", ADMIN_TENANTS, ADMIN_TENANTS),
    ("guard_link", "remove", "DELETE", ADMIN_TENANTS, None),
    ("console_feed_token", "read", "SELECT", ADMIN_TENANTS, None),
    ("console_feed_token", "add", "INSERT", None, f"{ADMIN_TENANTS} AND created_by = en_pid()"),
    ("console_feed_token", "change", "UPDATE", ADMIN_TENANTS, ADMIN_TENANTS),
    ("vox_link", "read", "SELECT", ADMIN_TENANTS, None),
    ("vox_link", "add", "INSERT", None, f"{ADMIN_TENANTS} AND created_by = en_pid()"),
    ("vox_link", "change", "UPDATE", ADMIN_TENANTS, ADMIN_TENANTS),
    ("vox_link", "remove", "DELETE", ADMIN_TENANTS, None),
    ("license", "add", "INSERT", None, f"({OLD_WRITE_LICENSE}) AND created_by = en_pid()"),
    ("license", "change", "UPDATE", OLD_WRITE_LICENSE, OLD_WRITE_LICENSE),
    ("audit_log", "read", "SELECT", "tenant_id IN (SELECT en_tenants_with(ARRAY['owner'])) OR (tenant_id IS NULL AND en_privileged())", None),
]


def _apply(policies) -> None:
    for table, name, cmd, using, check in policies:
        op.execute(f'DROP POLICY IF EXISTS "{table}_{name}" ON "{table}"')
        clause = (f"USING ({using}) " if using else "") + (f"WITH CHECK ({check})" if check else "")
        op.execute(f'CREATE POLICY "{table}_{name}" ON "{table}" FOR {cmd} TO entry_app {clause}')


def upgrade() -> None:
    op.execute(ALL_WITH)
    op.execute("REVOKE ALL ON FUNCTION en_tenants_all_with(text[]) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION en_tenants_all_with(text[]) TO entry_app, entry_system")
    _apply(NEW)


def downgrade() -> None:
    _apply(OLD)
    op.execute("DROP FUNCTION IF EXISTS en_tenants_all_with(text[])")
