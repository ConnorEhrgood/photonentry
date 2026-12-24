#define _GNU_SOURCE
#include "doortest.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/wait.h>
#include <unistd.h>

#include "door.h"
#include "util.h"

#define FILE_NAME "lockdown-test.json"
#define LOCK_NAME "lockdown-test.lock"
#define TOKEN "pe-t-test"        /* the schedule and the door schedule made for a test; "pe-": apply.c removes what is left of them */
#define HELPER_LATE_S 4          /* the helper waits this much longer than entry-link, */
#define SCHEDULE_LATE_S 8        /* and the controller's own schedule this much longer; both count from before the door is locked down */
#define SCHEDULE_EARLY_S 30      /* it begins this long before the test: a clock set back by more than that ends the test */
#define HELPER_READY_MS 8000

extern char **environ;

static const char *text_of(const cJSON *o, const char *key) {
    const cJSON *s = cJSON_GetObjectItemCaseSensitive(o, key);
    return cJSON_IsString(s) ? s->valuestring : "";
}

static int refuse(vapix *v, const char *why) {
    copy_text(v->fault, sizeof v->fault, why);
    return -1;
}

/* -- the file that says which test is on: whoever ends the test holds the lock, so that the helper never releases a door that is locked down for
 * another reason meanwhile -- */

static int lock_file(const char *dir) {
    char path[1024];
    path_join(path, sizeof path, dir, LOCK_NAME);
    int fd = open(path, O_RDWR | O_CREAT | O_CLOEXEC, 0600);
    while (fd >= 0 && flock(fd, LOCK_EX) != 0) {}
    return fd;
}

static cJSON *read_test(const char *dir) {
    char path[1024];
    path_join(path, sizeof path, dir, FILE_NAME);
    char *text = read_file(path, NULL);
    cJSON *o = text ? cJSON_Parse(text) : NULL;
    free(text);
    return o;
}

static int write_test(const doortest *t, const char *dir) {
    cJSON *o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "id", t->id);
    cJSON_AddStringToObject(o, "door", t->door);
    cJSON_AddStringToObject(o, "schedule", t->schedule);
    char *text = cJSON_PrintUnformatted(o);
    cJSON_Delete(o);
    char path[1024];
    path_join(path, sizeof path, dir, FILE_NAME);
    int rc = write_file_atomic(path, text, strlen(text), 0600);
    free(text);
    return rc;
}

/* -- the controller's own end -- */

static int call(vapix *v, const char *endpoint, const char *method, const char *key, cJSON *item) {
    cJSON *msg = cJSON_CreateObject();
    cJSON_AddItemToArray(cJSON_AddArrayToObject(msg, key), item);
    cJSON *out = vapix_call(v, endpoint, method, msg);
    if (!out) return -1;
    cJSON_Delete(out);
    return 0;
}

static cJSON *state_of(const char *schedule, const char *action) {
    cJSON *st = cJSON_CreateObject();
    cJSON_AddItemToArray(cJSON_AddArrayToObject(st, "ScheduleToken"), cJSON_CreateString(schedule));
    cJSON_AddStringToObject(st, "EnterAction", action);
    return st;
}

/* A door schedule that does nothing during the test and releases the lockdown outside it (Axis: the first active schedule's action applies when it
 * becomes the first), linked to the door. The door's own link is kept in `t->schedule`. */
