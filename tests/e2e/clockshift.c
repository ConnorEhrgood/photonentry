/* LD_PRELOAD for a test: entry-link's own clock (not the monotonic one) runs as many seconds off as the file CLOCKSHIFT_FILE says, and can be moved
 * at any moment, as a time server does. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static long shift(void) {
    const char *path = getenv("CLOCKSHIFT_FILE");
    FILE *f = path ? fopen(path, "r") : NULL;
    long s = 0;
    if (f && fscanf(f, "%ld", &s) != 1) s = 0;
    if (f) fclose(f);
    return s;
}

int clock_gettime(clockid_t id, struct timespec *ts) {
    static int (*real)(clockid_t, struct timespec *);
    if (!real) real = (int (*)(clockid_t, struct timespec *))dlsym(RTLD_NEXT, "clock_gettime");
    int rc = real(id, ts);
    if (rc == 0 && id == CLOCK_REALTIME) ts->tv_sec += shift();
    return rc;
}

time_t time(time_t *out) {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    if (out) *out = ts.tv_sec;
    return ts.tv_sec;
}
