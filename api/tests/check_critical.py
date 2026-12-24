"""Fails unless every CRITICAL module has 100% line and branch coverage: anything that decides who may see or do what, what reaches a door
controller, or who a controller is. Run after a coverage run with a JSON report:  python api/tests/check_critical.py cov.json"""
import json
import sys

CRITICAL = [
    "api/app/access.py",                # roles and scopes
    "api/app/roles.py",                 # the role catalog
    "api/app/deps.py",                  # who is signed in, and their context in an organization
    "api/app/oidc.py",                  # token verification
    "api/app/rls.py",                   # who the database thinks it is talking to
    "api/app/sync.py",                  # keeping the directory copy; resolving a first sign-in
    "api/app/directory/projection.py",  # applying the directory's documents to our copy
    "api/app/standing.py",              # whose door cards stop when their PhotonID access changes
    "api/app/crypto.py",                # card numbers and PINs at rest, and their fingerprints
    "api/app/document.py",              # what a site's settings may say
    "api/app/sitedoc.py",               # which people and credentials go into a site's settings
    "api/app/compiler/axis.py",         # what each controller is told
    "api/app/compiler/ical.py",
    "api/app/compiler/wiegand.py",
    "api/app/link/signing.py",          # who a controller is
    "api/app/link/service.py",          # what a controller may ask and is told
    "api/app/link/store.py",
    "api/app/link/pgstore.py",
    "api/app/events.py",                # what a door event means, everywhere
    "api/app/doorindex.py",             # which door (and person) an event belongs to
    "api/app/guard.py",                 # what crosses to PhotonGuard, once and in order
    "api/app/akuvox.py",                # what an intercom is set up to do: never open the door itself
    "api/app/routes/provision.py",      # which intercom gets which settings
    "api/app/vox.py",                   # SIP passwords from PhotonVox, and a name on a door opening
    "api/app/routes/lockdown.py",       # locking a site down, and saying so truthfully
    "api/app/locktests.py",             # whether a lockdown test is over, and which doors failed one
    "api/app/routes/lockdown_test.py",  # locking down a door that is not signed off, for a minute
    "api/app/commissioning.py",         # when a door counts as in service, and with which license
    "api/app/routes/commissioning.py",
    "api/app/clocks.py",                # whether a controller's schedules run at the right time
    "api/app/publishing.py",            # what a publish sends each controller
    "api/app/pins.py",                  # which PINs may be given out
    "api/app/passes.py",                # giving a stranger a way in
    "api/app/routes/passes.py",
    "api/app/notify.py",                # who is told of a lockdown, once
    "api/app/alerts.py",                # who is told that a door or controller needs someone
    "api/app/who.py",                   # who can open a door right now, for an investigation
    "api/app/unlock.py",                # which doors a person may open from the app
    "api/app/routes/unlock.py",
    "api/app/consolefeed.py",           # what a PhotonConsole feed sees: one organization, never people
    "api/app/revocation.py",            # taking access away at the doors without a publish
    "api/app/cuts.py",                  # which part of a changed setup only takes access away
]

data = json.load(open(sys.argv[1]))["files"]
bad = []
for path in CRITICAL:
    f = data.get(path)
    if f is None:
        bad.append(f"{path}: not measured")
        continue
    s = f["summary"]
    if s["missing_lines"] or s.get("missing_branches", 0) or s.get("num_partial_branches", 0):
        bad.append(f"{path}: {s['percent_covered']:.1f}% (missing lines {f['missing_lines']}, missing branches {f.get('missing_branches')})")
if bad:
    print("CRITICAL modules below 100% branch coverage:\n  " + "\n  ".join(bad))
    sys.exit(1)
print(f"critical modules at 100%: {len(CRITICAL)}")
