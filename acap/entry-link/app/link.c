#define _GNU_SOURCE
#include "link.h"

#include <arpa/inet.h>
#include <errno.h>
#include <ifaddrs.h>
#include <netinet/in.h>
#include <openssl/crypto.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "../../vendor/cjson/cJSON.h"
#include "apply.h"
#include "clock.h"
#include "door.h"
#include "doortest.h"
#include "http.h"
#include "local.h"
#include "queue.h"
#include "reader.h"
#include "sign.h"
#include "tls.h"
#include "util.h"
#include "vapix.h"

#define APP_VERSION "0.1.0"
#define EVENTS_PER_SYNC 200
#define FETCH_LIMIT 200
#define DONE_RING 64
#define OVERRIDES 16                    /* locked-down doors opened by the emergency override and not locked down again yet */
#define OVERRIDE_MAX_S 300              /* locked down again after this at the latest, even if the controller still says "Accessed" */
#define RETRY_FAILED_S 60
#define REAPPLY_S 3600
#define CLOCK_S 600                     /* the clock's settings are read this often, and checked at once when the cloud says the clock is wrong */
#define INVENTORY_S 600
#define LOCKDOWN_TTL_S 300              /* COMMAND_TTL_S in the cloud: how long a lockdown and its release live, */
#define TEST_TTL_S 15                   /* and a lockdown test (`superseded`) */
#define LOCAL_MAX_FAILS 10              /* refused intercom requests per minute before every request is refused for the rest of it */

enum { SYNC_OK = 0, SYNC_NETWORK = -1, SYNC_PENDING = 1, SYNC_DISABLED = 2, SYNC_REFUSED = 3 };

static volatile sig_atomic_t stopping = 0;
static void on_signal(int sig) { (void)sig; stopping = 1; }

typedef struct {
    const link_config *cfg;
    EVP_PKEY *key;
    char pub[64], kid[17], claim[10];
    pthread_mutex_t mu;
    int claimed;
    /* persisted in state.json */
    long last_rowid, next_seq, applied_version, failed_version;
    char apply_error[1000];
    time_t failed_at, applied_at;
    /* settings.json: the newest settings received, {"version", "document"} */
    cJSON *settings;
    event_queue queue;
    cJSON *results;                      /* command results not yet delivered */
    char done_ids[DONE_RING][48];        /* commands already carried out (the cloud may hand one out twice) */
    int done_next;
    struct { char door[80]; time_t until; } overrides[OVERRIDES];       /* persisted too: a restart must not leave the door released */
    cJSON *locked_down;                  /* the doors locked down by the cloud's order (tokens), persisted: locked down again after a restart */
    cJSON *newest_order;                 /* per door and kind of order, when the newest one carried out expires (`superseded`) */
    doortest test;                       /* a lockdown somebody tries on one door (doortest.h) */
    char ending[16];                     /* why it was to end when the controller did not let it: tried every second until it does */
    char last_test[48];                  /* its command, persisted: the cloud may hand it out again after a restart that ended it */
    char *inventory_sent;                /* the inventory as last delivered */
    cJSON *inventory;                    /* the inventory as last read */
    time_t inventory_at, started;
    clock_state clock;                   /* the controller's time zone and time servers as last read */
    time_t clock_at;                     /* when; 0: read it now */
    int clock_wrong;                     /* the cloud refused our last request because of the time in it */
    struct { long offset; time_t since; int known; } cloud_clock[2];    /* `cloud_now`: this quarter of an hour, and the one before */
    char local_endpoint[80];             /* "10.152.0.20:8742" while the intercoms' endpoint is open */
    SSL_CTX *tls;                        /* HTTPS there, for the address `tls_ip`, once an intercom is to use it */
    char tls_ip[64], certificate[TLS_CERT_MAX];
    int tls_wanted;                      /* the settings have an intercom that is to use it: then the cloud knows the certificate's field */
    cJSON *encrypted;                    /* intercoms (ids) that have come over HTTPS as they should, persisted: from then on in no other way */
} link_state;

/* The cloud's time, which commands expire by. A reply says when it was written, not how long it was on its way (a held request can hang for most
 * of a minute, and an opening that arrives then must not be carried out): of the replies in the last quarters of an hour, the quickest counts. */
#define CLOUD_CLOCK_S 900

static void note_cloud_time(link_state *s, time_t cloud) {
    long offset = (long)(cloud - mono_now());
    if (!s->cloud_clock[0].known || mono_now() - s->cloud_clock[0].since >= CLOUD_CLOCK_S) {
        s->cloud_clock[1] = s->cloud_clock[0];
        if (mono_now() - s->cloud_clock[1].since >= 2 * CLOUD_CLOCK_S) s->cloud_clock[1].known = 0;         /* nothing heard for long: too old */
        s->cloud_clock[0].offset = offset;
        s->cloud_clock[0].since = mono_now();
        s->cloud_clock[0].known = 1;
    } else if (offset > s->cloud_clock[0].offset) {
        s->cloud_clock[0].offset = offset;
    }
}

static time_t cloud_now(const link_state *s) {
    if (!s->cloud_clock[0].known) return time(NULL);
    long offset = s->cloud_clock[0].offset;
    if (s->cloud_clock[1].known && s->cloud_clock[1].offset > offset) offset = s->cloud_clock[1].offset;
    return mono_now() + offset;
}

/* -- state on disk --------------------------------------------------------------------------------------------------------------------------- */

static void save_state(link_state *s) {
    cJSON *o = cJSON_CreateObject();
    cJSON_AddNumberToObject(o, "last_rowid", (double)s->last_rowid);
    cJSON_AddNumberToObject(o, "next_seq", (double)s->next_seq);
    cJSON_AddNumberToObject(o, "applied_version", (double)s->applied_version);
    cJSON_AddNumberToObject(o, "failed_version", (double)s->failed_version);
    cJSON_AddStringToObject(o, "apply_error", s->apply_error);
    cJSON_AddStringToObject(o, "claim_code", s->claim);
    cJSON *open = cJSON_AddArrayToObject(o, "overrides");
    for (int i = 0; i < OVERRIDES; i++) {
        if (s->overrides[i].door[0]) cJSON_AddItemToArray(open, cJSON_CreateString(s->overrides[i].door));
    }
    cJSON_AddItemToObject(o, "locked_down", cJSON_Duplicate(s->locked_down, 1));
    cJSON_AddStringToObject(o, "last_test", s->last_test);
    cJSON_AddItemToObject(o, "encrypted", cJSON_Duplicate(s->encrypted, 1));
    char *text = cJSON_Print(o);
    char path[1024];
    path_join(path, sizeof path, s->cfg->state_dir, "state.json");
    if (write_file_atomic(path, text, strlen(text), 0600) != 0) LOG_ERR("cannot write %s", path);
    free(text);
    cJSON_Delete(o);
}

static long num(const cJSON *o, const char *k, long dflt) {
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(o, k);
    return cJSON_IsNumber(v) ? (long)v->valuedouble : dflt;
}

static int overriding(const link_state *s, const char *door) {
    for (int i = 0; i < OVERRIDES; i++) if (strcmp(s->overrides[i].door, door) == 0) return 1;
    return 0;
}

