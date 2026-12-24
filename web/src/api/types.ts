/** The shapes the PhotonEntry API returns (api/app/routes/*). Only what the web app reads is typed. */

export interface TenantAccess {
  id: string
  name: string
  /** Its address in every Photon app, /org/<slug>/ (from the directory; empty until the directory has sent it: the id stands in). */
  slug: string
  former_slugs: string[]
  status: 'active' | 'suspended'
  partner_id: string | null
  role: 'owner' | 'admin' | 'operator' | 'viewer'
  scope: { all: true } | { sites: string[] }
  source: 'direct' | 'partner'
  expires_at: string | null
  capabilities: string[]
}

export interface Me {
  id: string
  name: string
  email: string
  is_platform_admin: boolean
  tenants: TenantAccess[]
  /** How long a new PIN may be (api/app/pins.py). */
  pin_digits?: { min: number; max: number }
}

export interface Site {
  id: string
  slug: string
  name: string
  address: string
  timezone: string
}

export interface InventoryDoor { token: string; name: string; access_points: string[] }

export interface Controller {
  id: string
  site_id: string
  name: string
  /** retiring: going out of service, and it has not confirmed yet that its cards are gone (`warning` says what to do). */
  state: 'claimed' | 'retiring' | 'disabled'
  warning?: string | null
  device: { model?: string; serial?: string; firmware?: string; app_version?: string }
  inventory: { doors: InventoryDoor[] } | null
  settings: { latest: number; applied: number; error: string; current: boolean }
  last_seen: string | null
  health: { uptime_s?: number; queued_events?: number; clock?: string; timezone?: string; time_servers?: string; time_synced?: boolean | null; clock_refused_at?: string }
  /** The controller's clock is off (app/clocks.py): its schedules, removals and lockdowns depend on it. */
  clock?: { severity: 'warning' | 'critical'; text: string } | null
  /** The demo's simulated controllers (docs/DEMO.md); sent to Photon staff only. */
  simulated?: boolean
}

export interface Door {
  id: string
  name: string
  controller_id: string
  controller_door: string
  access_time_s: number
  open_too_long_s: number
  pre_alarm_s: number
  unlock_schedule_id: string | null
  /** What does not fit between the PINs people get and what this door's readers take (api/app/pins.py). */
  pin_problem?: string | null
}

export interface Window { days: string[]; start: string; end: string }
export interface Schedule { id: string; name: string; windows: Window[]; on_holidays: 'off' | 'normal' }
export interface Rule { doors: string[]; schedule_id: string | null }
export interface Group { id: string; name: string; rules: Rule[]; for_visitors?: boolean; installer_test?: boolean }
export interface Holiday { day: string; name: string }

export interface Cardholder {
  id: string
  name: string
  ref: string | null
  email: string
  person_id: string | null
  suspended: boolean
  valid_from: string | null
  valid_to: string | null
  groups: string[]
  /** Whether the doors of the cardholder's sites have the newest settings: a suspension or a removed card works there only once `current`. */
  doors?: 'current' | 'updating' | 'waiting'
  /** Suspended by PhotonEntry itself: they left the organization in PhotonID, or lost the app access (the server's LOST_ACCESS). */
  suspended_why?: 'left' | 'app_access' | null
  /** Their access to the app ended, and an admin is asked about their cards: `app_only`: they are still in the organization; `unknown`: not known yet. */
  access_lost_at?: string | null
  access_lost_why?: 'unknown' | 'app_only' | null
  /** Which doors do not have them yet, and since when their controller is offline (null: it is not). Only on a person of their own. */
  behind?: { door: string; site_id: string; offline_since: string | null }[]
}

export interface Credential {
  id: string
  kind: 'card' | 'pin'
  card_format: 'h10301' | 'w34' | 'raw' | null
  card_facility: number | null
  hint: string
  enabled: boolean
  /** On in the settings last published at every site of its holder: before that the doors do not know it. */
  published?: boolean
  valid_from: string | null
  valid_to: string | null
}

export interface DoorEvent {
  controller_id: string
  seq: number
  occurred_at: string
  received_at: string
  topic: string
  door_id: string | null
  door: string | null
  cardholder_id: string | null
  cardholder: string | null
  /** The API's own words and weight for the event (app/events.py); the page words the controller's topics itself and uses these for the rest. */
  label?: string
  severity?: 'info' | 'warning' | 'critical'
  /** For "Opened from the intercom": who answered the call, from PhotonVox ("Ann Lee (101)"). */
  answered_by?: string | null
  reason: string | null
  state: string | null
}

export interface TemplateSlot { key: string; name: string; hint: string; required: boolean }
export interface SiteTemplate {
  key: string
  name: string
  description: string
  note: string
  holidays: string | null
  options: { key: string; label: string; default: boolean }[]
  slots: TemplateSlot[]
  schedules: { key: string; name: string; windows: Window[]; on_holidays: string }[]
  groups: { key: string; name: string; description: string }[]
}