static int schedule_end(doortest *t, vapix *v, int seconds) {
    cJSON *data = vapix_cgi(v, "time.cgi", "getDateTimeInfo", NULL);
    struct tm tm;
    memset(&tm, 0, sizeof tm);
    int known = strptime(text_of(data, "localDateTime"), "%Y-%m-%dT%H:%M:%S", &tm) != NULL;
    cJSON_Delete(data);
    if (!known) return refuse(v, "the controller does not say what time it is, so its own end of the test cannot be set");
    time_t local = timegm(&tm), from = local - SCHEDULE_EARLY_S, to = local + seconds + SCHEDULE_LATE_S;     /* local times, only counted in UTC */
    char a[32], b[32], ical[256];
    strftime(a, sizeof a, "%Y%m%dT%H%M%S", gmtime_r(&from, &tm));
    strftime(b, sizeof b, "%Y%m%dT%H%M%S", gmtime_r(&to, &tm));
    snprintf(ical, sizeof ical, "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nDTSTART:%s\r\nDTEND:%s\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n", a, b);
    cJSON *s = cJSON_CreateObject();
    cJSON_AddStringToObject(s, "token", TOKEN);
    cJSON_AddStringToObject(s, "Name", "PhotonEntry lockdown test");
    cJSON_AddStringToObject(s, "Description", "");
    cJSON_AddArrayToObject(s, "Attribute");
    cJSON_AddStringToObject(s, "ScheduleDefinition", ical);
    cJSON_AddStringToObject(s, "ExceptionScheduleDefinition", "");
    if (call(v, "schedule", "axsch:SetSchedule", "Schedule", s) != 0) return -1;
    cJSON *d = cJSON_CreateObject();
    cJSON_AddStringToObject(d, "token", TOKEN);
    cJSON_AddStringToObject(d, "Name", "PhotonEntry lockdown test");
    cJSON_AddStringToObject(d, "Description", "");
    cJSON *states = cJSON_CreateArray(), *one = cJSON_CreateObject();
    cJSON_AddItemToArray(states, state_of(TOKEN, "NoAction"));
    cJSON_AddItemToArray(states, state_of("standard_always", "LockDownRelease"));
    cJSON_AddItemToObject(one, "ScheduledState", states);
    cJSON_AddItemToArray(cJSON_AddArrayToObject(d, "DoorSchedule"), one);
    if (call(v, "doorcontrol", "axtdc:SetDoorScheduleConfiguration", "DoorScheduleConfiguration", d) != 0) return -1;
    char had[sizeof t->schedule];
    if (door_schedule_link(v, t->door, NULL, had, sizeof had) != 0) return -1;
    if (strcmp(had, TOKEN) != 0) snprintf(t->schedule, sizeof t->schedule, "%s", had);
    return 0;
}

/* Best effort: what stays goes with the hourly check of the settings (apply.c removes every "pe-" object they do not name). */
static void remove_schedule(vapix *v) {
    if (call(v, "doorcontrol", "axtdc:RemoveDoorScheduleConfiguration", "Token", cJSON_CreateString(TOKEN)) != 0
        || call(v, "schedule", "axsch:RemoveSchedule", "Token", cJSON_CreateString(TOKEN)) != 0) LOG_WARN("the test's schedule is not removed yet: %s", v->fault);
}

/* -- the helper process -- */

static volatile sig_atomic_t told = 0;
static void on_told(int sig) { (void)sig; told = 1; }

static int is_on(const char *dir, const char *id, char *door, size_t size) {
    cJSON *o = read_test(dir);
    int same = strcmp(text_of(o, "id"), id) == 0;
    if (same) snprintf(door, size, "%s", text_of(o, "door"));
    cJSON_Delete(o);
    return same && door[0];
}

