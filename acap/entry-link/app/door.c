#include "door.h"

#include <stdio.h>
#include <string.h>

static const char *text_of(const cJSON *o, const char *key) {
    const cJSON *s = cJSON_GetObjectItemCaseSensitive(o, key);
    return cJSON_IsString(s) ? s->valuestring : "";
}

static int act(vapix *v, const char *method, const char *door) {
    cJSON *msg = cJSON_CreateObject();
    cJSON_AddStringToObject(msg, "Token", door);
    cJSON *out = vapix_call(v, "doorcontrol", method, msg);
    if (!out) return -1;
    cJSON_Delete(out);
    return 0;
}

int door_state(vapix *v, const char *door, char mode[DOOR_MODE_MAX], char contact[DOOR_MODE_MAX]) {
    mode[0] = contact[0] = '\0';
    cJSON *msg = cJSON_CreateObject();
    cJSON_AddStringToObject(msg, "Token", door);
    cJSON *out = vapix_call(v, "doorcontrol", "tdc:GetDoorState", msg);
    if (!out) return -1;
    const cJSON *st = cJSON_GetObjectItemCaseSensitive(out, "DoorState");
    snprintf(mode, DOOR_MODE_MAX, "%s", text_of(st, "DoorMode"));
    snprintf(contact, DOOR_MODE_MAX, "%s", text_of(st, "DoorPhysicalState"));
    cJSON_Delete(out);
    return 0;
}

int door_mode(vapix *v, const char *door, char mode[DOOR_MODE_MAX]) {
    char contact[DOOR_MODE_MAX];
    return door_state(v, door, mode, contact);
}

/* The controller refused an action: the door's mode ("": it cannot be read). Keeps the refusal in `v->fault`. */
static void mode_after_refusal(vapix *v, const char *door, char mode[DOOR_MODE_MAX]) {
    char refusal[sizeof v->fault];
    memcpy(refusal, v->fault, sizeof refusal);
    mode[0] = '\0';
    if (v->answered) door_mode(v, door, mode);
    memcpy(v->fault, refusal, sizeof refusal);
}

static int act_or_locked_down(vapix *v, const char *method, const char *door) {
    if (act(v, method, door) == 0) return 0;
    char mode[DOOR_MODE_MAX];
    mode_after_refusal(v, door, mode);
    return strcmp(mode, "LockedDown") == 0 ? 0 : -1;
}

int door_access(vapix *v, const char *door) { return act(v, "tdc:AccessDoor", door); }
int door_unlock(vapix *v, const char *door) { return act(v, "tdc:UnlockDoor", door); }

int door_lock(vapix *v, const char *door) {
    return act_or_locked_down(v, "tdc:LockDoor", door);
}

int door_lockdown(vapix *v, const char *door) {
    return act_or_locked_down(v, "tdc:LockDownDoor", door);
}

/* The first item of a Get<X> answer for one token, or NULL. The caller deletes it. */
static cJSON *get(vapix *v, const char *method, const char *key, const char *token) {
    cJSON *msg = cJSON_CreateObject();
    cJSON_AddItemToArray(cJSON_AddArrayToObject(msg, "Token"), cJSON_CreateString(token));
    cJSON *out = vapix_call(v, "doorcontrol", method, msg);
    cJSON *first = cJSON_DetachItemFromArray(cJSON_GetObjectItemCaseSensitive(out, key), 0);
    cJSON_Delete(out);
    return first;
}

