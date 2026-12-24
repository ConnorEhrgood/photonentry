/* HTTPS for the intercoms' endpoint (audits ENT-B-2): the key that opens a door from a call is in the intercom's request, and over plain HTTP anybody
 * who listens on that network reads it.
 *
 * entry-link makes its own key and certificate (`local-tls.pem` in the state directory) and keeps them. No authority signs it: the cloud, which gets it
 * over our own signed link, gives it to the intercom, and an intercom that is told to accepts no other ("pinned"). It is valid from 2020 to 2049, because
 * neither clock here can be trusted, and names the address the intercoms use; when that address changes, the same key gets a new certificate. */
#ifndef ENTRY_LINK_TLS_H
#define ENTRY_LINK_TLS_H

#include <openssl/ssl.h>

#define TLS_CERT_MAX 4000

/* The server's context for this address, making the key and the certificate where needed. `pem` gets the certificate. NULL: it cannot be done. */
SSL_CTX *tls_server(const char *state_dir, const char *ip, char pem[TLS_CERT_MAX]);

#endif
