# PhotonEntry: open work

What is left before PhotonEntry may open a real door, and what is still undecided. What is built: [ARCHITECTURE.md](ARCHITECTURE.md) §12.

**Rules until then:**
- **No real door controller or intercom is connected** unless the owner names that device. The simulator is the only controller until the bench.
- **Nobody contacts Axis or Akuvox, or registers an account with them,** without the owner's go-ahead.
- Nothing is deployed to production without the owner's go-ahead for that deploy.

Three gates are named in the code and in other repositories:

| Gate | What it is | What it needs from the owner |
|---|---|---|
| **GATE H** | The bench: real hardware on a table | Buying the bench kit (ARCHITECTURE §3.6, about $2.9k) |
| **GATE S** | Signing `entry-link` for Axis controllers | An axis.com account in Photon's name; a signing key with a second copy |
| **GATE P** | The first deploy and the first real door | Every line of the list in §3 |

## 1. `entry-link` on a real controller

1. Build it with Axis's ACAP Native SDK container (the free public image); that needs a host with Docker. Today only the PC build exists
   (`acap/entry-link/Makefile`), and `acap/entry-link/manifest.json` has never been through Axis's tools.
2. Read the `CloudUrl` parameter and the app's service account over D-Bus (AXIS OS 11.8 or later) instead of the environment variables
   `ENTRY_LINK_CLOUD`, `ENTRY_LINK_VAPIX_USER` and `ENTRY_LINK_VAPIX_PASS`.
3. Find out whether the controller's firewall lets intercoms reach the app's own port (8742); the alternative is Axis's reverse proxy.
4. Sign it (GATE S). AXIS OS 12 requires a signature.
5. Updates in the field: not designed beyond ARCHITECTURE §5.

## 2. The bench (GATE H)

The tests are the H rows in ARCHITECTURE §3.6; the probes in detail are in `sim/reference/` (`AXIS-LOCKDOWN.md` §3, `AXIS-TIME.md`, `AKUVOX-AUTOP.md` §6)
and in [SIMULATOR.md](SIMULATOR.md), "Choices Axis does not document". **Leaving during a lockdown comes first** (H12).

Write each result into a new `SPIKES.md` in this folder, with the firmware version. **Where the real controller differs from the simulator, change the
simulator first,** so that its tests fail, and then the code.

Two features wait for what the bench shows, because Axis documents no way to do them: **responders** who keep working during a lockdown, and a **wired
panic input** (`sim/reference/AXIS-LOCKDOWN.md` §1 and §2).

## 3. Before the first real door (GATE P)

**Nothing goes to production, and no real door is connected, until every line below is done and written down.** Tick a line with the date and where the
result is. "Fixed" below means on a real controller: the code for ENT-1 to ENT-9 is in this repository and tested against the simulator only.

**A. On the bench,** each written up with the firmware version and the result:
- [ ] The VAPIX firmware track is ordered or flashed, not Secure Entry (`sim/reference/AXIS-LOCKDOWN.md`).
- [ ] Leaving through a strike, a magnetic lock and an exit button wired through the controller: in normal use, during a lockdown, with the power
      off, with the controller off, and with `entry-link` stopped.
- [ ] Fire relay during a lockdown and with the network down: every fail-safe lock lets go.
- [ ] Unlock schedule removed, and door removed, during open hours: the door locks.
- [ ] A schedule removed while still linked to a door: what the controller answers, and that cards are still removed.
- [ ] Time zone, both daylight-saving changes, a holiday, and the time server unreachable. Clock wrong by 1, 5 and 60 minutes.
- [ ] PINs of 4, 6 and 8 digits (then set `PIN_MAX_DIGITS` to what the reader takes), and what the controller does after many wrong ones.
- [ ] Offline for 24 hours with a removal waiting: the card stops within a minute of reconnecting. Also power cycled while offline.
- [ ] Lockdown across a controller restart, with a valid card, and with the owner's override.
- [ ] The same card number given to a second person while the controller is offline.
- [ ] The intercom's web relay over HTTPS (H8). If it does not work: the intercoms are on a network of their own at every site (ENT-B-2).

**B. Code, before any customer door:**
- [ ] ENT-1, ENT-2 and ENT-3 fixed and shown on the bench (leaving is always possible; the right time; removals go first).
- [ ] ENT-4 to ENT-7 fixed: removals and lockdowns reach every controller, or somebody is told.
- [ ] ENT-8: the sign-off rules (`api/app/commissioning.py`, marked DRAFT) reviewed by a licensed installer or the local authority.
- [ ] ENT-9: one test alert of each kind arrived in a real inbox (controller offline, removal not applied, lockdown not confirmed, clock wrong).

