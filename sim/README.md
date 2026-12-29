# Simulators

Nothing here touches real hardware, and nothing here proves anything about it.

| Folder | What |
|---|---|
| `axis_sim/` | An Axis A1210/A1610 door controller: its API, its doors, its decisions. What it does and guesses: [SIMULATOR.md](../docs/SIMULATOR.md) |
| `demo_sim/` | The demo organization's controllers, intercoms and daily life ([DEMO.md](../docs/DEMO.md)) |
| `reference/` | The vendors' documents, below |
| `tests/` | Tests of both |

**The rule:** when a real controller behaves differently, change the simulator first, so that its tests fail, and then the code. The simulator's control
addresses (`/sim/…`) have no login: bind it to loopback only.

Tests, from the repository root: `~/.venvs/photonentry/bin/python -m pytest -p no:warnings sim/tests`.

## The reference

Compiled from public documents only; nothing in it was tried on a device. Each file marks what no document states (INFERRED or UNVERIFIED).

| File | What |
|---|---|
| [AXIS-PACS.md](reference/AXIS-PACS.md) | Axis's access-control API: calls, objects, decisions, events |
| [AXIS-LOCKDOWN.md](reference/AXIS-LOCKDOWN.md) | Lockdown, leaving during one, responders, a wired panic input; the bench probes |
| [AXIS-TIME.md](reference/AXIS-TIME.md) | Time zone and time servers |
| [AKUVOX-AUTOP.md](reference/AKUVOX-AUTOP.md) | Setting up Akuvox intercoms from our server |
