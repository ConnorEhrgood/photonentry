#include "clock.h"

#include <stdio.h>
#include <string.h>

#include "util.h"

static const char *text_of(const cJSON *o, const char *key) {
    const cJSON *s = cJSON_GetObjectItemCaseSensitive(o, key);
    return cJSON_IsString(s) ? s->valuestring : "";
}

static void read_zone(vapix *v, char *zone, size_t size) {
    cJSON *data = vapix_cgi(v, "time.cgi", "getDateTimeInfo", NULL);
    copy_text(zone, size, text_of(data, "timeZone"));
    cJSON_Delete(data);
}

/* The time client's settings and state, or NULL. The caller deletes it. */
static cJSON *read_client(vapix *v) {
    cJSON *data = vapix_cgi(v, "ntp.cgi", "getNTPInfo", NULL);
    cJSON *client = cJSON_DetachItemFromObjectCaseSensitive(data, "client");
    cJSON_Delete(data);
    return client;
}

/* The servers the client uses: the ones set by hand, or the network's (DHCP). */
static const cJSON *in_use(const cJSON *client) {
    return cJSON_GetObjectItemCaseSensitive(client, strcmp(text_of(client, "serversSource"), "static") == 0 ? "staticServers" : "advertisedServers");
}

void clock_read(vapix *v, clock_state *c) {
    memset(c, 0, sizeof *c);
    c->synced = -1;
    read_zone(v, c->timezone, sizeof c->timezone);
    cJSON *client = read_client(v);
    const cJSON *synced = cJSON_GetObjectItemCaseSensitive(client, "synced"), *s;
    if (cJSON_IsBool(synced)) c->synced = cJSON_IsTrue(synced);
    cJSON_ArrayForEach(s, in_use(client)) {
        size_t used = strlen(c->servers);
        if (cJSON_IsString(s)) snprintf(c->servers + used, sizeof c->servers - used, "%s%s", used ? " " : "", s->valuestring);
    }
    cJSON_Delete(client);
}

int clock_set_zone(vapix *v, const char *wanted) {
    char now[64];
    read_zone(v, now, sizeof now);
    if (strcmp(now, wanted) == 0) return 0;
    cJSON *params = cJSON_CreateObject();
    cJSON_AddStringToObject(params, "timeZone", wanted);
    cJSON *done = vapix_cgi(v, "time.cgi", "setTimeZone", params);
    if (!done) return -1;
    cJSON_Delete(done);
    char after[64];
    read_zone(v, after, sizeof after);                  /* what counts is what the controller says now */
    if (strcmp(after, wanted) == 0) {
        LOG_INFO("the controller's time zone is now %s (it was %s)", wanted, now[0] ? now : "not known");
        return 0;
    }
    snprintf(v->fault, sizeof v->fault, "the controller's time zone is %s, not the site's (%s)", after[0] ? after : "not known", wanted);
    return -1;
}

int clock_ensure_server(vapix *v, const char *servers, int wrong) {
    cJSON *client = read_client(v);
    if (!client) return 0;
    int on = cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(client, "enabled"));
    int synced = cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(client, "synced"));
    int has_server = cJSON_GetArraySize(in_use(client)) > 0;
    cJSON_Delete(client);
    if (on && has_server && (synced || !wrong)) return 0;
    cJSON *params = cJSON_CreateObject();
    cJSON_AddBoolToObject(params, "enabled", 1);
    cJSON_AddBoolToObject(params, "NTSEnabled", 0);
    cJSON_AddStringToObject(params, "serversSource", "static");
    cJSON *list = cJSON_AddArrayToObject(params, "staticServers");
    for (const char *p = servers; *p && cJSON_GetArraySize(list) < 4;) {
        size_t n = strcspn(p, ",");
        char name[128];
        snprintf(name, sizeof name, "%.*s", (int)n, p);
        if (name[0]) cJSON_AddItemToArray(list, cJSON_CreateString(name));
        p += n + (p[n] == ',');
    }
    cJSON *done = vapix_cgi(v, "ntp.cgi", "setNTPClientConfiguration", params);
    if (!done) {
        LOG_WARN("cannot set the controller's time servers: %s", v->fault);
        return 0;
    }
    cJSON_Delete(done);
    LOG_INFO("the controller's time servers are now %s", servers);
    return 1;
}
