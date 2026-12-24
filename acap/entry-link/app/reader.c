#include "reader.h"

#include <stdio.h>
#include <string.h>

#include "util.h"

static const char *text_of(const cJSON *o, const char *key) {
    const cJSON *s = cJSON_GetObjectItemCaseSensitive(o, key);
    return cJSON_IsString(s) ? s->valuestring : "";
}

static int int_of(const cJSON *o, const char *key) {
    const cJSON *n = cJSON_GetObjectItemCaseSensitive(o, key);
    return cJSON_IsNumber(n) ? n->valueint : 0;
}

/* As the cloud takes it (0 to 99): one odd reader must not make it refuse everything this controller says. */
static int digits_of(const cJSON *o, const char *key) {
    int n = int_of(o, key);
    return n < 0 ? 0 : n > 99 ? 99 : n;
}

static const cJSON *by_token(const cJSON *list, const char *token) {
    const cJSON *o;
    cJSON_ArrayForEach(o, list) if (strcmp(text_of(o, "token"), token) == 0) return o;
    return NULL;
}

/* One object of the IdPoint service, or NULL. The caller deletes it. */
static cJSON *get(vapix *v, const char *method, const char *key, const char *token) {
    cJSON *msg = cJSON_CreateObject();
    cJSON_AddItemToArray(cJSON_AddArrayToObject(msg, "Token"), cJSON_CreateString(token));
    cJSON *out = vapix_call(v, "idpoint", method, msg);
    cJSON *first = cJSON_DetachItemFromArray(cJSON_GetObjectItemCaseSensitive(out, key), 0);
    cJSON_Delete(out);
    return first;
}

/* Whether the access point takes a PIN, alone or with a card: one of its authentication profiles asks for one. */
static int asks_for_pin(const cJSON *ap, const cJSON *profiles) {
    const cJSON *t, *f;
    cJSON_ArrayForEach(t, cJSON_GetObjectItemCaseSensitive(ap, "AuthenticationProfile")) {
        const cJSON *p = cJSON_IsString(t) ? by_token(profiles, t->valuestring) : NULL;
        cJSON_ArrayForEach(f, cJSON_GetObjectItemCaseSensitive(p, "IdFactor")) if (strcmp(text_of(f, "IdDataName"), "PIN") == 0) return 1;
    }
    return 0;
}

/* A reader whose PIN length is not the controller's to set. */
static int set_elsewhere(vapix *v, const char *token) {
    cJSON *cfg = get(v, "axtid:GetIdPointConfiguration", "IdPointConfiguration", token);
    const cJSON *kv;
    int other = 0;
    cJSON_ArrayForEach(kv, cJSON_GetObjectItemCaseSensitive(cfg, "Configuration")) {
        const char *name = text_of(kv, "Name"), *value = text_of(kv, "Value");
        other |= strcmp(name, "IdPoint.RS-485HD.Protocol") == 0 && strcmp(value, "AADP") == 0;       /* Aperio */
        other |= strcmp(name, "IdPoint.Reader.Type") == 0 && strcmp(value, "TCPIP") == 0;            /* SmartIntego */
    }
    cJSON_Delete(cfg);
    return other;
}

static int widen(vapix *v, const char *token, int min, int max) {
    cJSON *r = get(v, "axtid:GetIdPoint", "IdPoint", token);
    if (!r) return 0;
    int has_min = int_of(r, "MinPINSize"), has_max = int_of(r, "MaxPINSize");
    int exact = min == max;                                                 /* every PIN has the same length: it counts at its last digit */
    int new_min = exact || has_min > min || has_min <= 0 ? min : has_min, new_max = exact || has_max < max ? max : has_max;
    int end = new_min == new_max || text_of(r, "EndOfPIN")[0];
    if ((new_min == has_min && new_max == has_max && end) || set_elsewhere(v, token)) {
        cJSON_Delete(r);
        return 0;
    }
    cJSON_DeleteItemFromObjectCaseSensitive(r, "MinPINSize");
    cJSON_DeleteItemFromObjectCaseSensitive(r, "MaxPINSize");
    cJSON_AddNumberToObject(r, "MinPINSize", new_min);
    cJSON_AddNumberToObject(r, "MaxPINSize", new_max);
    if (!end) {
        cJSON_DeleteItemFromObjectCaseSensitive(r, "EndOfPIN");
        cJSON_AddStringToObject(r, "EndOfPIN", "#");
    }
    cJSON *msg = cJSON_CreateObject();
    cJSON_AddItemToArray(cJSON_AddArrayToObject(msg, "IdPoint"), r);
    cJSON *out = vapix_call(v, "idpoint", "axtid:SetIdPoint", msg);
    if (!out) {
        LOG_WARN("reader %s still takes PINs of %d to %d digits only: %s", token, has_min, has_max, v->fault);
        return 0;
    }
    cJSON_Delete(out);
    LOG_INFO("reader %s takes PINs of %d to %d digits now (it took %d to %d)", token, new_min, new_max, has_min, has_max);
    return 1;
}