static int load_state(link_state *s) {
    char path[1024];
    path_join(path, sizeof path, s->cfg->state_dir, "state.json");
    char *text = read_file(path, NULL);
    cJSON *o = text ? cJSON_Parse(text) : NULL;
    free(text);
    s->last_rowid = num(o, "last_rowid", 0);
    s->next_seq = num(o, "next_seq", 1);
    s->applied_version = num(o, "applied_version", 0);
    s->failed_version = num(o, "failed_version", 0);
    const cJSON *e = cJSON_GetObjectItemCaseSensitive(o, "apply_error");
    snprintf(s->apply_error, sizeof s->apply_error, "%s", cJSON_IsString(e) ? e->valuestring : "");
    const cJSON *lt = cJSON_GetObjectItemCaseSensitive(o, "last_test");
    snprintf(s->last_test, sizeof s->last_test, "%s", cJSON_IsString(lt) ? lt->valuestring : "");
    const cJSON *c = cJSON_GetObjectItemCaseSensitive(o, "claim_code");
    int rc = 0;
    if (cJSON_IsString(c) && strlen(c->valuestring) == 9) snprintf(s->claim, sizeof s->claim, "%s", c->valuestring);
    else rc = claim_code_new(s->claim);
    /* Locked down again at once (`until` 0), the open ones and all others: whether a controller remembers a lockdown when it restarts is not
     * documented, and one that does not would follow the door's unlock schedule in the middle of an incident. */
    static const char *const LISTS[] = {"overrides", "locked_down"};
    int n = 0;
    for (int i = 0; i < 2; i++) {
        const cJSON *door;
        cJSON_ArrayForEach(door, cJSON_GetObjectItemCaseSensitive(o, LISTS[i])) {
            if (!cJSON_IsString(door) || overriding(s, door->valuestring)) continue;
            if (n < OVERRIDES) snprintf(s->overrides[n++].door, sizeof s->overrides[0].door, "%s", door->valuestring);
        }
    }
    s->locked_down = cJSON_DetachItemFromObjectCaseSensitive(o, "locked_down");
    if (!cJSON_IsArray(s->locked_down)) { cJSON_Delete(s->locked_down); s->locked_down = cJSON_CreateArray(); }
    s->encrypted = cJSON_DetachItemFromObjectCaseSensitive(o, "encrypted");
    if (!cJSON_IsArray(s->encrypted)) { cJSON_Delete(s->encrypted); s->encrypted = cJSON_CreateArray(); }
    s->newest_order = cJSON_CreateObject();
    cJSON_Delete(o);
    /* Events queued but not acknowledged keep their numbers; new ones continue after the highest. */
    const cJSON *ev;
    cJSON_ArrayForEach(ev, s->queue.events) if (num(ev, "seq", 0) >= s->next_seq) s->next_seq = num(ev, "seq", 0) + 1;

    path_join(path, sizeof path, s->cfg->state_dir, "settings.json");
    text = read_file(path, NULL);
    s->settings = text ? cJSON_Parse(text) : NULL;
    free(text);
    return rc;
}

static void save_settings(link_state *s) {
    char *text = cJSON_PrintUnformatted(s->settings);
    char path[1024];
    path_join(path, sizeof path, s->cfg->state_dir, "settings.json");
    if (write_file_atomic(path, text, strlen(text), 0600) != 0) LOG_ERR("cannot write %s", path);
    free(text);
}

/* -- signed requests --------------------------------------------------------------------------------------------------------------------- */

static http_result post(link_state *s, http_client *http, const char *path, const char *body, long timeout_s) {
    char header[300], line[340], url[512];
    if (sign_request(s->key, (long)time(NULL), NULL, "POST", path, body, strlen(body), header, sizeof header) != 0) {
        http_result r;
        memset(&r, 0, sizeof r);
        snprintf(r.error, sizeof r.error, "cannot sign the request");
        r.body = calloc(1, 1);
        return r;
    }
    snprintf(line, sizeof line, "X-PhotonEntry-Link: %s", header);
    snprintf(url, sizeof url, "%s%s", s->cfg->cloud, path);
    return http_post_json(http, url, body, strlen(body), NULL, NULL, line, timeout_s);
}

/* A refusal because of the time in the request (HTTP 401, "code": "clock"): our key is fine, the controller's clock is not. */
static int note_clock(link_state *s, const http_result *r) {
    cJSON *o = r->status == 401 ? cJSON_Parse(r->body) : NULL;
    const cJSON *code = cJSON_GetObjectItemCaseSensitive(o, "code");
    int wrong = cJSON_IsString(code) && strcmp(code->valuestring, "clock") == 0;
    cJSON_Delete(o);
    pthread_mutex_lock(&s->mu);
    if (wrong && !s->clock_wrong) s->clock_at = 0;
    if (r->status) s->clock_wrong = wrong;
    pthread_mutex_unlock(&s->mu);
    if (wrong) LOG_ERR("the cloud refused us because this controller's clock is wrong: check its time servers");
    return wrong;
}

static int hello(link_state *s, http_client *http) {
    cJSON *req = cJSON_CreateObject();
    cJSON_AddStringToObject(req, "public_key", s->pub);
    cJSON_AddStringToObject(req, "claim_code", s->claim);
    cJSON *dev = cJSON_AddObjectToObject(req, "device");
    cJSON_AddStringToObject(dev, "model", s->cfg->model);
    cJSON_AddStringToObject(dev, "serial", s->cfg->serial);
    cJSON_AddStringToObject(dev, "firmware", s->cfg->firmware);
    cJSON_AddStringToObject(dev, "app_version", APP_VERSION);
    char *body = cJSON_PrintUnformatted(req);
    cJSON_Delete(req);
    http_result r = post(s, http, "/link/v1/hello", body, 30);
    free(body);
    int rc = SYNC_NETWORK;
    note_clock(s, &r);
    cJSON *out = r.status == 200 ? cJSON_Parse(r.body) : NULL;
    const cJSON *st = cJSON_GetObjectItemCaseSensitive(out, "state");
    if (cJSON_IsString(st)) {
        rc = strcmp(st->valuestring, "claimed") == 0 ? SYNC_OK : strcmp(st->valuestring, "disabled") == 0 ? SYNC_DISABLED : SYNC_PENDING;
    } else if (r.status) {
        LOG_WARN("hello refused: HTTP %ld", r.status);
        rc = SYNC_REFUSED;
    } else {
        LOG_WARN("hello failed: %s", r.error);
    }
    cJSON_Delete(out);
    http_result_free(&r);
    return rc;
}

/* -- commands and settings ------------------------------------------------------------------------------------------------------------------ */

static void add_result(link_state *s, const char *id, int ok, const char *error) {
    cJSON *r = cJSON_CreateObject();
    cJSON_AddStringToObject(r, "id", id);
    cJSON_AddBoolToObject(r, "ok", ok);
    if (error && error[0]) cJSON_AddStringToObject(r, "error", error);
    cJSON_AddItemToArray(s->results, r);
}

/* A locked-down door opened by the emergency override is locked down again as soon as its access time is over (the controller ends it when the
 * door closes). Forgotten when the lockdown is released, or sent again. Called with the lock held. */
static void forget_override(link_state *s, const char *door) {
    for (int i = 0; i < OVERRIDES; i++) if (strcmp(s->overrides[i].door, door) == 0) s->overrides[i].door[0] = '\0';
}

/* Keep, or drop, a name in a list of them (the doors that are locked down, the intercoms on HTTPS). Called with the lock held; the caller saves the
 * state. */
static void remember(cJSON *list, const char *name, int on) {
    for (int i = cJSON_GetArraySize(list); i-- > 0;) {
        const cJSON *known = cJSON_GetArrayItem(list, i);
        if (!cJSON_IsString(known) || strcmp(known->valuestring, name) == 0) cJSON_DeleteItemFromArray(list, i);
    }
    if (on) cJSON_AddItemToArray(list, cJSON_CreateString(name));
}