**C. Operations:**
- [ ] The server is decided, `prod-entry` points at it, and `scripts/deploy.sh` names it; one full deploy **and one rollback** rehearsed on staging.
- [ ] The names: `entry.photonind.com`, `api.entry.photonind.com`, `link.entry.photonind.com` and `prov.entry.photonind.com`.
- [ ] `entry` in the PhotonID directory catalog, with its product credentials.
- [ ] Nightly backup running, one restore drill done, and a copy of `SECRETS_KEY` outside the server (OPERATIONS §4).
- [ ] The watch entries and the dead-man's switch (OPERATIONS §5).
- [ ] The host Caddy's access log is off, or cleaned, for `prov.` and `/pass/` links, which carry secrets in the address (OPERATIONS §7).
- [ ] GATE S: the axis.com account, and the signing key stored with a second copy.

**D. Legal and site:**
- [ ] The attorney's answer on door work and the partner agreement.
- [ ] A signed commissioning record by the licensed installer, with the permit or authority reference.
- [ ] **The first site** is one or two doors with a fail-secure strike and a lever that always opens from inside. No magnetic lock, no delayed
      egress, no fire tie-in. A physical key that works, and a named person who can lock up by hand.

**E.** The owner's go-ahead for that deploy.

Then a pilot site in Pennsylvania, Ohio or West Virginia with a licensed installer (ARCHITECTURE §7.7).

## 4. Decisions still open

| Decision | Now | Where |
|---|---|---|
| Which server PhotonEntry runs on | the PhotonGuard VPS is written into `scripts/deploy.sh` | [OPERATIONS.md](OPERATIONS.md) §1 |
| Where the copy of `SECRETS_KEY` and `FINGERPRINT_KEY` is kept | nowhere yet | OPERATIONS §4 |
| Whether a cut to a site's setup goes out without a publish | yes (`CUTS_AT_ONCE=true`) | ARCHITECTURE §5 |
| Somebody loses only the app: ask about their card, or suspend it | ask (`LOST_ACCESS=ask`) | ARCHITECTURE §8 |
| The shortest PIN, and card plus PIN on outside doors | 6 digits; no card plus PIN | ARCHITECTURE §7.5 |
| How long events, and the names in them, are kept | for good | ARCHITECTURE §7.4 |
| Lockdown at doors with a magnetic lock | left alone (`LOCKDOWN_MAGLOCKS=false`); needs the bench | ARCHITECTURE §7.1 |
| The price per door | nothing decided, no billing | ARCHITECTURE §10.3 |
| Live view of an intercom without a PhotonGuard recording plan | proposed: included | ARCHITECTURE decision 13 |
| Door calls: how one press reaches both the door-call service and a phone system | open; two SIP accounts on the intercom, or the service passes the call on (bench H17) | ARCHITECTURE §9.7 |
| Door calls: what the door-call service runs on, and where | open | ARCHITECTURE §9.7 |
| Door calls: who may open the door during a call | proposed: whoever has `entry.door.unlock`; open whether being on the door's list is enough (residents) | ARCHITECTURE §9.7 |
| UniFi Access sites in R2, or not at all | proposed: R2, with a PhotonEdge | ARCHITECTURE §10.4 |
| Who installs in West Virginia (SP-LV license) and does fire tie-ins in Ohio (State Fire Marshal certification); who drafts the partner agreement; whether Photon's liability insurance covers door products | open | ARCHITECTURE §7.7 |

## 5. Known limits of the code

- **The replay check is per process.** Used signature nonces are remembered in memory (`api/app/link/signing.py`): a restart forgets them, and several API
  processes would each keep their own. A signed request is refused after five minutes in any case.
- **Duplicate events after a crash** of `entry-link` are possible, losses are not; `ref` identifies them.
- **An outage longer than about 40,000 events** at one controller loses the oldest: 10,000 in `entry-link`'s queue, 30,000 in the controller's log.
- **PhotonGuard, PhotonConsole and the live directory have never been connected**; see ARCHITECTURE §14.
- **Not checked by any machine on a push:** there is no CI. `scripts/test-all.sh` is the gate before a merge.
