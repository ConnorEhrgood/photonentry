/* The controller's access-control API (VAPIX JSON: POST /vapix/<endpoint> with {"prefix:Method": {...}}; sim/reference/AXIS-PACS.md). */
#ifndef ENTRY_LINK_VAPIX_H
#define ENTRY_LINK_VAPIX_H

#include "../../vendor/cjson/cJSON.h"
#include "http.h"

#define FAULT_MAX 500      /* one fault: a command result's error in the protocol is at most 500 characters (a longer one refuses the whole sync) */

typedef struct {
    const char *base;      /* http://127.0.0.12 on the controller; the simulator's address in tests */
    const char *user;
    const char *pass;
    http_client *http;
    char fault[960];       /* the last fault or transport error (up to FAULT_MAX), or all of apply_settings' together; for logs and apply_error */
    int answered;          /* the last call got an answer (a fault is one); 0: the controller could not be reached */
} vapix;

/* Call one method. Takes ownership of `msg` (NULL: {}). Returns the response object (caller deletes) or NULL with `fault` set. */
cJSON *vapix_call(vapix *v, const char *endpoint, const char *method, cJSON *msg);

/* One method of a JSON CGI (POST /axis-cgi/<cgi>, {"apiVersion", "method", "params"}): returns its "data" object (caller deletes) or NULL with
 * `fault` set. These answer an error with HTTP 200 and an "error" object. Takes ownership of `params` (NULL: none). */
cJSON *vapix_cgi(vapix *v, const char *cgi, const char *method, cJSON *params);

/* Every item of a Get<X>List, following NextStartReference. Returns a JSON array (caller deletes) or NULL. */
cJSON *vapix_list(vapix *v, const char *endpoint, const char *method, const char *key);

#endif
