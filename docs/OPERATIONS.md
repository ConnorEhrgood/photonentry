# PhotonEntry: operations

The suite's standard is `photon-suite/OPERATIONS.md` Part 2; this is PhotonEntry's page of it (§2.11's shape). **Not deployed yet**: production
waits for GATE P (BUILD-GUIDE Step 8: the bench results, the code and operations lists, the legal answers, and Connor's go-ahead).

## 1. Where it runs

| | |
|---|---|
| Host | The PhotonGuard VPS, `photon-guard-n1-va` (BUILD-GUIDE Step 8), behind that host's Caddy. SSH alias **`prod-entry`** (`staging-entry` for staging), never `prod`: that is `photon-infra-a`, the shared server with PhotonID, PhotonBoard, PhotonConsole and PhotonVox. `scripts/deploy.sh` asks the server for its name and refuses any other. **Open (Connor):** which server PhotonEntry runs on; another one changes the name in `scripts/deploy.sh` and here |
| Folder | `/opt/photon/photonentry/`: `releases/<sha>/` (the last three), `current` → the running one, `.env` (mode 600, outside releases) |
| Compose project | `photonentry` (`docker-compose.yml`): `db` (TimescaleDB on Postgres 16, the host's pinned image), `migrate` (one-shot), `api`, `worker`, `web` |
| Names | `entry.photonind.com` (web), `api.entry.photonind.com` (API), `link.entry.photonind.com` (controllers' link, `/link/v1` only), `prov.entry.photonind.com` (intercoms' settings, `/provision/v1` only): `deploy/caddy/entry.caddy` in the host Caddy's sites folder |
| Network | The external `entry-edge` network joins the host's Caddy to `photonentry-api-1` and `photonentry-web-1`. No published ports |
| Controllers | Dial out to `link.` (HTTPS long-poll, held up to a minute: the site file's 90 s read timeout). Intercoms fetch from `prov.` hourly |

## 2. Deploy and roll back

```
scripts/deploy.sh prod                 # origin/main: refuses a dirty tree or a commit not on main; git archive → releases/<sha>; build there;
                                        # migrate (one-shot), start, wait for every health check; /readyz on the public name must report the
                                        # commit; only then `current` moves; tag deploy/prod/<date>-<n> and push the tag; keep three releases
scripts/deploy.sh prod deploy/prod/20261120-1   # roll back: deploy the previous tag (and restore the database first if a migration changed data)
```

- **When a deploy fails** it prints what ran before and the exact rollback command. `current` still points at the release before; the new
  containers may already have replaced the old ones, so run the command.
- **Going back over a migration:** the release before starts on the newer database as it is (`app/migrate.py`: nothing to migrate; `/readyz`
  accepts a newer database). That is safe for an additive migration only; after a DESTRUCTIVE one, restore the dump first.
- **Rehearse one full deploy and one rollback on staging** before the first production deploy (GATE P). Neither has been run on any server.

- **First time on a host:** on the runner, `Host prod-entry` in `~/.ssh/config` (the server's address, its deploy user and key); on the server, `docker network create entry-edge`; add the host Caddy to `entry-edge` and copy `deploy/caddy/entry.caddy` into its
  sites folder (it uses the host's `secure` snippet); write `/opt/photon/photonentry/.env` from `.env.example` (§3); then the deploy.
- **Migrations** run in `migrate` before the API and worker start, as the database owner (the only service with its password). Expand, then
  contract (OPERATIONS.md §2.3); a migration that drops or rewrites data says `-- DESTRUCTIVE` in its docstring, and the deploy takes a backup first (`scripts/deploy.sh`: a `pg_dump` into `/opt/photon/photonentry/pre-migration/`, mode 700, the newest three kept; no dump, no migration).
- **Checked 2026-11-14 on LXC 800** (not a deploy): both images build, the stack starts with every service healthy (read-only, all
  capabilities dropped), migrations reach head, `/readyz` reports ready with its version, `/config.js` is served from the environment, logs are
  JSON; both Caddyfiles validate. Everything was removed afterwards.

## 3. Configuration (names only; `.env.example` has them all)

`POSTGRES_PASSWORD`, `APP_DB_PASSWORD`, `SYSTEM_DB_PASSWORD` · `OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_WEB_CLIENT_ID`, `CORS_ORIGINS`, `ACCOUNT_ORIGIN`
· `DIRECTORY_URL`, `DIRECTORY_CLIENT_ID`, `DIRECTORY_CLIENT_SECRET`, `DIRECTORY_NOTICE_SECRET` · `SECRETS_KEY` (Fernet, comma separated: the
first encrypts), `FINGERPRINT_KEY` · `WEB_URL`, `PROVISION_URL`, `GUARD_API_URL`, `VOX_API_URL` · `LOCKDOWN_MAGLOCKS` (default off) · `POSTMARK_TOKEN`, `MAIL_FROM` (visitors' passes, and lockdown notices and alerts to the site's admins and operators; empty: nothing is sent) · the web
app's `VITE_OIDC_CLIENT_ID`, `VITE_OIDC_AUDIENCE_PROJECT` (and optional `VITE_*` overrides). The API and worker refuse to start on an unsafe
production configuration (`app/config.py production_safe`).

**Choices** (each has a safe default and can be left out):

| Setting | Default | What it does |
|---|---|---|
| `CUTS_AT_ONCE` | `true` | A change to a site's setup that takes access away (a group or door removed, shorter hours) reaches the doors at once; `false`: with the next publish (ARCHITECTURE §5) |
| `LOST_ACCESS` | `ask` | Somebody lost only their access to the app and is still in the organization: `ask`: the card goes on and the People page asks the admin; `suspend`: it is suspended (`app/standing.py`). Whoever left the organization or was disabled in PhotonID is suspended either way. **Needs the directory's `GET /v1/standing`** (photonid, December 2026): with an older directory nobody is suspended by this and every such person is asked about |
| `PIN_MIN_DIGITS`, `PIN_MAX_DIGITS` | `6`, `8` | How long a new PIN may be (`app/pins.py`); PINs given out before keep working. The maximum is also **what the readers take**: `entry-link` sets the controller's readers to it (Axis's own setup writes 4), the Doors page names a door where that did not work, and it is lowered here if the bench shows less. Publishing then names whoever has a longer one |
| `LOCKDOWN_TESTS` | `false` | Whether installers can try a lockdown on one door from the app before signing it off. **Off until bench test H15 has shown on a real controller that it always ends** (`docs/BENCH-DAY.md`, part 4); the form then says how to try it by hand. The demo's simulated controllers can always be tried |
| `INTERCOM_CA_FILE` | empty: `app/certs/intercom-ca.pem` (Let's Encrypt's roots) | The authorities, besides its controller's own certificate, that an intercom with pinned HTTPS accepts, for everything it connects to. **Change it before the proxy or the phone system gets its certificates elsewhere**, and wait until every such intercom has fetched (an hour), or they cannot fetch their settings any more |

**A test or staging stack points at the development PhotonID** (`OIDC_ISSUER`, `DIRECTORY_URL`) and at no other product's production address:
the template's values are production's. (On 2026-11-14 a check stack on LXC 800 kept the template's `DIRECTORY_URL` and its worker asked the
production directory a few times with made-up credentials; the directory refused them. Nothing was changed; it is why this line is here.)

**The demo organization** (docs/DEMO.md): its simulators run on the demo simulator host, never here; on this host only the stack's one-shot
`demo` service (`--profile demo`), run by `scripts/demo.sh`. `scripts/demo.sh remove <sim> prod-entry` takes the demo out entirely.

## 4. Backups and restore

- Tier **High** (OPERATIONS.md §2.7): who may open which door, every door event and the audit trail. Nightly encrypted dump through the host's
  backup manifest (an entry for `photonentry-db-1`, database `photonentry`), both off-site copies; WAL archiving with the rest of tier High.
- **Restore:** stop `api` and `worker`; restore the dump into a fresh `db`; start; `/readyz`. Controllers keep deciding on their own throughout
  (they hold their settings), and their events wait in `entry-link`'s queue and arrive once the link is back.
- **`SECRETS_KEY` is not in the dump, and the dump cannot be read without it:** cards, PINs, stored settings and intercom passwords are sealed
  with it. Keep a copy of `SECRETS_KEY` and `FINGERPRINT_KEY` outside the server **before the first real card is entered**, and again after
  every rotation. **Place: OPEN (Connor)**. Recommended: his password manager (Bitwarden), as for PhotonBoard's release key, with a second copy
  in the suite's sops file. Written here once decided: `________________`.
- **To add at the first deploy:** the manifest entry, and a restore drill onto LXC 800 that also opens one sealed value with the kept copy of the
  key (a card's last digits on the People page), so the copy is proven and not only stored.

## 5. What is watched

| What | How |
|---|---|
| `https://api.entry.photonind.com/readyz` | 200 with `ok: true` (database, migrations at head, worker heard from within 2 minutes) and the running `version`. `problems` is empty; it also names a copy of the PhotonID directory that has not been brought up to date for 3 hours (`DIRECTORY_STALE_S`), with the answer still 200 |
| Containers | `api`, `worker`, `web` health checks; `db` `pg_isready` |
| Certificates | the four names (the host Caddy's) |
| Controllers and doors | in PhotonEntry itself: the worker mails the site's admins (`app/alerts.py`, ARCHITECTURE §5: offline, a change that has not arrived, settings refused, wrong clock, lockdown not confirmed, forced or held-open doors, guessed PINs), and shows the same on the Overview page and in the PhotonConsole feed. **Needs `POSTMARK_TOKEN`:** without it nobody is mailed, and what was found meanwhile is not mailed later |
| The link service | touches `link_heartbeat` every 15 s; the worker logs an error when it stops, and reports no controller as offline until 10 minutes after it is back |
| To add at the first deploy | the host's watch manifest entries; the dead-man's switch; platform health to Photon's own PhotonConsole organization |

## 6. Troubleshooting

| Symptom | Look at | Usually |
|---|---|---|
| `/readyz` 503 "migrations are not at this release's head" | `docker logs photonentry-migrate-1` | a migration failed: fix, redeploy; nothing else changed |
| `/readyz` 503 "the worker has not been heard from" | `docker logs photonentry-worker-1` | the worker is restarting (a configuration error is in its first lines) |
| `/readyz` says "the copy of the PhotonID directory is behind" | `docker logs photonentry-worker-1` ("directory pull failed"), and the directory's own `/readyz` | the directory is away, our credential was changed there, or it sent a record we cannot store. Until it is mended, people and access removed in PhotonID still work here |
| A controller "Wrong clock" | its text on the Overview page; `docker logs photonentry-api-1` ("clock is off by") | it cannot reach a time server: allow NTP (UDP 123) out of the access-control network. Until it is right it gets no removals and no lockdowns |
| A door that ignores cards, and no lockdown is on | the door's newest events ("LockedDown"); the site's lockdowns with a door "not confirmed" | the release has not reached its controller: bring the controller online. If the app knows of no lockdown, start one for that door and end it |
| "Not locked down any more" at a door during a lockdown | the door's newest events; who was at the controller's web page | somebody released it there, or the controller restarted and forgot it. It is not locked down again by itself: "Lock down … again" on the Doors page |
| "A lockdown test has not ended" | the door itself, first; then whether its controller is online, and its log ("lockdown test") | the controller ended it long ago and could not say so. If the door really is still locked down: the key, and "Release" at the controller's own page |
| "Some PINs do not work here" at a door | the text behind it; the controller's reader settings (PIN length, end of PIN) | a reader somebody set by hand, a wireless lock (its length is set in the lock maker's program), or a controller that does not let `entry-link` change it |
| An intercom "HTTPS: waiting for the intercom" for more than an hour | when it fetched last; `docker logs photonentry-api-1` for its fetches | it cannot do HTTPS to a certificate it does not know: set it back to "Not encrypted", which counts at the controller at once and at the intercom within the hour |
| A controller "Going out of service" for long | whether it is online | it still opens its doors for the cards it has: connect it, or reset it to factory settings and mark it as wiped |
| Settings refused: "time zone" | the error on the Overview page | the controller would not take the site's time zone; its schedules are left as they were. Removals still go through, and doors that lose their unlock schedule lock |
| Controllers "Offline" all at once | `link.` in the host Caddy; `docker logs photonentry-api-1` | the proxy, or the API restarting; controllers keep working and catch up |
| An intercom never "Set up" | the intercom's Autop address; `prov.` reachable from the site | a mistyped address, or the site's firewall |
| Sign-in loops or "We couldn't sign you in" | `OIDC_*`, the PhotonID application's redirect URIs | a wrong audience or client id |
| People show "Whether they are still in this organization is not known yet" for longer than a few minutes | worker logs (`photonentry.standing`) | the directory does not answer `/v1/standing`: it is older than December 2026, or down |
| "the directory says that N of M people are gone … not believed" | the directory: was it restored? | nothing was suspended; check a few of them in PhotonID, and suspend by hand whoever really left |
| Directory changes not arriving | worker logs (`photonentry.sync`) | the product credential, or the directory's notice secret |

## 7. Secrets and rotation

- **Secrets in addresses:** an intercom's provisioning token (`/provision/v1/<token>/`) and a visitor's pass (`/passes/v1/<token>`, the web
  app's `/pass/<token>`) are in their URLs. The API cuts them out of its log lines (`app/obs.py redact`, since 2026-11-14; before that its access
  log wrote them). The host Caddy's access log, if the host turns it on, would hold them too: check at the first deploy, and leave it off for
  `prov.` and `/pass/`, or redact there.

- In `.env` (mode 600) on the host, and (O1) encrypted in git with sops + age. Never printed, never logged.
- **`SECRETS_KEY`** (its copy outside the server: §4): add a new key first in the list (the old one stays to decrypt), deploy; re-seal is a later, separate job.
- **The directory's product credential and notice secret:** issued by id1; rotate in the directory, then `.env`, then restart the worker.
- **Database logins:** the first migration sets them from `.env`; to rotate, `ALTER ROLE … PASSWORD` as the owner, then `.env`, then restart.
- **Expiring:** none of PhotonEntry's own; the directory credential follows the directory's rules.

## 8. Capacity

- Small: an API with long-polls held by every controller (one open request each, ~25 s), a worker, and a database growing mostly by door events
  (a few hundred bytes each). Memory ceilings: api 384 MB, worker 256 MB, web 64 MB, db 512 MB.
- **The first limit** is the number of long-polls per API process (each holds a thread while it waits): at a few hundred controllers, more API
  replicas behind the proxy (the link's state is in Postgres, LISTEN/NOTIFY wakes the right one), then door events as a TimescaleDB hypertable.