static int remembered(const cJSON *list, const char *name) {
    const cJSON *known;
    cJSON_ArrayForEach(known, list) if (cJSON_IsString(known) && strcmp(known->valuestring, name) == 0) return 1;
    return 0;
}

static int run_override(link_state *s, vapix *v, const char *door) {
    int slot = 0;
    char mode[DOOR_MODE_MAX];
    /* Not locked down: the lockdown ended while this was on its way, or never reached the door. Then it is a plain opening, or the door would be
     * locked down afterward with nobody to release it. */
    if (!overriding(s, door) && door_mode(v, door, mode) == 0 && strcmp(mode, "LockedDown") != 0) return door_access(v, door);
    forget_override(s, door);
    while (slot < OVERRIDES && s->overrides[slot].door[0]) slot++;
    if (slot == OVERRIDES || strlen(door) >= sizeof s->overrides[0].door) {
        snprintf(v->fault, sizeof v->fault, "too many doors opened during a lockdown at once");
        return -1;
    }
    snprintf(s->overrides[slot].door, sizeof s->overrides[slot].door, "%s", door);
    s->overrides[slot].until = mono_now() + OVERRIDE_MAX_S;
    save_state(s);                          /* before the door is released: whatever happens next, it is locked down again */
    return door_override(v, door);
}

static void end_overrides(link_state *s, vapix *v) {
    for (int i = 0; i < OVERRIDES; i++) {
        const char *door = s->overrides[i].door;
        if (!door[0] || (mono_now() < s->overrides[i].until && door_in_use(v, door))) continue;
        if (door_lockdown(v, door) != 0) {
            LOG_ERR("door %s not locked down again yet: %s", door, v->fault);
            continue;                       /* tried again at the next poll */
        }
        LOG_INFO("door %s is locked down again", door);
        s->overrides[i].door[0] = '\0';
        save_state(s);
    }
}

/* Queue an event of our own (not from the controller's log), numbered with the controller's. Takes ownership of source and data. Called with the
 * lock held. */
static void record_held(link_state *s, const char *topic, cJSON *source, cJSON *data) {
    if (queue_size(&s->queue) >= QUEUE_CAP) {
        LOG_WARN("event queue full; %s not recorded", topic);
        cJSON_Delete(source);
        cJSON_Delete(data);
        return;
    }
    cJSON *ev = cJSON_CreateObject();
    cJSON_AddNumberToObject(ev, "seq", (double)s->next_seq);
    char clock[32];
    now_iso(clock, sizeof clock);
    cJSON_AddStringToObject(ev, "occurred_at", clock);
    cJSON_AddStringToObject(ev, "topic", topic);
    cJSON_AddItemToObject(ev, "source", source);
    cJSON_AddItemToObject(ev, "data", data);
    cJSON_AddStringToObject(ev, "ref", "");
    if (queue_push(&s->queue, ev) == 0) {
        s->next_seq++;
        save_state(s);
    }
}

static void record_local(link_state *s, const char *topic, cJSON *source, cJSON *data) {
    pthread_mutex_lock(&s->mu);
    record_held(s, topic, source, data);
    pthread_mutex_unlock(&s->mu);
}

/* -- the installer's lockdown test (doortest.h); all called with the lock held -- */

static void add_number(cJSON *data, const char *key, long n) {
    char text[24];
    snprintf(text, sizeof text, "%ld", n);
    cJSON_AddStringToObject(data, key, text);
}

static void note_test(link_state *s, const doortest *t, const char *topic, const char *why) {
    cJSON *source = cJSON_CreateObject(), *data = cJSON_CreateObject();
    cJSON_AddStringToObject(source, "DoorToken", t->door);
    cJSON_AddStringToObject(data, "Test", t->id);
    if (why) cJSON_AddStringToObject(data, "Why", why);
    if (why && t->started) add_number(data, "After", (long)(mono_now() - t->started));      /* not known after a restart */
    if (why && t->opened_s >= 0) add_number(data, "OpenedAfter", t->opened_s);
    record_held(s, topic, source, data);
}

/* End the test that is on, if there is one. 0 when none is (any more), or -1 with `v->fault` set: the main thread goes on trying. Not for a real
 * lockdown that could not take the door over: the cloud sends that again, and until then the test ends as it would have. */
static int end_test(link_state *s, vapix *v, const char *why) {
    if (!s->test.door[0]) return 0;
    doortest was = s->test;
    int rc = doortest_end(&s->test, s->cfg->state_dir, v, strcmp(why, "lockdown") == 0);
    if (rc < 0) {
        LOG_ERR("the lockdown test at %s is not over yet: %s", was.door, v->fault);
        if (why != s->ending && strcmp(why, "lockdown") != 0) snprintf(s->ending, sizeof s->ending, "%s", why);
        return -1;
    }
    if (rc > 0) s->applied_at = 0;               /* the control thread applies the settings again */
    LOG_INFO("the lockdown test at %s is over: %s", was.door, why);
    note_test(s, &was, "PhotonEntry/LockdownTest/Ended", why);
    s->ending[0] = '\0';                         /* last: `why` may be it */
    return 0;
}

static int run_test(link_state *s, vapix *v, const char *id, const char *door, int seconds) {
    /* Also while the emergency override has it open: the end of the test would release the real lockdown. */
    if (remembered(s->locked_down, door) || overriding(s, door)) {
        snprintf(v->fault, sizeof v->fault, "the door is locked down already");
        return -1;
    }
    if (strcmp(s->last_test, id) == 0) {
        snprintf(v->fault, sizeof v->fault, "this test was ended by a restart");
        return -1;
    }
    snprintf(s->last_test, sizeof s->last_test, "%s", id);
    save_state(s);
    if (doortest_begin(&s->test, s->cfg->state_dir, v, id, door, seconds) != 0) return -1;
    note_test(s, &s->test, "PhotonEntry/LockdownTest/Started", NULL);
    return 0;
}

/* Whether a newer order of the same kind was carried out at this door already. The cloud hands a command out again when it has no answer, and two
 * requests are open at once, so an old "lock down" can arrive after the release, or an old "unlock" after "lock": carried out, it would undo what
 * somebody wanted last, and nobody would know. Orders of one kind live equally long (COMMAND_TTL_S in the cloud), so the one that expires later is
 * the newer one. */
static int superseded(link_state *s, const char *kind, const char *door, time_t expires) {
    const char *group = strncmp(kind, "lockdown", 8) == 0 ? "lockdown" : strcmp(kind, "lock") == 0 || strcmp(kind, "unlock") == 0 ? "lock" : NULL;
    if (!group) return 0;
    int test = strcmp(kind, "lockdown_test") == 0;
    if (test) expires += LOCKDOWN_TTL_S - TEST_TTL_S;                   /* as if it lived as long as the others */
    char key[140];
    snprintf(key, sizeof key, "%s %s", group, door);
    if (num(s->newest_order, key, 0) > (long)expires) return 1;
    if (test) return 0;                                                 /* a real order that was lost still counts after a test */
    cJSON_DeleteItemFromObjectCaseSensitive(s->newest_order, key);
    if (cJSON_GetArraySize(s->newest_order) < 256) cJSON_AddNumberToObject(s->newest_order, key, (double)expires);
    return 0;
}

