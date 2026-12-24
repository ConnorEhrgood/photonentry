/* A lockdown to try on one door before it is signed off (the installer's test; api/app/routes/lockdown_test.py). The door is really locked down,
 * for a minute at most, so that somebody can see whether people still get out.
 *
 * It must never last. Four things end it, and none needs the cloud, or another one of them:
 *   1. entry-link itself (`doortest_watch`), when the time is up, or as soon as the door was opened;
 *   2. a helper process that only waits for the end (`doortest_helper`): it releases the door when entry-link hangs or dies;
 *   3. the controller: a door schedule made for the test releases the door when its minute is over, also with both of ours dead. It covers the
 *      time from just before the test to just after it, so a clock that is moved, either way, ends it too;
 *   4. entry-link when it starts (`doortest_recover`): what an earlier run left behind is released first.
 * All of it is in place before the door is locked down, and if any of it cannot be, the door is not. Times are by the monotonic clock. */
#ifndef ENTRY_LINK_DOORTEST_H
#define ENTRY_LINK_DOORTEST_H

#include <sys/types.h>
#include <time.h>

#include "vapix.h"

#define DOORTEST_MAX_S 120       /* whatever the cloud asks for */
#define DOORTEST_PAUSE_S 5       /* between two tests: whoever is at the door gets through */

typedef struct {
    char id[48], door[80];       /* the command that asked for it; the door ("": no test) */
    char schedule[80];           /* the door's own schedule link, put back at the end */
    time_t started, until, tried, ended;
    long row;                    /* the newest row of the controller's event log that was looked at */
    int released;                /* the door is out of the lockdown; the schedule link is not back yet */
    int left;                    /* by the controller's log it left the lockdown, and nobody here released it */
    int opened_s;                /* the door was opened this many seconds after it was locked down; -1: not seen */
    pid_t helper;
} doortest;

/* Lock the door down for `seconds`. 0, or -1 with `v->fault` set: then the door is not locked down, or `t->door` is still set and
 * doortest_end has to be tried again. */
int doortest_begin(doortest *t, const char *state_dir, vapix *v, const char *id, const char *door, int seconds);

/* Release the door and put everything back. `keep`: a real lockdown of this door begins, so it stays locked down, and only what would end that is
 * put away. 0; 1: over as well, but the door's own schedule is gone from the controller, so the settings have to be applied again; or -1 with
 * `v->fault` set: try again. */
int doortest_end(doortest *t, const char *state_dir, vapix *v, int keep);

/* While a test runs, a few times a second: why it should end now ("opened", "time"), or NULL. */
const char *doortest_watch(doortest *t, vapix *v);

/* At the start: 1 if an earlier run left a test behind (`t` is set, and it is due for doortest_end). */
int doortest_recover(doortest *t, const char *state_dir);

/* The helper process: entry-link --end-test <state dir> <test id> <seconds>, with the controller's address and login in the environment. */
int doortest_helper(int argc, char **argv);

#endif