export interface Applied {
  template: string
  doors: Record<string, string>
  schedules: Record<string, string>
  groups: Record<string, string>
  holidays_added: number
}

/** Who can open a door at this moment (api/app/who.py): from what the doors were sent, never from drafts. */
export interface WhoCanOpen {
  door: string
  at: string
  people: { id: string; name: string; groups: string[]; cards: number; pins: number }[]
  /** Its schedule holds it unlocked: anybody can open it. */
  unlocked: boolean
  locked_down: boolean
  /** Its controller has not taken the newest settings: somebody who is not listed may still get in. */
  behind: boolean
}

/** Something at a site that needs a person (api/app/alerts.py); the site's admins are mailed about it too. */
export interface Alert { id: string; site_id: string; kind: string; severity: 'warning' | 'critical'; title: string; detail: string; since: string }

/** The sites the person may publish, and what a publish would change at their doors (api/app/routes/tenants.py `changes`). */
export interface Changes {
  /** Taking access away does not wait for a publish; what is added does. */
  cuts_at_once: boolean
  sites: { site_id: string; site: string; slug: string; unpublished: string[]; doors: 'current' | 'updating' | 'waiting'; published_at: string | null }[]
}

export interface Published { controllers: { controller_id: string; version: number; changed: boolean }[] }

export interface Member {
  person_id: string
  name: string
  email: string
  role: string
  scope: { all: true } | { sites: string[] }
  source: string
  pending: boolean
}

/** An Akuvox intercom at a door (BUILD-GUIDE §5). Its secrets are only in the audited setup view (IntercomSetup). */
export interface Intercom {
  id: string
  name: string
  door_id: string
  door: string
  model: string
  mac: string
  relay_address: string
  relay_target: string
  sip_server: string
  sip_port: number
  sip_transport: 'udp' | 'tcp' | 'tls'
  sip_user: string
  sip_password_set: boolean
  /** Its door station in PhotonVox: the SIP account above is that station's, kept current by PhotonEntry. */
  vox_station_id: string
  sip_synced_at: string | null
  last_fetch_at: string | null
  last_fetch_ip: string
  rotated_at?: string | null
  /** Its secrets were made new and it has not fetched from its new address yet. */
  awaiting_new_settings?: boolean
  /** Its old address serves it no more: somebody types the new one into it (audit ENT-12). */
  address_to_type?: boolean
  /** Somebody saw its phone password, and it is still in use. */
  sip_seen_at?: string | null
  /** The installer says that it is on a network of its own. */
  own_network?: boolean
  /** How it reaches the door's controller: plain HTTP, HTTPS, or HTTPS with only that controller's certificate accepted (ENT-B-2). */
  relay_tls?: 'off' | 'on' | 'pinned'
  /** `controller`: waiting for its certificate; `intercom`: waiting until the intercom has come over HTTPS; `used`. */
  relay_tls_state?: 'off' | 'controller' | 'intercom' | 'used'
  /** Its key crossed the network unencrypted before, and is still the same. */
  relay_key_was_readable?: boolean
  /** The demo's simulated intercoms (docs/DEMO.md); sent to Photon staff only. */
  simulated?: boolean
}

export interface IntercomSetup {
  provision_url: string
  unlock_code: string
  admin_user: string
  admin_password: string
  /** What its web page still takes, until it has fetched the new settings. */
  admin_password_before?: string | null
}

/** A PhotonVox door station, to choose for an intercom (never its SIP password). */
export interface VoxStation {
  id: string
  name: string
  site_id: string | null
  extension: string
}

/** What a door's controller said about its lockdown, or its release. `left`: it was locked down, and is not any more. `offline_since`: the controller
 *  is away, so what it said is from before then. */
export interface LockdownDoor {
  door_id: string
  door: string
  state: 'sent' | 'done' | 'failed' | 'expired' | 'not_sent' | 'left'
  error: string
  offline_since?: string | null
}

/** A site's lockdown (api/app/routes/lockdown.py). */
export interface Lockdown {
  id: string
  site_id: string
  site: string
  whole_site: boolean
  reason: string
  source: 'app' | 'input'
  started_by: string
  started_at: string
  active: boolean
  ended_at: string | null
  ended_by: string | null
  end_reason: string | null
  /** Ended, but a door has not confirmed its release yet (the worker sends it again): it may still be locked down there. */
  releasing?: boolean
  doors: LockdownDoor[]
  /** Taken out while the lockdown was on, with who and why. Absent from an API that cannot release one door. */
  released?: (LockdownDoor & { reason: string; by: string; at: string; was_locked_down: boolean })[]
  /** Doors that were asked for and left alone, because people might not be able to leave through them. */
  skipped?: { door_id: string; door: string; why: string; detail: string }[]
}

