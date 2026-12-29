# entry-link

PhotonEntry's program on an Axis door controller. It fetches the controller's settings from the cloud and applies what differs, sends the controller's events,
carries out remote commands, and answers the intercoms at its doors. **It never takes part in a card or PIN decision:** the controller decides alone, also when
`entry-link` is stopped.

**State:** it runs on a PC against the simulator. It has never run on a controller, and the package for one is not made: [OPEN-WORK.md](../../docs/OPEN-WORK.md) §1.

## Build and test

```bash
make -C acap/entry-link        # build/entry-link; needs gcc and the libcurl and OpenSSL headers; warnings are errors
~/.venvs/photonentry/bin/python -m pytest -p no:warnings tests/e2e      # the real program, the simulator and the link service
```

Settings are environment variables, listed at the top of `app/main.c`. Running it by hand: [DEV.md](../../docs/DEV.md), "Running the pieces by hand".

## The files in `app/`

| File | What |
|---|---|
| `main.c` | Settings and start |
| `link.c` | The threads: the sync with the cloud, reading and sending events, the intercoms' requests; commands, lockdown state, the hourly check |
| `apply.c` | Settings onto the controller. **The order of the steps matters** and is explained at its top |
| `door.c` | Lockdown, its release, and the emergency override at one door |
| `clock.c` | The controller's time zone and time servers |
| `local.c` | The small HTTP server for the intercoms |
| `queue.c` | Events on disk until the cloud has them |
| `vapix.c`, `http.c` | The controller's API, and HTTP |
| `sign.c` | The device key and request signatures; must match `contract/link/vectors.json` |
| `util.c` | Files, time, logging |

What it keeps on disk (`ENTRY_LINK_STATE_DIR`): its key, `state.json`, `settings.json` and `queue.jsonl`. Rules it shares with the cloud (tokens that start with
`pe-`, sequence numbers, which command wins): [DEV.md](../../docs/DEV.md), "Conventions".
