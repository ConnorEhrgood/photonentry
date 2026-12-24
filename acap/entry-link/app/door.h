/* Door actions that need more than one call to the controller (tdc and axtdc, sim/reference/AXIS-PACS.md §2). */
#ifndef ENTRY_LINK_DOOR_H
#define ENTRY_LINK_DOOR_H

#include "vapix.h"

#define DOOR_MODE_MAX 24

/* The door's mode ("Locked", "Unlocked", "Accessed", "LockedDown", ...). 0, or -1 with `v->fault` set. */
int door_mode(vapix *v, const char *door, char mode[DOOR_MODE_MAX]);

/* The same, and the door contact ("Open", "Closed"; "": the controller does not say). */
int door_state(vapix *v, const char *door, char mode[DOOR_MODE_MAX], char contact[DOOR_MODE_MAX]);

/* Read (`link` NULL) or change the door schedule the door is linked to ("": none). `had` (may be NULL): what it was. 0, or -1. */
int door_schedule_link(vapix *v, const char *door, const char *link, char *had, size_t size);

/* Open the door for its access time; unlock it until something locks it. 0, or -1 with `v->fault` set (a locked-down door refuses both). */
int door_access(vapix *v, const char *door);
int door_unlock(vapix *v, const char *door);

/* Lock the door. A door that is locked down stays so, and that counts as done (door_release puts it right). 0, or -1 with `v->fault` set. */
int door_lock(vapix *v, const char *door);

/* Lock the door down. Done as well when it is locked down already (the cloud sends a lockdown again until it hears that it worked). */
int door_lockdown(vapix *v, const char *door);

/* End the door's lockdown, and nothing else: how the door stands then is the controller's. Done as well when it is not locked down. 0, or -1. */
int door_end_lockdown(vapix *v, const char *door);

/* End the door's lockdown (done as well when it is not locked down), then put it in the state its unlock schedule asks for now: the controller
 * ignores the schedule during a lockdown and goes back to "typically Locked" (Axis), so a door locked down in open hours and released at night
 * could stand open, or the other way around. 0, or -1 with `v->fault` set: then the release is worth sending again. */
int door_release(vapix *v, const char *door);

/* Open a door that is locked down once, for its access time (the owner's emergency override): a locked-down door ignores tdc:AccessDoor, so it
 * is released first. The caller locks it down again when door_in_use says no. 0, or -1 with `v->fault` set. */
int door_override(vapix *v, const char *door);

/* 1 while the door is open for its access time (or the controller does not say). */
int door_in_use(vapix *v, const char *door);

#endif
