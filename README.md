# PhotonEntry

Cloud access control with video intercom, for integrators who install it at their customers. Each door is run by an Axis network door controller that decides
alone who gets in. It takes its settings (people, cards, PINs, schedules) from the cloud through `entry-link`, our program on the controller, and sends its
events back. Akuvox intercoms ring the customer's phones through PhotonVox or another SIP phone system, and whoever answers can open the door. Door calls in
the Photon app and the web app, which need no phone system, are designed and not built. People sign in with PhotonID.

Where PhotonEntry sits among the Photon products, and the rules for all of them: `ARCHITECTURE.md` in the `photon-suite` repository.

## State

**Nothing here is deployed anywhere, and it has never driven a real door, controller or intercom.** Everything is built and tested against simulators written
from the vendors' public documents. How a real controller behaves, above all whether people can always leave during a lockdown, is unproven until the bench
tests are done. **Connect no real door before every line of [OPEN-WORK.md](docs/OPEN-WORK.md) §3 is done.**

| Part | State | How that is known |
|---|---|---|
| Cloud: API, link service, worker, web app | Built, not deployed | Tests here, on Postgres 16 |
| `entry-link`, the program on the controller | Built as a PC program; the package for a real controller is not made | End-to-end tests: the real C program between the cloud and the simulator |
| Doors, lockdown, sign-off, removals, clock | Built; proven on the simulator only | The simulator is our reading of Axis's documents; its guesses are listed in [SIMULATOR.md](docs/SIMULATOR.md) |
| Akuvox intercoms | Built; no intercom has ever fetched its settings | Tests against a stand-in; the keys come from public documents |
| PhotonVox: door stations, who answered | Built on both sides | Seen working once against a development PhotonVox (2026-11-14), with a simulated call |
| Door calls in the Photon app and the web app, with video | **Not built** | Designed: [ARCHITECTURE.md](docs/ARCHITECTURE.md) §9.7 |
| PhotonGuard events, PhotonConsole feed | Built on this side only | Tests against fakes; the other sides are not built |
| PhotonID sign-in and directory | Built. The directory does not offer PhotonEntry yet | Sign-in tried against the development PhotonID (2026-11-13); the directory only as a fake |
| Images, compose file, deploy script | Prepared | The stack started once on a test host (2026-11-14); the deploy script only in its own test |
| Responders during a lockdown, a wired panic input | **Not built** | Axis documents no way to do them |

Part by part, with where the code is and what is not built: [ARCHITECTURE.md](docs/ARCHITECTURE.md) §12.

## Switches

Settings in the host's `.env`, with their defaults (`api/app/config.py`). All settings: [OPERATIONS.md](docs/OPERATIONS.md) §3.

| Setting | Default | What it does |
|---|---|---|
| `LOCKDOWN_MAGLOCKS` | `false` | Whether a lockdown also locks doors with a magnetic lock whose exit button cuts its power. Off until the bench |
| `CUTS_AT_ONCE` | `true` | A change that takes access away at a site reaches the doors without a publish |
| `LOST_ACCESS` | `ask` | Somebody lost only the app: ask the admin about their card, or `suspend` it |
| `PIN_MIN_DIGITS`, `PIN_MAX_DIGITS` | `6`, `8` | How long a new PIN may be |
| `POSTMARK_TOKEN` | empty | Mail. Empty: nobody is mailed, not about a lockdown and not about an alert |

## Layout

| Folder | What |
|---|---|
| `api/` | The cloud (Python, FastAPI, Postgres): the API, the link service for controllers, the worker, the intercoms' provisioning, migrations, tests |
| `web/` | The web app for integrators and customers, and the phone page that opens one's own doors (React, TypeScript, Vite) |
| [acap/entry-link/](acap/entry-link/README.md) | The program on the controller (C) |
| `acap/vendor/cjson/` | cJSON, copied unchanged |
| [sim/](sim/README.md) | The Axis controller simulator, the demo's simulators, and what the vendors' documents say |
| [contract/](contract/README.md) | What the parts, and other products, agreed to say to each other |
| `tests/e2e/` | End to end: the cloud, the real `entry-link` and the simulator |
| `deploy/` | The proxy's site file, the web image, the demo's image |
| `scripts/` | Test, deploy, demo and development scripts; each says at its top what it does |
| [docs/](#the-documents) | The documents, below |

## From a fresh clone

You need Python 3.11 or newer, Node 22.12 or newer, gcc and make with the libcurl and OpenSSL headers, and, for `scripts/test-all.sh`, the `photon-ui` repository
in a folder beside this one (and `photon-suite`: without it one test, which checks the builds' downloads, is skipped).

```bash
python3 -m venv ~/.venvs/photonentry
~/.venvs/photonentry/bin/pip install -r api/requirements-dev.txt -r api/requirements-local.txt
(cd web && npm ci)

make -C acap/entry-link                                        # entry-link for this machine
~/.venvs/photonentry/bin/python -m pytest -p no:warnings       # everything that needs no database
(cd web && npm test)                                           # the web app
scripts/test-all.sh                                            # every suite, with a throwaway local Postgres and the coverage gate
```

**No CI runs on a push:** `scripts/test-all.sh` is the gate before a merge. Running the pieces by hand, the ports, and the rules for changing safety-relevant
code: [DEV.md](docs/DEV.md).

## Deploy and roll back

Not done yet, and not to be done before GATE P ([OPEN-WORK.md](docs/OPEN-WORK.md) §3). Prepared: `scripts/deploy.sh prod` ships the commit on `origin/main`, and
`scripts/deploy.sh prod <earlier tag>` goes back. What a host needs first, and what to do after a migration: [OPERATIONS.md](docs/OPERATIONS.md) §2.

## The documents

Start with [ARCHITECTURE.md](docs/ARCHITECTURE.md) (the decisions, then §5, §7 and §12), then [DEV.md](docs/DEV.md).

| Document | What it is |
|---|---|
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | The design and its reasons: hardware, what works when something fails, safety and licensing, roles, the other products, what is built |
| [OPEN-WORK.md](docs/OPEN-WORK.md) | What is left: the controller package, the bench, the list before the first real door, open decisions, known limits |
| [DEV.md](docs/DEV.md) | Development: rules, tools, tests, running the pieces, conventions between the cloud and `entry-link` |
| [OPERATIONS.md](docs/OPERATIONS.md) | Deploy, configuration, backup, watching, troubleshooting: prepared, never used on a server |
| [SIMULATOR.md](docs/SIMULATOR.md) | What the Axis simulator does, and every guess in it |
| [VOX.md](docs/VOX.md) | Door stations and call records, with PhotonVox |
| [DEMO.md](docs/DEMO.md) | The demo organization: its sites, its simulators, how to seed and remove it |
| [sim/reference/](sim/README.md#the-reference) | What Axis's and Akuvox's public documents say, with what no document states |