static void run_command(link_state *s, vapix *v, const cJSON *cmd) {
    const cJSON *id = cJSON_GetObjectItemCaseSensitive(cmd, "id");
    const cJSON *kind = cJSON_GetObjectItemCaseSensitive(cmd, "kind");
    const cJSON *door = cJSON_GetObjectItemCaseSensitive(cmd, "door");
    const cJSON *exp = cJSON_GetObjectItemCaseSensitive(cmd, "expires_at");
    if (!cJSON_IsString(id) || !cJSON_IsString(kind) || !cJSON_IsString(door) || !cJSON_IsString(exp)) return;
    for (int i = 0; i < DONE_RING; i++) if (strcmp(s->done_ids[i], id->valuestring) == 0) return;   /* already carried out and reported */
    snprintf(s->done_ids[s->done_next], sizeof s->done_ids[0], "%s", id->valuestring);
    s->done_next = (s->done_next + 1) % DONE_RING;

    time_t expires = parse_iso_utc(exp->valuestring);
    if (expires < 0 || cloud_now(s) >= expires) {                 /* by the cloud's clock, which set it */
        LOG_WARN("command %s (%s) arrived after it expired; not carried out", id->valuestring, kind->valuestring);
        add_result(s, id->valuestring, 0, "expired before it arrived");
        return;
    }
    const char *k = kind->valuestring, *d = door->valuestring;
    if (superseded(s, k, d, expires)) {
        LOG_WARN("command %s (%s on %s) arrived after a newer one; not carried out", id->valuestring, k, d);
        add_result(s, id->valuestring, 0, "a newer command was carried out before it arrived");
        return;
    }
    int rc, testing = strcmp(s->test.door, d) == 0;
    /* Anything else that is wanted of a door ends a test there first. Above all a real lockdown (the door stays locked down for it): what ends the
     * test would end the lockdown too. */
    if (testing && (strncmp(k, "lockdown", 8) == 0 || strcmp(k, "override_access") == 0) && end_test(s, v, strcmp(k, "lockdown") == 0 ? "lockdown" : "stopped") != 0) {
        char why[sizeof v->fault];
        memcpy(why, v->fault, sizeof why);
        snprintf(v->fault, FAULT_MAX, "a lockdown test there is not over yet: %.400s", why);
        rc = -1;
    }
    else if (strcmp(k, "lockdown_test") == 0) rc = run_test(s, v, id->valuestring, d, (int)num(cmd, "seconds", 60));
    else if (testing && strcmp(k, "lockdown_release") == 0) rc = 0;          /* the end of the test was all there was to do */
    else if (strcmp(k, "access") == 0) rc = door_access(v, d);
    else if (strcmp(k, "lock") == 0) rc = door_lock(v, d);
    else if (strcmp(k, "unlock") == 0) rc = door_unlock(v, d);
    else if (strcmp(k, "override_access") == 0) rc = run_override(s, v, d);
    else if (strcmp(k, "lockdown") == 0 || strcmp(k, "lockdown_release") == 0) {
        int down = strcmp(k, "lockdown") == 0;
        forget_override(s, d);
        if (!down) remember(s->locked_down, d, 0);
        save_state(s);
        rc = down ? door_lockdown(v, d) : door_release(v, d);
        if (down && rc == 0) {
            remember(s->locked_down, d, 1);
            save_state(s);
        }
    } else {
        add_result(s, id->valuestring, 0, "unknown command");
        return;
    }
    LOG_INFO("command %s: %s on %s: %s", id->valuestring, k, d, rc == 0 ? "done" : v->fault);
    add_result(s, id->valuestring, rc == 0, rc == 0 ? "" : v->fault);
}

/* Apply s->settings. Called with the lock held. */
static void apply_held(link_state *s, vapix *v) {
    end_test(s, v, "settings");                /* they may change its door; and what takes access away does not wait for a test */
    long version = num(s->settings, "version", 0);
    const cJSON *doc = cJSON_GetObjectItemCaseSensitive(s->settings, "document");
    apply_stats st;
    if (apply_settings(v, doc, &st) == 0) {
        if (version != s->applied_version || st.set || st.removed || st.doors) {
            LOG_INFO("settings version %ld applied: %d set, %d removed, %d doors", version, st.set, st.removed, st.doors);
        }
        s->applied_version = version;
        s->failed_version = 0;
        s->apply_error[0] = '\0';
        s->inventory_at = 0;                /* read the inventory again: a door may have been renamed */
        s->clock_at = 0;                    /* and the clock's settings: the time zone may be new */
    } else {
        LOG_ERR("settings version %ld not applied: %s", version, v->fault);
        s->failed_version = version;
        snprintf(s->apply_error, sizeof s->apply_error, "%s", v->fault);
        s->failed_at = mono_now();
    }
    s->applied_at = mono_now();
    save_state(s);
}

static void handle_reply(link_state *s, vapix *v, const cJSON *reply) {
    queue_ack(&s->queue, num(reply, "ack_seq", 0));
    const cJSON *now = cJSON_GetObjectItemCaseSensitive(reply, "now");
    time_t cloud = cJSON_IsString(now) ? parse_iso_utc(now->valuestring) : -1;
    if (cloud > 0) note_cloud_time(s, cloud);
    const cJSON *settings = cJSON_GetObjectItemCaseSensitive(reply, "settings");
    if (cJSON_IsObject(settings) && num(settings, "version", 0) != s->applied_version) {
        cJSON_Delete(s->settings);
        s->settings = cJSON_Duplicate(settings, 1);
        save_settings(s);
        apply_held(s, v);
    }
    const cJSON *cmd;
    cJSON_ArrayForEach(cmd, cJSON_GetObjectItemCaseSensitive(reply, "commands")) run_command(s, v, cmd);
}

/* -- sync ---------------------------------------------------------------------------------------------------------------------------------- */

