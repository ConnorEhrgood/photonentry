/* Only objects whose token starts with "pe-" belong to PhotonEntry (api/app/compiler/axis.py): they are created, replaced and removed here.
 * Everything else on the controller (Axis's defaults, the doors, access points and readers set up at commissioning) is left alone, except the
 * listed fields of the doors the settings name, the PIN length of their readers, and the unlock schedule we gave a door the settings no longer name.
 *
 * Order matters. What takes access away goes first, before anything that can be refused: a person who lost access must not keep it, and a door
 * must not stand open, because of something else in the settings (audit ENT-3). Credentials that are gone are removed; the others lose what the
 * settings take from them (turned off, a group less, a shorter time); doors that lose their unlock schedule are locked. Then, because the
 * controller checks references when an object is stored: schedules, access profiles, users, credentials and door schedules are set; then doors;
 * then the other stale objects are removed in the reverse order (door schedules after the doors stopped pointing at them, schedules last).
 *
 * Schedules are in the controller's local time, so its time zone is set to the site's before any schedule goes out (audit ENT-2). While that
 * fails, only the first part happens: a door must not unlock at the wrong hours.
 *
 * A step the controller refuses does not stop the ones after it; every refusal is reported, and the whole is tried again later. Only a
 * controller that does not answer at all ends the run. */
#include "apply.h"

#include <stdio.h>
#include <string.h>

#include "clock.h"
#include "door.h"
#include "reader.h"
#include "util.h"

#define BATCH 100

typedef struct {
    const char *key;         /* in the settings document */
    const char *endpoint;
    const char *kind;        /* Axis object name: Get<kind>List, Set<kind>, Remove<kind> */
    const char *prefix;
} managed;

static const managed KINDS[] = {
    {"schedules", "schedule", "Schedule", "axsch"},
    {"access_profiles", "pacs", "AccessProfile", "pacsaxis"},
    {"users", "pacs", "User", "axudb"},
    {"credentials", "pacs", "Credential", "pacsaxis"},
    {"door_schedules", "doorcontrol", "DoorScheduleConfiguration", "axtdc"},
};
#define NKINDS (sizeof KINDS / sizeof KINDS[0])
#define SCHEDULES 0              /* in KINDS */
#define CREDENTIALS 3

/* What the controller refused so far, for apply_error. */
typedef struct {
    char text[sizeof ((vapix *)0)->fault];
    int count;
} refusals;

/* Note the refusal in `v->fault`. Returns -1 when there is no point in going on: the controller did not answer. */
static int refused(refusals *r, const vapix *v) {
    size_t used = strlen(r->text);
    r->count++;
    if (used + 3 < sizeof r->text && !strstr(r->text, v->fault)) {
        if (used) { memcpy(r->text + used, "; ", 3); used += 2; }
        copy_text(r->text + used, sizeof r->text - used, v->fault);
    }
    return v->answered ? 0 : -1;
}

static int ours(const cJSON *obj) {
    const cJSON *t = cJSON_GetObjectItemCaseSensitive(obj, "token");
    return cJSON_IsString(t) && strncmp(t->valuestring, "pe-", 3) == 0;
}

static const char *token_of(const cJSON *obj) {
    const cJSON *t = cJSON_GetObjectItemCaseSensitive(obj, "token");
    return cJSON_IsString(t) ? t->valuestring : "";
}

static const cJSON *find(const cJSON *arr, const char *token) {
    const cJSON *it;
    cJSON_ArrayForEach(it, arr) if (strcmp(token_of(it), token) == 0) return it;
    return NULL;
}

/* Every field of `want` equals the same field of `have` (the controller may add fields of its own). */
static int same(const cJSON *want, const cJSON *have) {
    if (!have) return 0;
    const cJSON *f;
    cJSON_ArrayForEach(f, want) {
        const cJSON *h = cJSON_GetObjectItemCaseSensitive(have, f->string);
        if (!h) {
            /* An empty value the controller leaves out is the same as one it never had. */
            if ((cJSON_IsString(f) && f->valuestring[0] == '\0') || (cJSON_IsArray(f) && cJSON_GetArraySize(f) == 0) || cJSON_IsNull(f)) continue;
            return 0;
        }
        if (!cJSON_Compare(f, h, 1)) return 0;
    }
    return 1;
}