int doortest_helper(int argc, char **argv) {
    if (argc != 5) return 2;
    for (int fd = 3; fd < 1024; fd++) close(fd);         /* entry-link's sockets: its port must be free if it starts again meanwhile */
    const char *dir = argv[2], *id = argv[3], *base = getenv("ENTRY_LINK_VAPIX");
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_told;                             /* told to stop (the app is stopped or removed): the test ends now */
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);
    vapix v = {base, getenv("ENTRY_LINK_VAPIX_USER"), getenv("ENTRY_LINK_VAPIX_PASS"), http_client_new(), "", 0};
    char door[80] = "", mode[DOOR_MODE_MAX];
    time_t until = mono_now() + atoi(argv[4]) + HELPER_LATE_S;
    if (!base || !v.http || !is_on(dir, id, door, sizeof door) || door_mode(&v, door, mode) != 0) return 1;
    if (write(STDOUT_FILENO, "ready\n", 6) != 6) return 1;
    close(STDOUT_FILENO);
    while (is_on(dir, id, door, sizeof door)) {
        if (told || mono_now() >= until) {
            int fd = lock_file(dir), done = !is_on(dir, id, door, sizeof door) || door_end_lockdown(&v, door) == 0;
            if (fd >= 0) close(fd);
            if (done) {
                LOG_WARN("lockdown test at %s: ended by the helper", door);
                return 0;
            }
            LOG_ERR("lockdown test at %s not ended yet: %s", door, v.fault);
        }
        struct timespec ts = {told ? 1 : 0, told ? 0 : 500000000L};
        nanosleep(&ts, NULL);
    }
    return 0;
}

/* Start the helper and wait until it has reached the controller by itself. 0, or -1. */
static int start_helper(doortest *t, const char *dir, const vapix *v, int seconds) {
    int out[2];
    if (pipe2(out, O_CLOEXEC) != 0) return -1;
    char base[600], user[300], pass[300], secs[16];
    snprintf(base, sizeof base, "ENTRY_LINK_VAPIX=%s", v->base);
    snprintf(user, sizeof user, "ENTRY_LINK_VAPIX_USER=%s", v->user ? v->user : "");
    snprintf(pass, sizeof pass, "ENTRY_LINK_VAPIX_PASS=%s", v->pass ? v->pass : "");
    snprintf(secs, sizeof secs, "%d", seconds);
    size_t n = 0;
    while (environ[n]) n++;
    char **env = calloc(n + 4, sizeof *env);
    if (!env) { close(out[0]); close(out[1]); return -1; }
    env[0] = base; env[1] = user; env[2] = pass;          /* the first of a name counts */
    memcpy(env + 3, environ, n * sizeof *env);
    char *argv[] = {"entry-link", "--end-test", (char *)dir, t->id, secs, NULL};
    posix_spawn_file_actions_t fa;
    posix_spawnattr_t at;
    sigset_t none;
    sigemptyset(&none);
    posix_spawn_file_actions_init(&fa);
    posix_spawn_file_actions_adddup2(&fa, out[1], STDOUT_FILENO);
    posix_spawnattr_init(&at);
    posix_spawnattr_setsigmask(&at, &none);
    posix_spawnattr_setflags(&at, POSIX_SPAWN_SETSID | POSIX_SPAWN_SETSIGMASK);     /* a session of its own: a signal to entry-link's is not for it */
    int rc = posix_spawn(&t->helper, "/proc/self/exe", &fa, &at, argv, env);
    posix_spawn_file_actions_destroy(&fa);
    posix_spawnattr_destroy(&at);
    free(env);
    close(out[1]);
    char said[8] = "";
    struct pollfd p = {out[0], POLLIN, 0};
    int ready = rc == 0 && poll(&p, 1, HELPER_READY_MS) == 1 && read(out[0], said, sizeof said - 1) >= 5 && strncmp(said, "ready", 5) == 0;
    close(out[0]);
    if (rc != 0) t->helper = 0;
    return ready ? 0 : -1;
}

static void stop_helper(doortest *t) {
    if (t->helper <= 0) return;
    kill(t->helper, SIGKILL);                             /* not SIGTERM, which means: release the door */
    while (waitpid(t->helper, NULL, 0) < 0 && errno == EINTR) {}
    t->helper = 0;
}

/* -- the test -- */

/* The newest row of the controller's event log, or -1. */
static long newest_row(vapix *v) {
    cJSON *msg = cJSON_CreateObject();
    cJSON_AddBoolToObject(msg, "Descending", 1);
    cJSON_AddNumberToObject(msg, "Limit", 1);
    cJSON *out = vapix_call(v, "eventlogger", "axlog:FetchEvents", msg);
    if (!out) return -1;
    const cJSON *row = cJSON_GetObjectItemCaseSensitive(cJSON_GetArrayItem(cJSON_GetObjectItemCaseSensitive(out, "Event"), 0), "rowid");
    long n = cJSON_IsNumber(row) ? (long)row->valuedouble : 0;
    cJSON_Delete(out);
    return n;
}