static int sync_once(link_state *s, http_client *http, vapix *v, int wait, int with_events) {
    pthread_mutex_lock(&s->mu);
    cJSON *req = cJSON_CreateObject();
    cJSON_AddNumberToObject(req, "applied_version", (double)s->applied_version);
    if (s->failed_version) {
        cJSON_AddNumberToObject(req, "failed_version", (double)s->failed_version);
        cJSON_AddStringToObject(req, "apply_error", s->apply_error);
    }
    char *inventory_text = NULL;
    if (s->inventory) {
        inventory_text = cJSON_PrintUnformatted(s->inventory);
        if (s->inventory_sent && strcmp(inventory_text, s->inventory_sent) == 0) {
            free(inventory_text);
            inventory_text = NULL;
        } else {
            cJSON_AddItemToObject(req, "inventory", cJSON_Duplicate(s->inventory, 1));
        }
    }
    int sent_events = 0;
    if (with_events) {
        cJSON *events = queue_head(&s->queue, EVENTS_PER_SYNC);
        sent_events = cJSON_GetArraySize(events);
        cJSON_AddItemToObject(req, "events", events);
    }
    cJSON *results = s->results;
    s->results = cJSON_CreateArray();
    cJSON_AddItemReferenceToObject(req, "results", results);
    cJSON *health = cJSON_AddObjectToObject(req, "health");
    cJSON_AddNumberToObject(health, "uptime_s", (double)(mono_now() - s->started));
    cJSON_AddNumberToObject(health, "queued_events", queue_size(&s->queue));
    char clock[32];
    now_iso(clock, sizeof clock);
    cJSON_AddStringToObject(health, "clock", clock);
    if (s->clock.timezone[0]) cJSON_AddStringToObject(health, "timezone", s->clock.timezone);
    if (s->clock.servers[0]) cJSON_AddStringToObject(health, "time_servers", s->clock.servers);
    if (s->clock.synced >= 0) cJSON_AddBoolToObject(health, "time_synced", s->clock.synced);
    if (s->local_endpoint[0]) cJSON_AddStringToObject(health, "local_endpoint", s->local_endpoint);
    cJSON_AddBoolToObject(req, "wait", wait && sent_events == 0);
    char *body = cJSON_PrintUnformatted(req);
    cJSON_Delete(req);
    pthread_mutex_unlock(&s->mu);

    http_result r = post(s, http, "/link/v1/sync", body, wait ? 60 : 30);
    free(body);
    int wrong_clock = note_clock(s, &r);
    cJSON *reply = cJSON_Parse(r.body);
    int rc = SYNC_OK;

    pthread_mutex_lock(&s->mu);
    if (r.status == 200 && cJSON_IsObject(reply)) {
        cJSON_Delete(results);
        if (inventory_text) {
            free(s->inventory_sent);
            s->inventory_sent = inventory_text;
            inventory_text = NULL;
        }
        handle_reply(s, v, reply);
    } else {
        /* Not delivered: the results go back in front of anything added meanwhile. */
        cJSON *item;
        while ((item = cJSON_DetachItemFromArray(s->results, 0)) != NULL) cJSON_AddItemToArray(results, item);
        cJSON_Delete(s->results);
        s->results = results;
        const cJSON *st = cJSON_GetObjectItemCaseSensitive(reply, "state");
        if (r.status == 403 && cJSON_IsString(st)) {
            rc = strcmp(st->valuestring, "disabled") == 0 ? SYNC_DISABLED : SYNC_PENDING;
            s->claimed = 0;
        } else if (wrong_clock) {
            rc = SYNC_REFUSED;                  /* the cloud knows us; tried again with the clock's settings checked */
        } else if (r.status == 401) {
            rc = SYNC_PENDING;                  /* the cloud does not know our key (any more): introduce ourselves again */
            s->claimed = 0;
        } else if (r.status) {
            LOG_WARN("sync refused: HTTP %ld", r.status);
            rc = SYNC_REFUSED;
        } else {
            rc = SYNC_NETWORK;
        }
    }
    pthread_mutex_unlock(&s->mu);
    free(inventory_text);
    cJSON_Delete(reply);
    http_result_free(&r);
    return rc;
}

/* -- reading the controller's events -------------------------------------------------------------------------------------------------------- */

static cJSON *convert_event(const cJSON *row, long seq) {
    cJSON *ev = cJSON_CreateObject();
    cJSON_AddNumberToObject(ev, "seq", (double)seq);
    const cJSON *t = cJSON_GetObjectItemCaseSensitive(row, "UtcTime");
    cJSON_AddStringToObject(ev, "occurred_at", cJSON_IsString(t) ? t->valuestring : "1970-01-01T00:00:00Z");
    char topic[200] = "";
    const char *parts[4] = {0};
    cJSON *source = cJSON_CreateObject(), *data = cJSON_CreateObject();
    const cJSON *kv;
    cJSON_ArrayForEach(kv, cJSON_GetObjectItemCaseSensitive(row, "KeyValues")) {
        const cJSON *k = cJSON_GetObjectItemCaseSensitive(kv, "Key"), *val = cJSON_GetObjectItemCaseSensitive(kv, "Value");
        if (!cJSON_IsString(k) || !cJSON_IsString(val)) continue;
        if (strncmp(k->valuestring, "topic", 5) == 0 && k->valuestring[5] >= '0' && k->valuestring[5] <= '3' && !k->valuestring[6]) {
            parts[k->valuestring[5] - '0'] = val->valuestring;
            continue;
        }
        int is_source = 0;
        const cJSON *tag;
        cJSON_ArrayForEach(tag, cJSON_GetObjectItemCaseSensitive(kv, "Tags"))
            if (cJSON_IsString(tag) && strcmp(tag->valuestring, "onvif-source") == 0) is_source = 1;
        cJSON_AddStringToObject(is_source ? source : data, k->valuestring, val->valuestring);
    }
    for (int i = 0; i < 4 && parts[i]; i++) {
        if (i) strncat(topic, "/", sizeof topic - strlen(topic) - 1);
        strncat(topic, parts[i], sizeof topic - strlen(topic) - 1);
    }
    cJSON_AddStringToObject(ev, "topic", topic);
    cJSON_AddItemToObject(ev, "source", source);
    cJSON_AddItemToObject(ev, "data", data);
    const cJSON *tok = cJSON_GetObjectItemCaseSensitive(row, "token");
    cJSON_AddStringToObject(ev, "ref", cJSON_IsString(tok) ? tok->valuestring : "");
    return ev;
}

/* Read new rows from the controller's event log into the queue. Returns the number queued, or -1 if the controller did not answer. */
static int read_events(link_state *s, vapix *v) {
    int queued = 0;
    while (!stopping) {
        pthread_mutex_lock(&s->mu);
        int room = QUEUE_CAP - queue_size(&s->queue);
        long after = s->last_rowid;
        pthread_mutex_unlock(&s->mu);
        if (room <= 0) return queued;              /* the controller's own log holds the rest until there is room */
        cJSON *msg = cJSON_CreateObject();
        cJSON_AddNumberToObject(msg, "RowID", (double)after);
        cJSON_AddNumberToObject(msg, "Limit", room < FETCH_LIMIT ? room : FETCH_LIMIT);
        cJSON *out = vapix_call(v, "eventlogger", "axlog:FetchEvents", msg);
        if (!out) return -1;
        const cJSON *rows = cJSON_GetObjectItemCaseSensitive(out, "Event");
        int n = cJSON_GetArraySize(rows);
        if (n == 0 && after > 0) {
            /* Nothing after our cursor. If the controller's newest row is older than the cursor its log was reset (a factory default): start over. */
            cJSON *m2 = cJSON_CreateObject();
            cJSON_AddBoolToObject(m2, "Descending", 1);
            cJSON_AddNumberToObject(m2, "Limit", 1);
            cJSON *latest = vapix_call(v, "eventlogger", "axlog:FetchEvents", m2);
            long newest = num(cJSON_GetArrayItem(cJSON_GetObjectItemCaseSensitive(latest, "Event"), 0), "rowid", 0);
            cJSON_Delete(latest);
            if (latest && newest < after) {
                LOG_WARN("the controller's event log restarted (newest row %ld, cursor %ld); reading from the start", newest, after);
                pthread_mutex_lock(&s->mu);
                s->last_rowid = 0;
                save_state(s);
                pthread_mutex_unlock(&s->mu);
                cJSON_Delete(out);
                continue;
            }
        }
        if (n == 0) {                              /* nothing new: nothing to write, which happens once a second for years (ENT-14) */
            cJSON_Delete(out);
            return queued;
        }
        pthread_mutex_lock(&s->mu);
        const cJSON *row;
        cJSON_ArrayForEach(row, rows) {
            if (queue_push(&s->queue, convert_event(row, s->next_seq)) != 0) break;
            s->next_seq++;
            s->last_rowid = num(row, "rowid", s->last_rowid);
            queued++;
        }
        save_state(s);
        pthread_mutex_unlock(&s->mu);
        const cJSON *more = cJSON_GetObjectItemCaseSensitive(out, "More");
        int again = cJSON_IsTrue(more);
        cJSON_Delete(out);
        if (!again) return queued;
    }
    return queued;
}

/* -- threads ----------------------------------------------------------------------------------------------------------------------------------- */

static void nap_ms(int ms) {
    struct timespec ts = {ms / 1000, (long)(ms % 1000) * 1000000L};
    while (!stopping && nanosleep(&ts, &ts) != 0 && errno == EINTR) {}
}

