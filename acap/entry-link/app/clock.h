/* The controller's clock (audit 2026-12-22, ENT-2): every schedule is in the controller's local time, so its time zone must be the site's, and
 * its time must come from a time server. VAPIX time.cgi and ntp.cgi (sim/reference/AXIS-TIME.md). */
#ifndef ENTRY_LINK_CLOCK_H
#define ENTRY_LINK_CLOCK_H

#include "vapix.h"

typedef struct {
    char timezone[64];      /* as the controller says; "": not known */
    char servers[256];      /* the time servers it uses, separated by spaces */
    int synced;             /* 1 or 0; -1: the controller did not say */
} clock_state;

/* Read the time zone and time servers into `c` (what cannot be read stays empty). */
void clock_read(vapix *v, clock_state *c);

/* Make the controller's time zone `wanted` (an IANA name). 0 when it is, also if it was already; -1 with `v->fault` set when it is not. */
int clock_set_zone(vapix *v, const char *wanted);

/* See that the controller has a time server. One that is set up and works is left alone; ours (`servers`: up to 4 names, separated by commas)
 * are set when it has none, or when `wrong` (the cloud says the clock is off) and it has not synced. 1 when it changed something. */
int clock_ensure_server(vapix *v, const char *servers, int wrong);

#endif
