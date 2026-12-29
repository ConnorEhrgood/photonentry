# PhotonEntry: working on it

What the product is and what is built: [README](../README.md). The design: [ARCHITECTURE.md](ARCHITECTURE.md). What is left: [OPEN-WORK.md](OPEN-WORK.md).

**Rules of this repository**, on top of the suite's (`ARCHITECTURE.md` §2 in the `photon-suite` repository):
- **The controller decides.** Nothing of ours is ever part of a card or PIN decision, and commands expire: a stale unlock is never carried out.
- **Never connect to a real door controller or intercom** that the owner has not named. The simulator is the only controller for now.
- **Leaving is always possible.** Change nothing about lockdown, sign-off or unlocking without reading ARCHITECTURE §7 and §9.6.
- **CRITICAL modules** (the list is in `api/tests/check_critical.py`) stay at 100% line and branch coverage.
- **Every table has a row-level security policy, and every route a test that another organization is refused.** Tests fail otherwise.
- Desktop and phone are equally first-class: look at every changed page at the three sizes.

Layout:
- `api/`: the cloud (FastAPI): the integrator's routes, the link service, the site document and the compiler, the directory copy, Postgres (Alembic).
- `web/`: the integrator's and customer's web app (React 19 + Vite, photon-ui vendored, the shared PhotonID sign-in).
- `acap/entry-link/`: the app on the controller (C); `acap/vendor/cjson`: cJSON.
- `sim/`: the Axis controller simulator, with its reference.
- `contract/`: JSON Schemas, samples and the signing vector.
- `tests/e2e/`: the end-to-end tests.
- `scripts/`, `docs/`.