int door_schedule_link(vapix *v, const char *door, const char *link, char *had, size_t size) {
    cJSON *cfg = get(v, "axtdc:GetDoorConfiguration", "DoorConfiguration", door);
    if (!cfg) {
        if (v->answered) snprintf(v->fault, sizeof v->fault, "the controller has no door %s", door);
        return -1;
    }
    if (had) snprintf(had, size, "%s", text_of(cfg, "DoorScheduleConfiguration"));
    if (!link || strcmp(link, text_of(cfg, "DoorScheduleConfiguration")) == 0) {
        cJSON_Delete(cfg);
        return 0;
    }
    cJSON_DeleteItemFromObjectCaseSensitive(cfg, "DoorScheduleConfiguration");
    cJSON_AddStringToObject(cfg, "DoorScheduleConfiguration", link);
    cJSON *msg = cJSON_CreateObject();
    cJSON_AddItemToArray(cJSON_AddArrayToObject(msg, "DoorConfiguration"), cfg);
    cJSON *out = vapix_call(v, "doorcontrol", "axtdc:SetDoorConfiguration", msg);
    if (!out) return -1;
    cJSON_Delete(out);
    return 0;
}

/* 1 if the door's schedule asks for an unlocked door now, 0 if not (or it has none), -1 if the controller did not say. */
static int open_by_schedule(vapix *v, const char *door) {
    cJSON *cfg = get(v, "axtdc:GetDoorConfiguration", "DoorConfiguration", door);
    if (!cfg) return -1;
    int open = 0;
    const char *link = text_of(cfg, "DoorScheduleConfiguration");
    if (link[0]) {
        cJSON *ds = get(v, "axtdc:GetDoorScheduleConfiguration", "DoorScheduleConfiguration", link);
        if (!ds) open = -1;
        const cJSON *first = cJSON_GetArrayItem(cJSON_GetObjectItemCaseSensitive(ds, "DoorSchedule"), 0), *st;
        /* Axis: the first state with an active schedule decides. */
        cJSON_ArrayForEach(st, cJSON_GetObjectItemCaseSensitive(first, "ScheduledState")) {
            cJSON *msg = cJSON_CreateObject();
            cJSON_AddItemToObject(msg, "Token", cJSON_Duplicate(cJSON_GetObjectItemCaseSensitive(st, "ScheduleToken"), 1));
            cJSON *out = vapix_call(v, "schedule", "axsch:ScheduleActive", msg);
            int active = cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(out, "Active"));
            if (!out) open = -1;
            cJSON_Delete(out);
            if (open < 0 || active) {
                if (active) open = strcmp(text_of(st, "EnterAction"), "Unlock") == 0;
                break;
            }
        }
        cJSON_Delete(ds);
    }
    cJSON_Delete(cfg);
    return open;
}

int door_end_lockdown(vapix *v, const char *door) {
    if (act(v, "tdc:LockDownReleaseDoor", door) == 0) return 0;
    char mode[DOOR_MODE_MAX];
    mode_after_refusal(v, door, mode);
    return mode[0] && strcmp(mode, "LockedDown") != 0 ? 0 : -1;          /* any other mode: it was released already */
}

int door_release(vapix *v, const char *door) {
    if (door_end_lockdown(v, door) != 0) return -1;
    int open = open_by_schedule(v, door);
    if (open > 0) {
        if (act(v, "tdc:UnlockDoor", door) != 0) return -1;
        open = open_by_schedule(v, door);    /* asked again: if it ended just now, its own "Lock" came first and the door would stand open */
        if (open > 0) return 0;
    }
    char why[sizeof v->fault];
    memcpy(why, v->fault, sizeof why);
    if (door_lock(v, door) != 0) return -1;
    memcpy(v->fault, why, sizeof why);
    return open;                             /* the schedule could not be read: locked, and worth trying again */
}

int door_override(vapix *v, const char *door) {
    if (door_end_lockdown(v, door) != 0) return -1;
    /* Locked first: a door that was unlocked before the lockdown would not go into its access time, and so never lock by itself. */
    return door_lock(v, door) == 0 ? act(v, "tdc:AccessDoor", door) : -1;
}

int door_in_use(vapix *v, const char *door) {
    char mode[DOOR_MODE_MAX];
    return door_mode(v, door, mode) != 0 || strcmp(mode, "Accessed") == 0;
}