int readers_take_pins(vapix *v, const cJSON *settings) {
    const cJSON *want = cJSON_GetObjectItemCaseSensitive(settings, "pin_digits"), *doors = cJSON_GetObjectItemCaseSensitive(settings, "doors");
    int min = int_of(want, "min"), max = int_of(want, "max"), changed = 0;
    if (min < 1 || max < min || max > 24 || cJSON_GetArraySize(doors) == 0) return 0;               /* 24: the most Axis takes */
    cJSON *aps = vapix_list(v, "pacs", "pacsaxis:GetAccessPointList", "AccessPoint");
    cJSON *profiles = aps ? vapix_list(v, "pacs", "pacsaxis:GetAuthenticationProfileList", "AuthenticationProfile") : NULL;
    const cJSON *ap, *dev, *all = profiles ? aps : NULL;
    cJSON_ArrayForEach(ap, all) {
        if (!by_token(doors, text_of(ap, "Entity")) || !asks_for_pin(ap, profiles)) continue;
        cJSON_ArrayForEach(dev, cJSON_GetObjectItemCaseSensitive(ap, "IdPointDevice")) changed += widen(v, text_of(dev, "IdPoint"), min, max);
    }
    cJSON_Delete(aps);
    cJSON_Delete(profiles);
    return changed;
}

void readers_report(vapix *v, cJSON *inventory) {
    cJSON *aps = vapix_list(v, "pacs", "pacsaxis:GetAccessPointList", "AccessPoint");
    cJSON *profiles = aps ? vapix_list(v, "pacs", "pacsaxis:GetAuthenticationProfileList", "AuthenticationProfile") : NULL;
    cJSON *door, *doors = profiles ? cJSON_GetObjectItemCaseSensitive(inventory, "doors") : NULL;
    cJSON_ArrayForEach(door, doors) {
        int min = 0, max = 0, known = 1;
        char end[9] = "";
        const cJSON *ap, *dev;
        cJSON_ArrayForEach(ap, aps) {
            if (strcmp(text_of(ap, "Entity"), text_of(door, "token")) != 0 || !asks_for_pin(ap, profiles)) continue;
            cJSON_ArrayForEach(dev, cJSON_GetObjectItemCaseSensitive(ap, "IdPointDevice")) {
                cJSON *r = get(v, "axtid:GetIdPoint", "IdPoint", text_of(dev, "IdPoint"));
                if (!r) { known = 0; continue; }
                int lo = digits_of(r, "MinPINSize"), hi = digits_of(r, "MaxPINSize");
                const char *key = lo == hi ? "" : text_of(r, "EndOfPIN");
                if (max == 0 || hi < max) snprintf(end, sizeof end, "%s", key);
                if (max == 0 || hi < max) max = hi;
                if (lo > min) min = lo;
                cJSON_Delete(r);
            }
        }
        if (!known) continue;
        cJSON *pins = cJSON_AddObjectToObject(door, "pins");
        cJSON_AddNumberToObject(pins, "min", min);
        cJSON_AddNumberToObject(pins, "max", max);
        cJSON_AddStringToObject(pins, "end", end);
    }
    cJSON_Delete(aps);
    cJSON_Delete(profiles);
}