static cJSON *list_all(vapix *v, const managed *k) {
    char method[96], key[64];
    snprintf(method, sizeof method, "%s:Get%sList", k->prefix, k->kind);
    snprintf(key, sizeof key, "%s", k->kind);
    return vapix_list(v, k->endpoint, method, key);
}

/* <prefix>:<verb><kind> with `items` under `key`. When the controller refuses several at once (one bad item refuses the whole call), each goes
 * alone, so the good ones still take effect. Takes ownership of `items`. Returns -1 when the controller does not answer. */
static int send_items(vapix *v, const managed *k, const char *verb, const char *key, cJSON *items, refusals *r) {
    char method[96];
    snprintf(method, sizeof method, "%s:%s%s", k->prefix, verb, k->kind);
    cJSON *msg = cJSON_CreateObject();
    cJSON_AddItemToObject(msg, key, cJSON_Duplicate(items, 1));
    cJSON *out = vapix_call(v, k->endpoint, method, msg);
    int rc = 0;
    if (!out && (cJSON_GetArraySize(items) == 1 || !v->answered)) {
        rc = refused(r, v);
    } else if (!out) {
        cJSON *one;
        while (rc == 0 && (one = cJSON_DetachItemFromArray(items, 0)) != NULL) {
            cJSON *alone = cJSON_CreateArray();
            cJSON_AddItemToArray(alone, one);
            rc = send_items(v, k, verb, key, alone, r);
        }
    }
    cJSON_Delete(out);
    cJSON_Delete(items);
    return rc;
}

static int set_changed(vapix *v, const managed *k, const cJSON *desired, const cJSON *current, apply_stats *st, refusals *r) {
    cJSON *batch = cJSON_CreateArray();
    int n = 0;
    const cJSON *want;
    cJSON_ArrayForEach(want, desired) {
        if (same(want, find(current, token_of(want)))) continue;
        cJSON_AddItemToArray(batch, cJSON_Duplicate(want, 1));
        st->set++;
        if (++n == BATCH) {
            if (send_items(v, k, "Set", k->kind, batch, r) != 0) return -1;
            batch = cJSON_CreateArray();
            n = 0;
        }
    }
    if (n == 0) { cJSON_Delete(batch); return 0; }
    return send_items(v, k, "Set", k->kind, batch, r);
}

static int remove_stale(vapix *v, const managed *k, const cJSON *desired, const cJSON *current, apply_stats *st, refusals *r) {
    cJSON *batch = cJSON_CreateArray();
    int n = 0;
    const cJSON *have;
    cJSON_ArrayForEach(have, current) {
        if (!ours(have) || find(desired, token_of(have))) continue;
        cJSON_AddItemToArray(batch, cJSON_CreateString(token_of(have)));
        st->removed++;
        if (++n == BATCH) {
            if (send_items(v, k, "Remove", "Token", batch, r) != 0) return -1;
            batch = cJSON_CreateArray();
            n = 0;
        }
    }
    if (n == 0) { cJSON_Delete(batch); return 0; }
    return send_items(v, k, "Remove", "Token", batch, r);
}

static cJSON *get_one(vapix *v, const char *method, const char *key, const char *token) {
    cJSON *msg = cJSON_CreateObject();
    cJSON *tokens = cJSON_AddArrayToObject(msg, "Token");
    cJSON_AddItemToArray(tokens, cJSON_CreateString(token));
    cJSON *out = vapix_call(v, "doorcontrol", method, msg);
    if (!out) return NULL;
    cJSON *items = cJSON_GetObjectItemCaseSensitive(out, key);
    cJSON *first = cJSON_IsArray(items) && cJSON_GetArraySize(items) > 0 ? cJSON_DetachItemFromArray(items, 0) : NULL;
    cJSON_Delete(out);
    if (!first) snprintf(v->fault, sizeof v->fault, "%s: the controller has no door %s", method, token);
    return first;
}

