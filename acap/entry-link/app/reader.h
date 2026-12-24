/* How long a PIN the readers take (audit ENT-10). The controller cuts what is typed at a reader by three fields of its IdPoint (VAPIX IdPoint service):
 * at MaxPINSize digits the PIN counts at once, whatever is typed after it; a shorter one counts when the EndOfPIN key is pressed; one shorter than
 * MinPINSize never does. When both sizes are the same, EndOfPIN is ignored. Axis's own setup writes 4 and 4, so a PIN of six digits opens nothing. */
#ifndef ENTRY_LINK_READER_H
#define ENTRY_LINK_READER_H

#include "vapix.h"

/* Make the readers at the settings' doors take PINs of `pin_digits.min` to `.max` digits, where they do not yet; nothing is made narrower, unless every
 * PIN has the same length: then the readers get exactly that, and nobody needs the end key. Only
 * readers that take PINs at all; not Aperio's (their own configuration has the same numbers and must match) and not SmartIntego's (no PINs). What the
 * controller refuses is logged, and shows in the inventory: it is no reason to hold back settings. Returns how many were changed. */
int readers_take_pins(vapix *v, const cJSON *settings);

/* Add to each door of the inventory what its readers take: "pins": {"min", "max", "end"}, the narrowest of them; all 0 when no reader there takes
 * a PIN. Nothing is added when the controller does not say. */
void readers_report(vapix *v, cJSON *inventory);

#endif