static void *events_thread(void *arg) {
    link_state *s = arg;
    http_client *http = http_client_new();
    vapix v = {s->cfg->vapix_base, s->cfg->vapix_user, s->cfg->vapix_pass, http_client_new(), ""};
    int backoff = 0;
    while (!stopping) {
        pthread_mutex_lock(&s->mu);
        int claimed = s->claimed;
        end_overrides(s, &v);
        pthread_mutex_unlock(&s->mu);
        if (claimed) {
            if (read_events(s, &v) < 0) LOG_WARN("cannot read the controller's events: %s", v.fault);
            pthread_mutex_lock(&s->mu);
            int pending = queue_size(&s->queue) > 0 || cJSON_GetArraySize(s->results) > 0;
            pthread_mutex_unlock(&s->mu);
            if (pending && backoff == 0) {
                int rc = sync_once(s, http, &v, 0, 1);
                if (rc == SYNC_NETWORK || rc == SYNC_REFUSED) backoff = 1;
            } else if (backoff) {
                backoff = backoff >= 30 ? 0 : backoff * 2;     /* retry after 1, 2, 4 ... 32 polls */
            }
        }
        nap_ms(s->cfg->event_poll_ms);
    }
    http_client_free(http);
    http_client_free(v.http);
    return NULL;
}

/* The controller needs a time server before anything else works: requests more than five minutes off are refused, the first hello too. */
static void check_clock(link_state *s, vapix *v) {
    pthread_mutex_lock(&s->mu);
    time_t now = mono_now();
    int due = now - s->clock_at >= CLOCK_S, wrong = s->clock_wrong;
    if (due) s->clock_at = now;
    pthread_mutex_unlock(&s->mu);
    if (!due) return;
    clock_ensure_server(v, s->cfg->time_servers, wrong);
    clock_state c;
    clock_read(v, &c);
    pthread_mutex_lock(&s->mu);
    s->clock = c;
    pthread_mutex_unlock(&s->mu);
}

static void refresh_local(link_state *s);

static void *control_thread(void *arg) {
    link_state *s = arg;
    http_client *http = http_client_new();
    vapix v = {s->cfg->vapix_base, s->cfg->vapix_user, s->cfg->vapix_pass, http_client_new(), ""};
    int backoff_s = 1;
    while (!stopping) {
        pthread_mutex_lock(&s->mu);
        int claimed = s->claimed;
        pthread_mutex_unlock(&s->mu);
        check_clock(s, &v);
        if (s->cfg->local_port > 0) refresh_local(s);           /* also with the cloud away: opening from a call does not need it */
        if (!claimed) {
            int rc = hello(s, http);
            if (rc == SYNC_OK) {
                LOG_INFO("claimed; linking");
                pthread_mutex_lock(&s->mu);
                s->claimed = 1;
                pthread_mutex_unlock(&s->mu);
                continue;
            }
            if (rc == SYNC_PENDING) LOG_INFO("waiting to be claimed: claim code %s", s->claim);
            if (rc == SYNC_DISABLED) LOG_WARN("this controller is disabled in PhotonEntry");
            for (int i = 0; i < (rc == SYNC_DISABLED ? 60 : 5) && !stopping; i++) nap_ms(1000);
            continue;
        }
        time_t now = mono_now();
        pthread_mutex_lock(&s->mu);
        int need_inventory = now - s->inventory_at >= INVENTORY_S;
        /* A cloud from before `pin_digits` knows no such field, and would refuse the whole sync. */
        int with_pins = cJSON_IsObject(cJSON_GetObjectItemCaseSensitive(cJSON_GetObjectItemCaseSensitive(s->settings, "document"), "pin_digits"));
        pthread_mutex_unlock(&s->mu);
        if (need_inventory) {
            cJSON *inv = read_inventory(&v);
            if (inv && with_pins) readers_report(&v, inv);
            if (inv && s->tls_wanted && s->certificate[0]) cJSON_AddStringToObject(inv, "certificate", s->certificate);      /* written by this thread only */
            pthread_mutex_lock(&s->mu);
            if (inv) {
                cJSON_Delete(s->inventory);
                s->inventory = inv;
                s->inventory_at = now;
            }
            pthread_mutex_unlock(&s->mu);
            if (!inv) LOG_WARN("cannot read the controller's doors: %s", v.fault);
        }
        pthread_mutex_lock(&s->mu);
        if (s->settings && !s->test.door[0] && ((s->failed_version && now - s->failed_at >= RETRY_FAILED_S) || now - s->applied_at >= REAPPLY_S)) {
            apply_held(s, &v);                     /* a retry, or the hourly drift check (apply is a difference: usually nothing to do) */
        }
        pthread_mutex_unlock(&s->mu);
        int rc = sync_once(s, http, &v, 1, 0);
        if (rc == SYNC_NETWORK || rc == SYNC_REFUSED) {
            LOG_WARN("cloud unreachable; retrying in %d s", backoff_s);
            for (int i = 0; i < backoff_s && !stopping; i++) nap_ms(1000);
            backoff_s = backoff_s >= 30 ? 30 : backoff_s * 2;
        } else {
            backoff_s = 1;
        }
    }
    http_client_free(http);
    http_client_free(v.http);
    return NULL;
}

/* -- the intercoms' endpoint (local.h) ------------------------------------------------------------------------------------------------------ */

#define LOCAL_PEERS 32                  /* addresses whose refusals are counted (the oldest is reused) */
#define LOCAL_CALLS 32                  /* intercoms whose last call is remembered */

typedef struct {
    char peer[64];
    int fails;                  /* refused requests from this address in the current minute */
    time_t window;
} peer_fails;

typedef struct {
    char id[64], peer[64];      /* the intercom, and the address its call report came from */
    time_t at;                  /* when it reported a call it placed (0: none, or the call ended) */
} intercom_call;

typedef struct {
    link_state *s;
    vapix v;
    peer_fails peers[LOCAL_PEERS];  /* refusals are counted per address: one noisy device cannot lock the real intercoms out (ENT-B-6) */
    intercom_call calls[LOCAL_CALLS];
    time_t refused_noted;
} local_ctx;

/* This address's refusal counter for the current minute. */
static peer_fails *peer_slot(local_ctx *c, const char *peer, time_t now) {
    peer_fails *oldest = &c->peers[0];
    for (int i = 0; i < LOCAL_PEERS; i++) {
        peer_fails *p = &c->peers[i];
        if (strcmp(p->peer, peer) == 0) {
            if (now - p->window >= 60) { p->window = now; p->fails = 0; }
            return p;
        }
        if (p->window < oldest->window) oldest = p;
    }
    snprintf(oldest->peer, sizeof oldest->peer, "%s", peer);
    oldest->window = now;
    oldest->fails = 0;
    return oldest;
}

/* The intercom's call record (a free or the oldest slot when `make`), or NULL. */
static intercom_call *call_slot(local_ctx *c, const char *id, int make) {
    intercom_call *oldest = &c->calls[0];
    for (int i = 0; i < LOCAL_CALLS; i++) {
        if (strcmp(c->calls[i].id, id) == 0) return &c->calls[i];
        if (c->calls[i].at < oldest->at) oldest = &c->calls[i];
    }
    if (!make) return NULL;
    snprintf(oldest->id, sizeof oldest->id, "%s", id);
    oldest->at = 0;
    return oldest;
}

/* The intercom `id` proves itself with `key` (its relay password; the settings carry only its SHA-256). Copies its door's token into `door`; `https`:
 * whether it is to use HTTPS. 1 if it is ours and the key matches. Called with the lock held. */
