# The bench day: what a real controller has to show before the first real door

One plan for half a day (4½ hours, and 15 minutes the next morning). It puts the bench tests of ARCHITECTURE §3.6 (H1 to H16) and list A of GATE P (BUILD-GUIDE §8) in the
order that matters: **first that people can always leave, then that a lockdown and its test end, then everything else.** Nothing here has been tried on a
controller: until it has, everything PhotonEntry says about a door rests on Axis's documents and our simulator.

Two people: one at the door, one at the screen. Write each result in `docs/SPIKES.md` with the firmware version and the time. Every probe in detail:
`sim/reference/AXIS-LOCKDOWN.md` §3 and §4, `AXIS-PACS.md` §7.6, `AXIS-TIME.md`, `AKUVOX-AUTOP.md` §6 and §7.

## Before the day

- [ ] **`entry-link` runs on the controller.** Two things are not done yet (BUILD-GUIDE §7, step 1): the build for its processor with Axis's SDK container (it now needs
      `libssl`, and `tls.c` needs OpenSSL 3), and the login: on the controller it has to ask for a service account over D-Bus. For the day it may run over SSH with a login typed
      in (`ENTRY_LINK_VAPIX_USER`), but then H1 stays open.
- [ ] **A staging PhotonEntry** that the bench network reaches over HTTPS, with a test organization, one site in the right time zone, two doors, three people.
- [ ] The controller has the **VAPIX firmware track**, not Secure Entry (switching needs a factory reset: a day before, not on the day).
- [ ] For the intercom part: a door station in the staging PhotonVox, and a desk phone.
- [ ] The parts below are on the board, wired by somebody licensed to, and the strike and the magnet work from a plain switch.

## Parts

| Part | For | About |
|---|---|---|
| AXIS A1610 (two doors, four readers) | all | $750–870 |
| Listed Class 2 supply or AXIS T8133 midspan | all | $100 (to check) |
| A **keypad** reader on OSDP, verified by UL (AXIS A4120-E) | cards, PINs | $200–350 |
| Lock power supply **with a fire-alarm input** | fire release | with the next three: $300 |
| Electric strike, fail-secure, in a frame with a **lever**; a key that opens it from outside | door 1: the first real door | |
| Magnetic lock | door 2 | |
| Exit button that cuts the lock's power; exit button on the controller's REX input; two door contacts; end-of-line resistors | leaving | |
| A switch that plays the fire panel's relay | fire release | a few dollars |
| Two 26-bit cards | cards | a few dollars |
| Managed PoE switch with a mirror port; a router whose uplink can be pulled | offline, captures | in the house |
| Laptop with SSH, `tcpdump`, `openssl`; a stopwatch; a phone with the app | all | in the house |
| **Total for the first door, without an intercom** | | **about $1,500** |
| Akuvox S535; DESFire cards and the ACR-CID01 encoder | part 8 | $1,355; $100 (to check) |

## The day

| Time | What | Passes when | If not |
|---|---|---|---|
| **0:00** 30 min | **1. It runs (H1).** Firmware, track and chip written down. Install, claim, the two doors appear. One card opens door 1. Read only: `GetServiceCapabilities`, `GetDoorInfoList`, the factory's time zone, time servers and PIN lengths | The app says "Online"; the card opens | Stop: nothing else means anything |
| **0:30** 55 min | **2. Leaving (H10, H12).** At **both** doors, from inside, each time by lever or button: in normal use; with the power off; with the controller off; with `entry-link` stopped; **during a lockdown**. The same with the exit button on the controller's REX input. Then the fire switch: in normal use, during a lockdown, with the network cable out. Forced, held open, tamper and REX arrive as events (H4) | Lever and power-cutting button open **every** time. The fire switch drops the magnet every time. The REX button during a lockdown: write down what happens; the rule "no lockdown at such a door" stays either way | **No real door.** This is wiring or our rules, and nothing below may hide it |
| **1:25** 40 min | **3. A real lockdown (H12).** A valid card, the app, the intercom button: refused, and what is logged. Sent twice. **One door released and put back, with the cable out and in**: what the page says against what the door does. The owner's override: opens once, locks again. The unlock schedule ends during it. **The controller restarted, then its power cut**, during it: what is the door until `entry-link` runs, and how long is that? | The other door never moves. After a restart the door is locked down again. The page never says more than the door does | Lockdown is not offered to a customer |
| **2:05** 35 min | **4. The lockdown test (H15).** The whole minute, with a stopwatch; the door opened during it; **`entry-link` and its helper killed** (`kill -9`); the app stopped, and removed; the controller restarted, then its power cut; its clock an hour forward and back; a real lockdown in the middle | Released every time **within 75 seconds**, and the app says so. The real lockdown stays | `LOCKDOWN_TESTS` stays off (it is off now). The installer unplugs the buttons and leaves ("Another way to try it") |
| **2:40** 25 min | **5. PINs (H16).** What the readers had; that `entry-link` sets 4 to 8 with `#`; PINs of 4, 6 and 8 digits with `#` and without; stop typing halfway and wait; 20 wrong ones in a row: does the reader lock, does the mail come; a reader set back to 4 | Every PIN the app gives out opens with `#`. The Doors page is right about the reader set back | Set `PIN_MIN_DIGITS` = `PIN_MAX_DIGITS` = 6: no `#` needed. Or no PINs at the first door |
| **3:05** 30 min | **6. Taking away (H2, H14).** Suspend somebody, revoke a pass: stopwatch from the click to the refused card. The unlock schedule removed, then the door, in open hours. A schedule removed that is still in use. The same card given to a second person while the cable is out. The controller taken out of service | Refused within 5 seconds. The door locks. The first person is out before the second is in | Which step refuses decides what `apply.c` does first |
| **3:35** 20 min | **7. The clock (H13).** Wrong by 1, 5 and 60 minutes; both daylight-saving changes (set the date); a holiday; no time server | Unlocks at the site's hours; a wrong clock shows in the app within a minute | No unlock schedule at the first door |
| **3:55** 35 min | **8. The intercom (H5, H7, H8).** Its settings arrive without its web page. A card and a PIN through its Wiegand output. **A call, the code on a desk phone, the door opens, with the uplink out.** Then "Encrypted": the door opens, the key is in no packet, plain HTTP gets 403. Then "only this controller's certificate": it still fetches its settings and its calls still work | As said. Its own relay never clicks | Without HTTPS: the intercoms on a network of their own, at every site. Pinning stays off |
| **4:30** and overnight | **9. Offline (H3).** Somebody suspended with the cable out, then a power cycle, still offline. Leave it until the morning. Plug it in | Doors work all night by the old settings. In the morning the card stops within a minute and every event arrives, in order | No door where that matters until it does |

**Not on this day, and not needed for the first door:** calls with video (H6), QR codes for visitors (H9: another intercom model), the UL listings (H11: at a desk).

## What it decides

- **Parts 1 to 3 pass:** a first real door is possible, if it is the one GATE P describes: a fail-secure strike, a lever that always opens from inside, a key, no magnetic lock, no fire
  tie-in. The rest of GATE P still counts.
- **Part 4 passes:** `LOCKDOWN_TESTS=true`: the app's test may be used at doors people need, and the sign-off can ask for it instead of taking the installer's word.
- **Part 2 at the magnetic lock passes:** `LOCKDOWN_MAGLOCKS` can be decided. Until then a lockdown leaves every magnetic lock alone.
- **Anything the controller does differently from the simulator** is changed in the simulator first, so that its test fails, and then in the code.