static int put_one(vapix *v, const char *method, const char *key, cJSON *obj) {
    cJSON *msg = cJSON_CreateObject();
    cJSON *arr = cJSON_AddArrayToObject(msg, key);
    cJSON_AddItemToArray(arr, obj);
    cJSON *out = vapix_call(v, "doorcontrol", method, msg);
    if (!out) return -1;
    cJSON_Delete(out);
    return 0;
}

/* Point the door at another door schedule ("": none). Takes ownership of `cfg`. Axis door schedules have no exit action, so a door that is
 * unlocked by the one it loses would stay unlocked for good: it is locked, both before (if this is interrupted, the link is still there and the
 * next run does it again) and after (the schedule might act in between). A door that is locked down stays so: door_release locks it later. */
static int link_schedule(vapix *v, const char *token, cJSON *cfg, const char *wanted) {
    if (!wanted[0] && door_lock(v, token) != 0) { cJSON_Delete(cfg); return -1; }
    cJSON_DeleteItemFromObjectCaseSensitive(cfg, "DoorScheduleConfiguration");
    cJSON_AddStringToObject(cfg, "DoorScheduleConfiguration", wanted);
    if (put_one(v, "axtdc:SetDoorConfiguration", "DoorConfiguration", cfg) != 0) return -1;
    return wanted[0] ? 0 : door_lock(v, token);
}

static const char *schedule_of(const cJSON *cfg) {
    const cJSON *h = cJSON_GetObjectItemCaseSensitive(cfg, "DoorScheduleConfiguration");
    return cJSON_IsString(h) ? h->valuestring : "";
}

static int apply_door(vapix *v, const cJSON *want, apply_stats *st) {
    static const char *FIELDS[] = {"Name", "AccessTime", "OpenTooLongTime", "PreAlarmTime"};
    const char *token = token_of(want);
    cJSON *door = get_one(v, "axtdc:GetDoor", "Door", token);
    if (!door) return -1;
    int changed = 0;
    for (size_t i = 0; i < sizeof FIELDS / sizeof FIELDS[0]; i++) {
        const cJSON *w = cJSON_GetObjectItemCaseSensitive(want, FIELDS[i]);
        const cJSON *h = cJSON_GetObjectItemCaseSensitive(door, FIELDS[i]);
        if (w && !(h && cJSON_Compare(w, h, 1))) {
            cJSON_DeleteItemFromObjectCaseSensitive(door, FIELDS[i]);
            cJSON_AddItemToObject(door, FIELDS[i], cJSON_Duplicate(w, 1));
            changed = 1;
        }
    }
    if (changed) {
        if (put_one(v, "axtdc:SetDoor", "Door", door) != 0) return -1;   /* takes ownership */
    } else {
        cJSON_Delete(door);
    }
    cJSON *cfg = get_one(v, "axtdc:GetDoorConfiguration", "DoorConfiguration", token);
    if (!cfg) return -1;
    const char *wanted = schedule_of(want), *has = schedule_of(cfg);
    /* Only a link PhotonEntry made, or no link, is replaced: a door schedule someone set up by hand is reported, not overwritten. */
    if (strcmp(wanted, has) != 0 && (has[0] == '\0' || strncmp(has, "pe-", 3) == 0)) {
        if (link_schedule(v, token, cfg, wanted) != 0) return -1;
        changed = 1;
    } else {
        if (strcmp(wanted, has) != 0) LOG_WARN("door %s has a door schedule PhotonEntry did not make (%s); left alone", token, has);
        cJSON_Delete(cfg);
    }
    st->doors += changed;
    return 0;
}