**Development ports** (they collide with no other Photon product's): API and link **8133**, simulator **8134**, entry-link's intercom endpoint **8135**
(8742 on a controller), web **5193**. The demo's end-to-end test uses 18701 to 18706 and 18801 to 18806.

## Tools

```
python3 -m venv ~/.venvs/photonentry
~/.venvs/photonentry/bin/pip install -r api/requirements-dev.txt -r api/requirements-local.txt
```

The C build needs gcc, make, and the libcurl and OpenSSL headers. cJSON is vendored. The web app needs Node 22.12 or newer (`cd web && npm ci`) and, for the
check that the copied shell is current, the `photon-ui` repository beside this one.

## Tests

| What | Command |
|---|---|
| Everything, with the 100% gate on the CRITICAL modules | `scripts/test-all.sh` (a throwaway local Postgres from the `pgserver` package) |
| The authoritative run | `scripts/test-all.sh --remote`, or `COVERAGE=1 scripts/remote-test.sh` (Postgres 16 in Docker on the suite's test host, SSH alias `lxc800`, or `ENTRY_TEST_SSH`) |
| Python, no database | `~/.venvs/photonentry/bin/python -m pytest -p no:warnings` (from the repo root; the database suite is skipped) |
| Python with the database | `~/.venvs/photonentry/bin/python scripts/with-local-pg.py -- ~/.venvs/photonentry/bin/python -m pytest -p no:warnings` |
| One part | `... -m pytest api/tests`, `sim/tests`, `tests/e2e` |
| entry-link | `make -C acap/entry-link` (host build, `-Werror`) |
| The web app | `cd web && npx vitest run --coverage` (a ratchet: raise the thresholds, never lower them); `node scripts/screenshots.mjs [name]` shoots every page at 1440×900, 820×1180 and 390×844 into `web/screenshots/` (look at them) |
| Sign-in against the dev PhotonID | `cd web && VITE_API_URL=https://api.test npx vite build --mode development && node scripts/signin-contract.mjs <dir>` (the development PhotonID on the test host, the API faked in the browser; needs `~/keys/zitadel-dev-provisioner.pat`; makes one test person and deletes it) |
| photon-ui copies | `node ../photon-ui/scripts/sync-vendored.mjs web/src --css --base --auth` (never edit `web/src/shell`, `ph-auth`, `tokens.css`, `ph-*.css`) |
| Python packages | `api/requirements.txt` is the list to edit; `scripts/relock.sh` then makes `api/requirements.lock` (every package with its checksum), which is what the images install. Commit both |
| The contract files | `~/.venvs/photonentry/bin/python scripts/contract.py` writes them; `--check` (run by the tests) fails if they are stale |

`KEEP_E2E_LOGS=1` copies the last end-to-end run's `entry-link` log to `entry-link-e2e.log` at the repo root.

## Running the pieces by hand

```
# the simulator (an A1610 on 127.0.0.1:8134, login root/pass)
cd sim && ~/.venvs/photonentry/bin/python -c "from axis_sim.device import Device; from axis_sim.server import run, SimClock; import time; run(Device(clock=SimClock())); time.sleep(1e9)"
# the link service alone, in memory, on 127.0.0.1:8133 (the full API needs Postgres: DATABASE_URL and friends, see app/config.py)
cd api && ~/.venvs/photonentry/bin/python -c "import uvicorn; from app.main import create_app; from app.link.service import Link; from app.link.store import MemoryStore; uvicorn.run(create_app(Link(store=MemoryStore()), routes=False), port=8133)"
# entry-link between them
ENTRY_LINK_CLOUD=http://127.0.0.1:8133 ENTRY_LINK_VAPIX=http://127.0.0.1:8134 ENTRY_LINK_VAPIX_USER=root ENTRY_LINK_VAPIX_PASS=pass \
  ENTRY_LINK_STATE_DIR=/tmp/entry-link ENTRY_LINK_LOCAL_BIND=127.0.0.1 ENTRY_LINK_LOCAL_PORT=8135 acap/entry-link/build/entry-link
# an intercom's web relay, as Akuvox sends it (the intercom's id and key come from the published settings)
curl "http://127.0.0.1:8135/v1/relay?intercom=<id>&key=<key>"
```

`entry-link` prints its claim code. With the full API, an admin claims it with `POST /tenants/{org}/controllers/claim`; with the link alone,
the tests claim through the store (`store.claim`).

## The suite's addresses, app switcher and home dashboard

- **Addresses:** `/org/<org-slug>/…` and `/org/<org-slug>/site/<site-slug>/…` (photon-suite ARCHITECTURE §6). Slugs come only from the
  directory (`tenant.slug`, `former_slugs`, migration 0004); until it has sent one, the organization's id stands in. Old addresses redirect.
  The organization is the address's (`auth/TenantContext.tsx`); links go through `path()`.
- **The app switcher** (photon-ui's shell): the directory's `GET /v1/me/apps` with our own token, which also carries the directory's audience
  (`VITE_DIRECTORY_AUDIENCE_PROJECT`: development 398336253029777411; production 398636902653100035 is built in; `VITE_DIRECTORY_API_URL`
  defaults to https://api.account.photonind.com).
- **`GET /v1/summary`** for the account app's home dashboard (`app/summary.py`): it takes a token issued to another app on this route only.
  The API needs `OIDC_WEB_CLIENT_ID` (our web client: development 399489273423724547) to tell them apart, and `ACCOUNT_ORIGIN` (default
  https://account.photonind.com) for this route's CORS.

## PhotonVox (docs/VOX.md)

`VOX_API_URL` (default https://api.vox.photonind.com) is where door stations and call records are read. `api/tests/db/test_vox.py` uses
a fake that follows `contract/vox/`; `scripts/vox-dev-check.py` and `api/tests/db/test_vox_dev.py` (skipped unless named) run against a development
PhotonVox.

## Conventions

- **Tokens on the controller:** PhotonEntry owns only objects whose token starts with `pe-`:
  - `pe-s-` schedule, `pe-g-` access profile (group), `pe-u-` user, `pe-c-` credential, `pe-d-` door schedule.
  - `entry-link` never touches anything else, apart from the timing fields and the schedule link of the doors the settings name.
- **The order of changes on a controller** (`acap/entry-link/app/apply.c`):
  - Take away first, before anything the controller could refuse: remove credentials that are gone; turn off, shorten or take groups from the
    others; lock every door that loses its unlock schedule, or that the settings no longer name (Axis door schedules have no exit action).
  - Set the site's time zone (`clock.c`). While that fails, nothing below happens.
  - Set: schedules, access profiles, users, credentials, door schedules; then doors.
  - Remove the rest, in reverse: door schedules, users, access profiles, schedules.
  - The controller checks references when an object is stored or removed, and the simulator checks them strictly.
  - A refused step does not stop the ones after it. Every refusal is in `apply_error`, and the version is tried again after a minute.
- **After a lockdown** `entry-link` puts the door in the state its unlock schedule asks for at that moment (`door.c`, `door_release`). After a
  restart it locks down again every door that was locked down (`state.json`, `locked_down`).
- **Events:**
  - **Sequence numbers** are assigned by `entry-link` when it reads an event from the controller's log. They are stored on disk before the
    row cursor moves.
  - **The cloud** stores events exactly once, in order, and acknowledges with `ack_seq`.
  - **After a crash,** duplicates are possible and losses are not. `ref` (the controller's event token) identifies a duplicate.
- **Commands** carry `expires_at`, by the cloud's clock (`now` in every sync answer). `entry-link` refuses one that arrives late (also
  one that was on its way too long) and remembers the last 64 ids it carried out. The cloud hands a command out again after 10 seconds without an
  answer, so an old order can arrive after a newer one: of `lockdown` and `lockdown_release`, and of `lock` and `unlock`, the newer one wins.

## The demo organization (docs/DEMO.md)

- `app/demo/` (the seed: `python -m app.demo seed|remove|status`, as the database owner), `sim/demo_sim/` (the simulators: `python -m demo_sim run`
  with `DEMO_STATE`, `DEMO_CLOUD`, `DEMO_PROVISION`, `DEMO_ENTRY_LINK`), `deploy/demo/`, `scripts/demo.sh`.
- Tests: `api/tests/db/test_demo.py`, `api/tests/db/test_demo_e2e.py` (the real entry-links; ports 18701-18706 and 18801-18806), `sim/tests/test_demo_sim.py`.
- The demo's IDs are fixed (the directory's, `app/demo/__init__.py`); its people are generated from a fixed seed, all fictional.