static int intercom_ok(link_state *s, const char *id, const char *key, char *door, size_t size, int *https) {
    if (!id || !key || !id[0] || !key[0]) return 0;
    char hash[65];
    sha256_hex((const unsigned char *)key, strlen(key), hash);
    const cJSON *doc = cJSON_GetObjectItemCaseSensitive(s->settings, "document");
    const cJSON *ic;
    cJSON_ArrayForEach(ic, cJSON_GetObjectItemCaseSensitive(doc, "intercoms")) {
        const cJSON *i = cJSON_GetObjectItemCaseSensitive(ic, "id"), *h = cJSON_GetObjectItemCaseSensitive(ic, "secret_sha256");
        const cJSON *d = cJSON_GetObjectItemCaseSensitive(ic, "door");
        if (!cJSON_IsString(i) || !cJSON_IsString(h) || !cJSON_IsString(d) || strcmp(i->valuestring, id) != 0) continue;
        if (strlen(h->valuestring) != 64 || CRYPTO_memcmp(h->valuestring, hash, 64) != 0) return 0;
        snprintf(door, size, "%s", d->valuestring);
        *https = cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(ic, "tls"));
        return 1;
    }
    return 0;
}

static void reply(local_response *res, int status, const char *body) {
    res->status = status;
    snprintf(res->body, sizeof res->body, "%s", body);
}

static void local_handle(void *arg, const local_request *req, local_response *res) {
    local_ctx *c = arg;
    link_state *s = c->s;
    if (strcmp(req->path, "/health") == 0) {
        reply(res, 200, "entry-link " APP_VERSION);
        return;
    }
    int relay = strcmp(req->path, "/v1/relay") == 0, event = strcmp(req->path, "/v1/event") == 0;
    if (!relay && !event) {
        reply(res, 404, "not found");
        return;
    }
    time_t now = mono_now();                    /* a clock that is put right must not make a call last for hours */
    /* Akuvox's web relay sends the intercom's id and key as the request's login; action URLs carry them as parameters. */
    const char *id = req->user[0] ? req->user : local_param(req, "intercom");
    const char *key = req->user[0] ? req->pass : local_param(req, "key");
    char door[80] = "";
    pthread_mutex_lock(&s->mu);
    int https = 0, ok = intercom_ok(s, id, key, door, sizeof door, &https), known = ok && remembered(s->encrypted, id);
    pthread_mutex_unlock(&s->mu);
    if (!ok) {
        peer_fails *p = peer_slot(c, req->peer, now);
        if (p->fails >= LOCAL_MAX_FAILS) {
            reply(res, 429, "too many refused requests; try again in a minute");
            return;
        }
        p->fails++;
        LOG_WARN("intercom request from %s refused (%s)", req->peer, id && id[0] ? "wrong key or unknown intercom" : "no login");
        if (now - c->refused_noted >= 60) {     /* one event a minute at most: a misconfigured intercom must not flood the queue */
            c->refused_noted = now;
            cJSON *src = cJSON_CreateObject(), *data = cJSON_CreateObject();
            cJSON_AddStringToObject(src, "IntercomId", id ? id : "");
            cJSON_AddStringToObject(data, "Peer", req->peer);
            record_local(s, "PhotonEntry/Intercom/Refused", src, data);
        }
        reply(res, 401, "unknown intercom or wrong key");
        return;
    }
    const char *remote = local_param(req, "remote");
    cJSON *src = cJSON_CreateObject(), *data = cJSON_CreateObject();
    cJSON_AddStringToObject(src, "DoorToken", door);
    cJSON_AddStringToObject(src, "IntercomId", id);
    if (remote && remote[0]) cJSON_AddStringToObject(data, "Caller", remote);
    if (https && req->secure && !known) {        /* it has its new settings: whoever read its key before cannot use it over plain HTTP any more */
        cJSON *who = cJSON_CreateObject();
        cJSON_AddStringToObject(who, "DoorToken", door);
        cJSON_AddStringToObject(who, "IntercomId", id);
        pthread_mutex_lock(&s->mu);
        remember(s->encrypted, id, 1);
        record_held(s, "PhotonEntry/Intercom/Encrypted", who, cJSON_CreateObject());
        pthread_mutex_unlock(&s->mu);
        LOG_INFO("intercom %s uses HTTPS from now on", id);
    }
    if (https && known && !req->secure) {
        LOG_WARN("intercom %s: a request from %s without HTTPS refused", id, req->peer);
        if (now - c->refused_noted >= 60) {
            c->refused_noted = now;
            cJSON_AddStringToObject(data, "Reason", "not_encrypted");
            cJSON_AddStringToObject(data, "Peer", req->peer);
            record_local(s, "PhotonEntry/Intercom/Refused", src, data);
        } else {
            cJSON_Delete(src);
            cJSON_Delete(data);
        }
        reply(res, 403, "this intercom uses HTTPS");
        return;
    }
    if (relay && s->cfg->call_window_s > 0) {
        /* Only during a call the intercom placed, and from the address that reported it (ENT-B-3): a call made *to* the intercom does not
         * let the caller open it. No protection against somebody who read the key off the wire (ENT-B-2): they can report a call with it too.
         * That needs HTTPS (tls.h; switched on per intercom, bench test H8), or a network that only the intercoms are on. */
        intercom_call *call = call_slot(c, id, 0);
        if (!call || !call->at || now - call->at > s->cfg->call_window_s || strcmp(call->peer, req->peer) != 0) {
            LOG_WARN("intercom %s: unlock from %s refused: no call it placed from there in the last %d s", id, req->peer, s->cfg->call_window_s);
            cJSON_AddStringToObject(data, "Reason", "no_call");
            cJSON_AddStringToObject(data, "Peer", req->peer);
            record_local(s, "PhotonEntry/Intercom/Refused", src, data);
            reply(res, 403, "no call from this intercom");
            return;
        }
    }
    if (relay) {
        cJSON *msg = cJSON_CreateObject();
        cJSON_AddStringToObject(msg, "Token", door);
        cJSON *out = vapix_call(&c->v, "doorcontrol", "tdc:AccessDoor", msg);
        cJSON_AddStringToObject(data, "Result", out ? "ok" : "failed");
        if (!out) cJSON_AddStringToObject(data, "Fault", c->v.fault);
        LOG_INFO("intercom %s: unlock %s: %s", id, door, out ? "done" : c->v.fault);
        cJSON_Delete(out);
        record_local(s, "PhotonEntry/Intercom/Unlock", src, data);
        if (out) reply(res, 200, "opened");
        else reply(res, 503, "the controller did not open the door");
        return;
    }
    static const struct { const char *kind, *topic; } KINDS[] = {
        {"tamper", "PhotonEntry/Intercom/Tamper"}, {"call_start", "PhotonEntry/Intercom/CallStarted"},
        {"call_end", "PhotonEntry/Intercom/CallEnded"},
    };
    const char *kind = local_param(req, "kind");
    for (size_t i = 0; kind && i < sizeof KINDS / sizeof KINDS[0]; i++) {
        if (strcmp(kind, KINDS[i].kind) == 0) {
            if (i == 1 || i == 2) {                  /* a call placed, or ended: what the unlock from a call is checked against */
                intercom_call *call = call_slot(c, id, 1);
                snprintf(call->peer, sizeof call->peer, "%s", req->peer);
                call->at = i == 1 ? now : 0;
            }
            record_local(s, KINDS[i].topic, src, data);
            reply(res, 200, "recorded");
            return;
        }
    }
    cJSON_Delete(src);
    cJSON_Delete(data);
    reply(res, 400, "kind is one of tamper, call_start, call_end");
}