/* A door that the settings no longer name, or name without an unlock schedule, loses the one we gave it, and is locked. */
static int lock_doors(vapix *v, const cJSON *doors, apply_stats *st, refusals *r) {
    cJSON *all = vapix_list(v, "doorcontrol", "axtdc:GetDoorConfigurationList", "DoorConfiguration");
    if (!all) return refused(r, v);
    int rc = 0;
    cJSON *cfg;
    while (rc == 0 && (cfg = cJSON_DetachItemFromArray(all, 0)) != NULL) {
        char token[80];
        snprintf(token, sizeof token, "%s", token_of(cfg));
        const cJSON *want = find(doors, token);
        if (strncmp(schedule_of(cfg), "pe-", 3) != 0 || (want && schedule_of(want)[0])) {
            cJSON_Delete(cfg);
        } else if (link_schedule(v, token, cfg, "") != 0) {
            rc = refused(r, v);
        } else {
            st->doors++;
        }
    }
    cJSON_Delete(all);
    return rc;
}

static const char *text_of(const cJSON *obj, const char *key) {
    const cJSON *t = cJSON_GetObjectItemCaseSensitive(obj, key);
    return cJSON_IsString(t) ? t->valuestring : "";
}

static int has_profile(const cJSON *credential, const char *profile) {
    const cJSON *p;
    cJSON_ArrayForEach(p, cJSON_GetObjectItemCaseSensitive(credential, "CredentialAccessProfile"))
        if (strcmp(text_of(p, "AccessProfile"), profile) == 0) return 1;
    return 0;
}

static void put(cJSON *obj, const char *key, cJSON *value) {
    cJSON_DeleteItemFromObjectCaseSensitive(obj, key);          /* the controller may have left an empty one out */
    cJSON_AddItemToObject(obj, key, value);
}

/* `have` (a card or PIN on the controller) with only what `want` takes away: turned off, access profiles it no longer has, a later start or an
 * earlier end (our times have one format, so text order is time order). */
static cJSON *narrowed(const cJSON *have, const cJSON *want) {
    cJSON *c = cJSON_Duplicate(have, 1);
    if (cJSON_IsFalse(cJSON_GetObjectItemCaseSensitive(want, "Enabled"))) {
        put(c, "Enabled", cJSON_CreateBool(0));
        put(c, "Status", cJSON_CreateString("Disabled"));
    }
    cJSON *profiles = cJSON_GetObjectItemCaseSensitive(c, "CredentialAccessProfile");
    for (int i = cJSON_GetArraySize(profiles); i-- > 0;)
        if (!has_profile(want, text_of(cJSON_GetArrayItem(profiles, i), "AccessProfile"))) cJSON_DeleteItemFromArray(profiles, i);
    const char *from = text_of(want, "ValidFrom"), *to = text_of(want, "ValidTo"), *until = text_of(have, "ValidTo");
    if (strcmp(from, text_of(have, "ValidFrom")) > 0) put(c, "ValidFrom", cJSON_CreateString(from));
    if (to[0] && (!until[0] || strcmp(to, until) < 0)) put(c, "ValidTo", cJSON_CreateString(to));
    return c;
}

/* Take from the cards and PINs what the settings take away, and give nothing yet. */
static int narrow(vapix *v, const cJSON *desired, const cJSON *current, apply_stats *st, refusals *r) {
    cJSON *less = cJSON_CreateArray();
    const cJSON *want;
    cJSON_ArrayForEach(want, desired) {
        const cJSON *have = find(current, token_of(want));
        cJSON *c = have ? narrowed(have, want) : NULL;
        if (c && !same(c, have)) cJSON_AddItemToArray(less, c);
        else cJSON_Delete(c);
    }
    int rc = set_changed(v, &KINDS[CREDENTIALS], less, current, st, r);
    cJSON_Delete(less);
    return rc;
}