int doortest_begin(doortest *t, const char *state_dir, vapix *v, const char *id, const char *door, int seconds) {
    if (t->door[0]) return refuse(v, "another lockdown test is not over yet");
    if (t->ended && mono_now() - t->ended < DOORTEST_PAUSE_S) return refuse(v, "a lockdown test ended a moment ago: wait a few seconds");
    if (strlen(id) >= sizeof t->id || !door[0] || strlen(door) >= sizeof t->door) return refuse(v, "no such door");
    if (seconds < 1 || seconds > DOORTEST_MAX_S) seconds = DOORTEST_MAX_S;
    char mode[DOOR_MODE_MAX], contact[DOOR_MODE_MAX];
    if (door_state(v, door, mode, contact) != 0) return -1;
    if (strcmp(mode, "LockedDown") == 0) return refuse(v, "the door is locked down already");
    if (strcmp(contact, "Open") == 0) return refuse(v, "the door is open: close it first");
    long row = newest_row(v);
    if (row < 0) return -1;
    memset(t, 0, sizeof *t);
    snprintf(t->id, sizeof t->id, "%s", id);
    snprintf(t->door, sizeof t->door, "%s", door);
    t->row = row;
    t->opened_s = -1;
    time_t begun = mono_now();
    /* Every way to end it, before the door is locked down. */
    int rc = schedule_end(t, v, seconds);
    if (rc == 0 && write_test(t, state_dir) != 0) rc = refuse(v, "the test cannot be written to the controller's disk");
    if (rc == 0) rc = door_schedule_link(v, door, TOKEN, NULL, 0);
    if (rc == 0 && start_helper(t, state_dir, v, seconds) != 0) rc = refuse(v, "the helper that would end the test did not start");
    /* The controller's own end counts from `begun`: with one this slow it could be over before the door is locked down, and then it ends nothing. */
    time_t latest = begun + seconds + HELPER_LATE_S - 1;
    if (rc == 0 && mono_now() >= latest) rc = refuse(v, "the controller answers too slowly for a test: try again later");
    if (rc == 0) {
        rc = door_lockdown(v, door);
        if (rc == 0 && (door_mode(v, door, mode) != 0 || strcmp(mode, "LockedDown") != 0)) rc = refuse(v, "the controller did not lock the door down");
    }
    if (rc == 0) {
        t->started = mono_now();
        t->until = t->started + seconds < latest ? t->started + seconds : latest;
        return 0;
    }
    char why[sizeof v->fault];
    memcpy(why, v->fault, sizeof why);
    /* What the cloud makes of these words: app/locktests.py MAY_HOLD. */
    if (doortest_end(t, state_dir, v, 0) < 0) snprintf(v->fault, FAULT_MAX, "the door may be locked down until the controller answers: %.400s", why);
    else memcpy(v->fault, why, sizeof why);
    return -1;
}

/* Link the door to its own schedule again. Settings that arrived while the test could not be ended have done that already, perhaps with another
 * schedule or none: then theirs stays, or a door would stand open by hours that somebody took away. `lost`: the controller does not take the old one
 * (it was removed meanwhile), so the door has none until the settings are applied again. 0, or -1: try again. */
static int own_schedule_back(doortest *t, vapix *v, int *lost) {
    char now[sizeof t->schedule];
    if (door_schedule_link(v, t->door, NULL, now, sizeof now) != 0) return -1;
    if (strcmp(now, TOKEN) != 0 || door_schedule_link(v, t->door, t->schedule, NULL, 0) == 0) return 0;
    if (!v->answered || !t->schedule[0] || door_schedule_link(v, t->door, "", NULL, 0) != 0) return -1;
    LOG_WARN("door %s: its schedule %s is gone from the controller; the settings are applied again", t->door, t->schedule);
    *lost = 1;
    return 0;
}