/* The first IPv4 address that is not loopback: where the intercoms reach us (reported in health so the cloud can provision them). */
static void lan_address(char *out, size_t size) {
    struct ifaddrs *list, *i;
    out[0] = '\0';
    if (getifaddrs(&list) != 0) return;
    for (i = list; i; i = i->ifa_next) {
        if (!i->ifa_addr || i->ifa_addr->sa_family != AF_INET) continue;
        struct in_addr a = ((struct sockaddr_in *)i->ifa_addr)->sin_addr;
        if ((ntohl(a.s_addr) >> 24) == 127) continue;
        inet_ntop(AF_INET, &a, out, (socklen_t)size);
        break;
    }
    freeifaddrs(list);
}

/* The context for one more connection, or NULL (local.h). */
static SSL_CTX *local_https(void *arg) {
    link_state *s = ((local_ctx *)arg)->s;
    pthread_mutex_lock(&s->mu);
    SSL_CTX *t = s->tls;
    if (t) SSL_CTX_up_ref(t);
    pthread_mutex_unlock(&s->mu);
    return t;
}

/* Keep what the cloud and the intercoms are told about the endpoint true: its address, and its certificate as soon as an intercom is to use HTTPS. */
static void refresh_local(link_state *s) {
    char ip[64] = "";
    if (strcmp(s->cfg->local_bind, "0.0.0.0") != 0) snprintf(ip, sizeof ip, "%s", s->cfg->local_bind);
    else lan_address(ip, sizeof ip);
    pthread_mutex_lock(&s->mu);
    if (s->local_endpoint[0] && ip[0]) snprintf(s->local_endpoint, sizeof s->local_endpoint, "%s:%d", ip, s->cfg->local_port);
    const cJSON *ic, *id, *ics = cJSON_GetObjectItemCaseSensitive(cJSON_GetObjectItemCaseSensitive(s->settings, "document"), "intercoms");
    int wanted = 0, before = cJSON_GetArraySize(s->encrypted);
    cJSON_ArrayForEach(ic, ics) {
        int https = cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(ic, "tls"));
        wanted |= https;
        id = cJSON_GetObjectItemCaseSensitive(ic, "id");
        if (!https && cJSON_IsString(id)) remember(s->encrypted, id->valuestring, 0);        /* switched off: plain HTTP counts again */
    }
    if (cJSON_GetArraySize(s->encrypted) != before) save_state(s);
    if (wanted != s->tls_wanted) s->inventory_at = 0;
    s->tls_wanted = wanted;                                         /* no more: HTTPS stays open for an intercom that has not heard of it yet */
    int make = wanted && ip[0] && strcmp(ip, s->tls_ip) != 0;
    pthread_mutex_unlock(&s->mu);
    if (!make) return;
    char pem[TLS_CERT_MAX] = "";
    SSL_CTX *t = tls_server(s->cfg->state_dir, ip, pem);             /* a new key takes seconds on the controller: without the lock */
    if (!t) return;
    pthread_mutex_lock(&s->mu);
    SSL_CTX_free(s->tls);
    s->tls = t;
    snprintf(s->tls_ip, sizeof s->tls_ip, "%s", ip);
    snprintf(s->certificate, sizeof s->certificate, "%s", pem);
    s->inventory_at = 0;                                            /* tell the cloud, which tells the intercoms */
    pthread_mutex_unlock(&s->mu);
}

static void *local_thread(void *arg) {
    link_state *s = arg;
    local_ctx c = {.s = s, .v = {s->cfg->vapix_base, s->cfg->vapix_user, s->cfg->vapix_pass, http_client_new(), ""}};
    while (!stopping) {
        char ip[INET_ADDRSTRLEN];
        lan_address(ip, sizeof ip);
        pthread_mutex_lock(&s->mu);
        if (strcmp(s->cfg->local_bind, "0.0.0.0") != 0) snprintf(ip, sizeof ip, "%s", s->cfg->local_bind);
        if (ip[0]) snprintf(s->local_endpoint, sizeof s->local_endpoint, "%s:%d", ip, s->cfg->local_port);
        pthread_mutex_unlock(&s->mu);
        if (local_serve(s->cfg->local_bind, s->cfg->local_port, local_handle, local_https, &c, &stopping) == 0) break;
        pthread_mutex_lock(&s->mu);
        s->local_endpoint[0] = '\0';
        pthread_mutex_unlock(&s->mu);
        for (int i = 0; i < 30 && !stopping; i++) nap_ms(1000);      /* the port is taken: try again */
    }
    http_client_free(c.v.http);
    return NULL;
}

int link_run(const link_config *cfg) {
    link_state *s = calloc(1, sizeof *s);
    s->cfg = cfg;
    pthread_mutex_init(&s->mu, NULL);
    mkdir(cfg->state_dir, 0700);
    /* A door that a test locked down before we were cut short is released first, before anything that can keep us from starting. */
    vapix v = {cfg->vapix_base, cfg->vapix_user, cfg->vapix_pass, http_client_new(), ""};
    int left = doortest_recover(&s->test, cfg->state_dir);
    doortest was = s->test;
    int ended = left ? doortest_end(&s->test, cfg->state_dir, &v, 0) : -1, over = ended >= 0;
    if (left && !over) LOG_ERR("the lockdown test at %s is not over yet: %s", was.door, v.fault);
    s->key = key_load_or_create(cfg->state_dir);
    if (!s->key || key_public(s->key, s->pub, s->kid) != 0) {
        LOG_ERR("no identity key; stopping");
        return 1;
    }
    if (queue_open(&s->queue, cfg->state_dir) != 0) return 1;
    if (load_state(s) != 0) {
        LOG_ERR("no random bytes for a claim code; stopping");
        return 1;
    }
    save_state(s);
    s->results = cJSON_CreateArray();
    s->started = mono_now();
    s->applied_at = ended > 0 ? 0 : s->started;    /* the settings on disk were applied before the restart; drift is checked hourly */
    LOG_INFO("entry-link %s, key %s, claim code %s, %d events queued, settings version %ld", APP_VERSION, s->kid, s->claim,
             queue_size(&s->queue), s->applied_version);

    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    if (over) {
        LOG_INFO("the lockdown test at %s is over: restart", was.door);
        note_test(s, &was, "PhotonEntry/LockdownTest/Ended", "restart");
        left = 0;
    }
    pthread_t a, b, c;
    pthread_create(&a, NULL, control_thread, s);
    pthread_create(&b, NULL, events_thread, s);
    if (cfg->local_port > 0) pthread_create(&c, NULL, local_thread, s);
    int waited = 0;
    while (!stopping) {                            /* this thread waits for nobody: not for the cloud, and not for an intercom */
        pthread_mutex_lock(&s->mu);
        const char *why = left ? "restart" : s->ending[0] ? s->ending : doortest_watch(&s->test, &v);
        if (why && end_test(s, &v, why) == 0) left = 0;
        int busy = s->test.door[0] != 0, again = left || s->ending[0];
        pthread_mutex_unlock(&s->mu);
        nap_ms(again ? 1000 : busy ? 300 : 200);
    }
    while (pthread_mutex_trylock(&s->mu) != 0 && waited++ < 30) usleep(100000);
    if (waited <= 30) end_test(s, &v, "app_stopped");       /* else the helper does it, and the next start */
    /* Everything that matters is on disk already; a held long-poll is simply abandoned. */
    LOG_INFO("stopping");
    return 0;
}
