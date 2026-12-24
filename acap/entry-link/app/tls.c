#include "tls.h"

#include <openssl/err.h>
#include <openssl/pem.h>
#include <openssl/rand.h>
#include <openssl/x509v3.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "util.h"

static int extend(X509 *cert, X509V3_CTX *ctx, int nid, const char *value) {
    X509_EXTENSION *e = X509V3_EXT_conf_nid(NULL, ctx, nid, value);
    int ok = e && X509_add_ext(cert, e, -1) == 1;
    X509_EXTENSION_free(e);
    return ok;
}

static X509 *certify(EVP_PKEY *key, const char *ip) {
    X509 *c = X509_new();
    unsigned char serial[16];
    char names[80];
    snprintf(names, sizeof names, "IP:%s", ip);
    if (!c || RAND_bytes(serial, sizeof serial) != 1) { X509_free(c); return NULL; }
    serial[0] = (serial[0] & 0x7f) | 0x40;                                  /* positive, and never short */
    BIGNUM *n = BN_bin2bn(serial, sizeof serial, NULL);
    X509_NAME *who = X509_get_subject_name(c);
    X509V3_CTX ctx;
    X509V3_set_ctx_nodb(&ctx);
    X509V3_set_ctx(&ctx, c, c, NULL, NULL, 0);
    /* An authority of its own (CA:TRUE): clients accept a certificate that signed itself only as one. It signs nothing else. */
    int ok = n && BN_to_ASN1_INTEGER(n, X509_get_serialNumber(c)) && X509_set_version(c, 2) == 1
        && X509_NAME_add_entry_by_txt(who, "CN", MBSTRING_ASC, (const unsigned char *)"PhotonEntry entry-link", -1, -1, 0) == 1
        && X509_set_issuer_name(c, who) == 1 && ASN1_TIME_set_string_X509(X509_getm_notBefore(c), "20200101000000Z") == 1
        && ASN1_TIME_set_string_X509(X509_getm_notAfter(c), "20491231235959Z") == 1 && X509_set_pubkey(c, key) == 1
        && extend(c, &ctx, NID_basic_constraints, "critical,CA:TRUE,pathlen:0")
        && extend(c, &ctx, NID_key_usage, "critical,digitalSignature,keyEncipherment,keyCertSign") && extend(c, &ctx, NID_ext_key_usage, "serverAuth")
        && extend(c, &ctx, NID_subject_key_identifier, "hash") && extend(c, &ctx, NID_subject_alt_name, names) && X509_sign(c, key, EVP_sha256()) > 0;
    BN_free(n);
    if (!ok) { X509_free(c); return NULL; }
    return c;
}

static int save(const char *path, EVP_PKEY *key, X509 *cert) {
    BIO *mem = BIO_new(BIO_s_mem());
    char *text = NULL;
    int rc = -1;
    if (mem && PEM_write_bio_PrivateKey(mem, key, NULL, NULL, 0, NULL, NULL) == 1 && PEM_write_bio_X509(mem, cert) == 1) {
        long len = BIO_get_mem_data(mem, &text);
        rc = write_file_atomic(path, text, (size_t)len, 0600);
    }
    BIO_free(mem);
    return rc;
}

SSL_CTX *tls_server(const char *state_dir, const char *ip, char pem[TLS_CERT_MAX]) {
    char path[1024];
    path_join(path, sizeof path, state_dir, "local-tls.pem");
    EVP_PKEY *key = NULL;
    X509 *cert = NULL;
    FILE *f = fopen(path, "r");
    if (f) {
        key = PEM_read_PrivateKey(f, NULL, NULL, NULL);
        cert = PEM_read_X509(f, NULL, NULL, NULL);
        fclose(f);
    }
    if (!key || !cert || X509_check_private_key(cert, key) != 1 || X509_check_ip_asc(cert, ip, 0) != 1) {
        X509_free(cert);
        if (!key) key = EVP_RSA_gen(2048);                                  /* RSA: what every intercom's TLS can do */
        cert = key ? certify(key, ip) : NULL;
        if (cert && save(path, key, cert) != 0) { X509_free(cert); cert = NULL; }
        if (cert) LOG_INFO("a certificate for the intercoms' endpoint at %s", ip);
    }
    SSL_CTX *ctx = cert ? SSL_CTX_new(TLS_server_method()) : NULL;
    BIO *mem = BIO_new(BIO_s_mem());
    char *text = NULL;
    long len = cert && mem && PEM_write_bio_X509(mem, cert) == 1 ? BIO_get_mem_data(mem, &text) : 0;
    int ok = ctx && len > 0 && len < TLS_CERT_MAX && SSL_CTX_use_certificate(ctx, cert) == 1 && SSL_CTX_use_PrivateKey(ctx, key) == 1
        && SSL_CTX_set_min_proto_version(ctx, TLS1_2_VERSION) == 1;
    if (ok) {
        memcpy(pem, text, (size_t)len);
        pem[len] = '\0';
        SSL_CTX_set_options(ctx, SSL_OP_NO_TICKET | SSL_OP_NO_RENEGOTIATION | SSL_OP_NO_COMPRESSION);
        SSL_CTX_set_session_cache_mode(ctx, SSL_SESS_CACHE_OFF);
    } else {
        LOG_ERR("no HTTPS for the intercoms: the key or the certificate cannot be made or kept");
        SSL_CTX_free(ctx);
        ctx = NULL;
    }
    ERR_clear_error();
    BIO_free(mem);
    X509_free(cert);
    EVP_PKEY_free(key);
    return ctx;
}