int doortest_end(doortest *t, const char *state_dir, vapix *v, int keep) {
    if (!t->door[0]) return 0;
    t->tried = mono_now();
    if (!keep) {
        if (!t->released && door_end_lockdown(v, t->door) != 0) return -1;
        t->released = 1;
    }
    /* The test's schedule must go before anybody locks this door down for real: it would release that lockdown too. Then the door's own schedule
     * says how it stands now. */
    int lost = 0;
    if (own_schedule_back(t, v, &lost) != 0 || (!keep && door_release(v, t->door) != 0)) return -1;
    remove_schedule(v);
    stop_helper(t);
    int fd = lock_file(state_dir);
    char path[1024];
    path_join(path, sizeof path, state_dir, FILE_NAME);
    unlink(path);
    if (fd >= 0) close(fd);
    t->door[0] = '\0';
    t->ended = mono_now();
    return lost;
}

const char *doortest_watch(doortest *t, vapix *v) {
    if (!t->door[0] || (t->tried && mono_now() - t->tried < 1)) return NULL;
    if (t->released || mono_now() >= t->until) return "time";
    char mode[DOOR_MODE_MAX];
    int known = door_mode(v, t->door, mode) == 0;
    /* Released by something else (the controller's own schedule after its clock was moved, somebody at its web page): whoever gets out now has not
     * tried a lockdown. */
    if (known && strcmp(mode, "LockedDown") != 0) return "released";
    cJSON *msg = cJSON_CreateObject();
    cJSON_AddNumberToObject(msg, "RowID", (double)t->row);
    cJSON *out = vapix_call(v, "eventlogger", "axlog:FetchEvents", msg);
    const cJSON *row, *kv;
    cJSON_ArrayForEach(row, cJSON_GetObjectItemCaseSensitive(out, "Event")) {
        const cJSON *n = cJSON_GetObjectItemCaseSensitive(row, "rowid");
        if (cJSON_IsNumber(n) && (long)n->valuedouble > t->row) t->row = (long)n->valuedouble;
        int contact = 0, is_mode = 0, open = 0, down = 0, ours = 0;
        cJSON_ArrayForEach(kv, cJSON_GetObjectItemCaseSensitive(row, "KeyValues")) {
            const char *k = text_of(kv, "Key"), *val = text_of(kv, "Value");
            contact |= strcmp(k, "topic2") == 0 && strcmp(val, "DoorPhysicalState") == 0;
            is_mode |= strcmp(k, "topic2") == 0 && strcmp(val, "DoorMode") == 0;
            open |= strcmp(k, "State") == 0 && strcmp(val, "Open") == 0;
            down |= strcmp(k, "State") == 0 && strcmp(val, "LockedDown") == 0;
            ours |= strcmp(k, "DoorToken") == 0 && strcmp(val, t->door) == 0;
        }
        if (is_mode && ours) t->left = !down;                 /* in the log's order: released a moment before it opened is no way out of a lockdown */
        if (contact && open && ours && t->opened_s < 0 && !t->left) t->opened_s = (int)(mono_now() - t->started);
    }
    cJSON_Delete(out);
    return t->opened_s >= 0 ? "opened" : t->left ? "released" : NULL;
}

int doortest_recover(doortest *t, const char *state_dir) {
    memset(t, 0, sizeof *t);
    t->opened_s = -1;
    cJSON *o = read_test(state_dir);
    snprintf(t->id, sizeof t->id, "%s", text_of(o, "id"));
    snprintf(t->door, sizeof t->door, "%s", text_of(o, "door"));
    snprintf(t->schedule, sizeof t->schedule, "%s", text_of(o, "schedule"));
    cJSON_Delete(o);
    return t->door[0] != '\0';
}
