from __future__ import annotations

from typing import List, Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Three database logins (the sister products' split): the OWNER runs migrations and nothing else; the API's routes connect as `entry_app`, to
    # which row-level security applies; the link service (controllers are found by their key, not by a person), the worker and the directory
    # sync connect as `entry_system`. Empty `system_database_url` / `migrate_database_url`: the same as `database_url` (development).
    database_url: str = "postgresql+psycopg://entry_app:entry_app@localhost:5432/photonentry"
    system_database_url: str = ""
    migrate_database_url: str = ""
    # The passwords migration 0001 gives the two login roles. Empty: the role is created without a login.
    app_db_password: str = ""
    system_db_password: str = ""

    # OIDC (PhotonID, Zitadel): tokens carry identity only.
    oidc_issuer: str = ""
    oidc_audience: str = ""
    oidc_jwks_url: str = ""
    oidc_algorithms: str = "RS256"
    # PhotonEntry's own web client at PhotonID. A token another app asked for (its client_id is not this one), even with our audience, is
    # refused everywhere but GET /v1/summary, which the account app's home dashboard calls with its own token (photonid docs/HOME-PLAN.md §2).
    oidc_web_client_id: str = ""
    # The PhotonID account app (the home dashboard): the one origin allowed to read /v1/summary from a browser.
    account_origin: str = "https://account.photonind.com"
    cors_origins: str = ""                  # development: http://localhost:5193

    # The PhotonID directory: our read-only copy, kept by notify-then-pull.
    directory_url: str = ""
    directory_product: str = "entry"
    directory_client_id: str = ""
    directory_client_secret: str = ""
    directory_notice_secret: str = ""       # comma separated during rotation
    directory_pull_every_s: int = 300
    directory_resolve_timeout_s: float = 3.0
    directory_timeout_s: float = 10.0
    # /readyz says so when no pull has succeeded for this long: people, access and organizations removed in PhotonID are still honored here. The
    # directory uses the same three hours for the products it feeds.
    directory_stale_s: int = 10_800

    # Fernet keys for card numbers and PINs at rest (comma separated: the first encrypts, all decrypt), and the key of their fingerprints.
    secrets_key: str = ""
    fingerprint_key: str = ""

    # PhotonGuard's API, where door events go (ARCHITECTURE §9.1). Ours to set, never an organization's (no sender to a URL a user typed).
    guard_api_url: str = "https://api.guard.photonind.com"
    # PhotonVox's API, for door stations and call records (docs/VOX.md). Ours to set, never an organization's.
    vox_api_url: str = "https://api.vox.photonind.com"
    # This web app's address, for links back from Guard's events to PhotonEntry's.
    web_url: str = "https://entry.photonind.com"

    # The provisioning server's public address (Akuvox intercoms fetch their settings from <this>/provision/v1/<token>/; app/routes/provision.py).
    provision_url: str = "https://prov.entry.photonind.com"

    # The certificates (PEM file, at most 9) that an intercom told to accept no others needs besides its controller's: the authorities behind
    # PROVISION_URL and the phone system (app/akuvox.py). Empty: the ones in app/certs/ (Let's Encrypt's roots, which our proxy uses).
    intercom_ca_file: str = ""

    # Email (Postmark, as PhotonVox): visitors' passes. Empty token: nothing is sent.
    postmark_token: str = ""
    mail_from: str = "PhotonEntry <entry@photonind.com>"

    # Whether a change that only takes access away (a group or door removed, a schedule shortened) reaches the doors at once, as removing a person
    # does. Off: it waits for a publish like any other change (app/cuts.py; the app's words follow this setting).
    cuts_at_once: bool = True

    # Somebody who lost only their access to the PhotonEntry app, and is still in the organization: "ask" the admin about their card, or "suspend" it.
    # Whoever left the organization or was disabled is suspended either way (app/standing.py).
    lost_access: str = "ask"

    # The shortest PIN anyone may be given, and the longest the readers take (4 to 8; app/pins.py).
    pin_min_digits: int = 6
    pin_max_digits: int = 8

    # Lock down doors with a magnetic lock too, where the sign-off says that a button or sensor cuts the lock's power directly (audit ENT-1).
    # Off: a lockdown leaves every magnetic lock alone.
    lockdown_maglocks: bool = False

    # Trying a lockdown on one door from the app (app/routes/lockdown_test.py). Off until bench test H15 has shown on a real controller that it always
    # ends (docs/BENCH-DAY.md part 4). Simulated controllers (the demo) may be tried either way.
    lockdown_tests: bool = False

    # The link service (controllers): how long a sync with nothing to say is held open.
    link_wait_s: float = 25.0

    environment: str = "development"
    # The commit this image was built from (the image's BUILD_SHA build argument; OPERATIONS.md §2.1): /readyz reports it.
    build_sha: str = ""

    @property
    def notice_secrets(self) -> List[str]:
        return [s.strip() for s in self.directory_notice_secret.split(",") if s.strip()]

    @property
    def cors_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def production_safe(self) -> Optional[str]:
        """A reason this configuration is unsafe in production, or None."""
        if not 4 <= self.pin_min_digits <= self.pin_max_digits <= 8:
            return "PIN_MIN_DIGITS and PIN_MAX_DIGITS must be 4 to 8, the first no more than the second"
        if self.lost_access not in ("ask", "suspend"):
            return "LOST_ACCESS is ask or suspend"
        if self.environment != "production":
            return None
        if not self.oidc_issuer or not self.oidc_audience:
            return "OIDC_ISSUER and OIDC_AUDIENCE must be set"
        if not self.directory_url.startswith("https://"):
            return "DIRECTORY_URL must be an https:// URL"
        if not self.directory_client_id or not self.directory_client_secret:
            return "DIRECTORY_CLIENT_ID and DIRECTORY_CLIENT_SECRET must be set"
        if not self.notice_secrets or any(len(s) < 32 for s in self.notice_secrets):
            return "DIRECTORY_NOTICE_SECRET must be set to a long random value"
        if not self.system_database_url:
            return "SYSTEM_DATABASE_URL must be set (the link service and the sync connect as entry_system)"
        if not self.secrets_key:
            return "SECRETS_KEY must be set (card numbers and PINs are kept encrypted with it)"
        if len(self.fingerprint_key) < 32:
            return "FINGERPRINT_KEY must be set to a long random value"
        if not self.cors_list or any(not o.startswith("https://") for o in self.cors_list):
            return "CORS_ORIGINS must list the web app's https:// origin"
        if not self.oidc_web_client_id:
            return "OIDC_WEB_CLIENT_ID must be set (tokens of other apps are refused by it)"
        if not self.account_origin.startswith("https://"):
            return "ACCOUNT_ORIGIN must be an https:// origin"
        return None


settings = Settings()
