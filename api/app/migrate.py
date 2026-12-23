"""The one-shot migration (`python -m app.migrate`, docker-compose's `migrate`): `alembic upgrade head`, except when the database is already ahead.

Going back to the release before means running it on a database that a later release migrated. Alembic does not know that later revision and
fails, the API waits for a migration that succeeded, and the way back is closed (found 2026-12-22 with ENT-11). Migrations are expand, then
contract (photon-suite OPERATIONS.md §2.3), so the release before runs on the newer schema as it is: then there is nothing to do here. After a
DESTRUCTIVE migration, restore the dump that scripts/deploy.sh took first.
"""
from __future__ import annotations

import os
from functools import lru_cache
from typing import FrozenSet, Optional

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from app.config import settings

API = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _config() -> Config:
    cfg = Config(os.path.join(API, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(API, "alembic"))
    return cfg


def head() -> str:
    """The newest migration this release carries."""
    return ScriptDirectory.from_config(_config()).get_current_head()


@lru_cache
def known() -> FrozenSet[str]:
    return frozenset(r.revision for r in ScriptDirectory.from_config(_config()).walk_revisions())


def is_newer(revision: Optional[str]) -> bool:
    """A revision this release has never heard of: a later release put it there."""
    return revision is not None and revision not in known()


def serves(revision: Optional[str], wanted: str) -> bool:
    """Whether a release whose newest migration is `wanted` runs on a database at `revision`."""
    return revision == wanted or is_newer(revision)


def main() -> None:
    engine = create_engine(settings.migrate_database_url or settings.database_url)
    with engine.connect() as c:
        at = c.execute(text("SELECT version_num FROM alembic_version")).scalar() if inspect(c).has_table("alembic_version") else None
    engine.dispose()
    if is_newer(at):
        print(f"the database is at {at}, newer than this release ({head()}): nothing to migrate", flush=True)
        return
    command.upgrade(_config(), "head")
    print(f"the database is at {head()}", flush=True)


if __name__ == "__main__":  # pragma: no cover
    main()