/** An installer's or firm's license (api/app/routes/commissioning.py). */
export interface License {
  id: string
  owner: 'partner' | 'organization'
  state: 'PA' | 'OH' | 'WV'
  kind: string
  kind_label: string
  holder: string
  number: string
  expires_on: string | null
  expired: boolean
  expiring: boolean
  removed: boolean
  text: string
}

export interface Licenses {
  kinds: Record<string, Record<string, string>>
  can_manage_partner: boolean
  can_manage_organization: boolean
  licenses: License[]
}

/** A door's signed commissioning record (ARCHITECTURE §7.2). */
export interface CommissioningRecord {
  id: string
  door_id: string
  jurisdiction: 'PA' | 'OH' | 'WV' | 'ZZ'
  lock_type: string
  lock_type_label: string
  failure_state: 'fail_secure' | 'fail_safe'
  egress: string
  special_locking: string
  fire_release: 'tested' | 'none_present'
  fire_tested_on: string | null
  fire_tested_by: string
  rex_checked: boolean
  contact_checked: boolean
  /** The installer tried it: people can leave with the power off, with the controller off, during a lockdown. Null: signed before this was asked. */
  exit_power_off?: boolean | null
  exit_controller_off?: boolean | null
  exit_lockdown?: boolean | null
  /** How that was tried, when it was with the app's lockdown test. */
  exit_lockdown_how?: string
  /** How people leave: `exit_paths` of the site's choices. A lockdown leaves a door alone whose record does not say it (audit ENT-1). */
  exit_path?: string
  exit_path_label?: string
  /** Why the record names another state than the site's address. */
  state_reason?: string
  reader_ul_verified: boolean
  ahj_reference: string
  installer: string
  license: string | null
  notes: string
  signed_by: string
  signed_at: string
  voided_at: string | null
  voided_by: string | null
  void_reason: string | null
}

/** A lockdown tried on one door for a minute (api/app/routes/lockdown_test.py). */
export interface LockdownTest {
  id: string
  /** `not_confirmed`: its time is over, and the controller has not said that it ended. */
  state: 'waiting' | 'running' | 'ended' | 'refused' | 'not_delivered' | 'not_confirmed'
  seconds: number
  error: string
  why: string
  /** The controller saw the door open this many seconds after it was locked down. */
  opened_after_s: number | null
  /** Why it shows nothing: it ended before anybody could try. */
  cut_short: string
  got_out: boolean | null
  started_at: string
  by: string
  /** How they were to leave: the test says nothing about another way. */
  exit_path?: string
  /** At the controller door that the door is on now. */
  here: boolean
}

export interface LockdownTestInfo {
  /** Whether a lockdown can be tried from the app at all (not before it was tried on a real controller). */
  on?: boolean
  test: LockdownTest | null
  seconds: number
  in_use: boolean
  may_start: boolean
  /** The door is in use: one of the organization's own admins has to agree first. */
  needs_consent: boolean
  may_allow: boolean
  allowed_until: string | null
}

export interface DoorCommissioning { door_id: string; door: string; in_service: boolean; why: '' | 'never' | 'voided' | 'moved'; record: CommissioningRecord | null }

export interface SiteCommissioning {
  jurisdiction: 'PA' | 'OH' | 'WV' | 'ZZ'
  /** What the site's address says ('ZZ': another state; null: nothing). Recording another state needs a written reason. */
  state_from_address?: 'PA' | 'OH' | 'WV' | 'ZZ' | null
  required_license: Record<string, string>
  /** The license a record with a fire release must name, by state. */
  fire_license?: Record<string, string>
  fire_test_days?: number
  /** How people can leave through a door (mechanical, power_cut, controller), in words. */
  exit_paths?: Record<string, string>
  lock_types: Record<string, string>
  special_locking: Record<string, string>
  doors: DoorCommissioning[]
}

/** A visitor's pass (api/app/routes/passes.py). `pin` and `card_number` come only when it is issued. */
export interface VisitorPass {
  id: string
  visitor_name: string
  visitor_email: string | null
  group_id: string
  group: string
  valid_from: string
  valid_to: string
  state: 'active' | 'upcoming' | 'over' | 'revoked'
  host: string
  created_at: string
  emailed: boolean
  link: string
  revoked_by: string | null
  /** Revoked before its end: the doors whose controller has not heard of it yet. */
  may_still_open?: string[]
  pin?: string | null
  card_number?: string | null
  /** The pass's QR code (an SVG data: URI): its card number, for the intercom's camera. */
  qr?: string | null
}

/** The visitor's own view of their pass (no sign-in). */
export interface PassPage {
  visitor_name: string
  site: string
  address: string
  timezone: string
  host: string
  valid_from: string
  valid_to: string
  state: VisitorPass['state']
  pin: string | null
  card_number: string | null
  qr: string | null
}