int apply_settings(vapix *v, const cJSON *settings, apply_stats *st) {
    memset(st, 0, sizeof *st);
    const cJSON *format = cJSON_GetObjectItemCaseSensitive(settings, "format");
    if (!cJSON_IsString(format) || strcmp(format->valuestring, "axis-pacs-1") != 0) {
        snprintf(v->fault, sizeof v->fault, "settings format is not axis-pacs-1");
        return -1;
    }
    const cJSON *desired[NKINDS], *doors = cJSON_GetObjectItemCaseSensitive(settings, "doors"), *want;
    for (size_t i = 0; i < NKINDS; i++) {
        desired[i] = cJSON_GetObjectItemCaseSensitive(settings, KINDS[i].key);
        if (!cJSON_IsArray(desired[i])) {
            snprintf(v->fault, sizeof v->fault, "settings have no %s list", KINDS[i].key);
            return -1;
        }
    }
    refusals r = {"", 0};
    cJSON *current[NKINDS] = {0};
    /* A kind that cannot be listed is left alone in this run (`current` NULL), and the others still change. */
    const managed *cards = &KINDS[CREDENTIALS];
    current[CREDENTIALS] = list_all(v, cards);
    if (!current[CREDENTIALS]) {
        if (refused(&r, v) != 0) goto out;
    } else if (remove_stale(v, cards, desired[CREDENTIALS], current[CREDENTIALS], st, &r) != 0
               || narrow(v, desired[CREDENTIALS], current[CREDENTIALS], st, &r) != 0) {
        goto out;
    }
    if (lock_doors(v, doors, st, &r) != 0) goto out;
    const cJSON *zone = cJSON_GetObjectItemCaseSensitive(settings, "timezone");
    if (cJSON_IsString(zone) && zone->valuestring[0] && clock_set_zone(v, zone->valuestring) != 0 && cJSON_GetArraySize(desired[SCHEDULES]) > 0) {
        refused(&r, v);
        goto out;
    }
    for (size_t i = 0; i < NKINDS; i++) {
        if (i != CREDENTIALS && !(current[i] = list_all(v, &KINDS[i])) && refused(&r, v) != 0) goto out;
    }
    for (size_t i = 0; i < NKINDS; i++) {
        if (current[i] && set_changed(v, &KINDS[i], desired[i], current[i], st, &r) != 0) goto out;
    }
    cJSON_ArrayForEach(want, doors) {
        if (apply_door(v, want, st) != 0 && refused(&r, v) != 0) goto out;
    }
    readers_take_pins(v, settings);              /* not refused settings: the door's page says what the readers take (reader.h) */
    for (size_t i = NKINDS; i-- > 0;) {
        if (i != CREDENTIALS && current[i] && remove_stale(v, &KINDS[i], desired[i], current[i], st, &r) != 0) goto out;
    }
out:
    for (size_t i = 0; i < NKINDS; i++) cJSON_Delete(current[i]);
    if (r.count == 0) return 0;
    memcpy(v->fault, r.text, sizeof v->fault);
    return -1;
}

cJSON *read_inventory(vapix *v) {
    cJSON *doors = vapix_list(v, "doorcontrol", "axtdc:GetDoorList", "Door");
    cJSON *aps = doors ? vapix_list(v, "pacs", "pacsaxis:GetAccessPointList", "AccessPoint") : NULL;
    if (!aps) { cJSON_Delete(doors); return NULL; }
    cJSON *inv = cJSON_CreateObject();
    cJSON *out = cJSON_AddArrayToObject(inv, "doors");
    const cJSON *d;
    cJSON_ArrayForEach(d, doors) {
        cJSON *item = cJSON_CreateObject();
        cJSON_AddStringToObject(item, "token", token_of(d));
        const cJSON *name = cJSON_GetObjectItemCaseSensitive(d, "Name");
        cJSON_AddStringToObject(item, "name", cJSON_IsString(name) ? name->valuestring : "");
        cJSON *list = cJSON_AddArrayToObject(item, "access_points");
        const cJSON *ap;
        cJSON_ArrayForEach(ap, aps) {
            const cJSON *entity = cJSON_GetObjectItemCaseSensitive(ap, "Entity");
            if (cJSON_IsString(entity) && strcmp(entity->valuestring, token_of(d)) == 0) cJSON_AddItemToArray(list, cJSON_CreateString(token_of(ap)));
        }
        cJSON_AddItemToArray(out, item);
    }
    cJSON_Delete(doors);
    cJSON_Delete(aps);
    return inv;
}
