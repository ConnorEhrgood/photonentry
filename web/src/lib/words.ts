import type { DoorEvent, Window } from '../api/types'

const DAY_NAMES: Record<string, string> = { mo: 'Mon', tu: 'Tue', we: 'Wed', th: 'Thu', fr: 'Fri', sa: 'Sat', su: 'Sun' }
const ORDER = ['mo', 'tu', 'we', 'th', 'fr', 'sa', 'su']

/** "Mon–Fri", "Sat, Sun", "Every day": runs of consecutive days are joined. */
export function days(list: string[]): string {
  const sorted = ORDER.filter((d) => list.includes(d))
  if (sorted.length === 7) return 'Every day'
  const runs: string[][] = []
  for (const d of sorted) {
    const last = runs[runs.length - 1]
    if (last && ORDER.indexOf(d) === ORDER.indexOf(last[last.length - 1]) + 1) last.push(d)
    else runs.push([d])
  }
  return runs.map((r) => (r.length > 2 ? `${DAY_NAMES[r[0]]}–${DAY_NAMES[r[r.length - 1]]}` : r.map((d) => DAY_NAMES[d]).join(', '))).join(', ')
}

/** "08:00" as people here read it: "8:00 AM". "24:00" is the end of the day. */
export function clock(t: string): string {
  const [h, m] = t.split(':').map(Number)
  if (t === '24:00' || t === '00:00') return 'midnight'
  if (t === '12:00') return 'noon'
  return `${h % 12 || 12}:${String(m).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`
}

export function windows(ws: Window[]): string {
  return ws.map((w) => (w.start === '00:00' && w.end === '24:00' ? `${days(w.days)}, all day` : `${days(w.days)} ${clock(w.start)} – ${clock(w.end)}`)).join('; ')
}

const REASONS: Record<string, string> = {
  NotPermittedAtThisTime: 'outside its schedule', CredentialNotEnabled: 'credential turned off', CredentialExpired: 'credential expired',
  CredentialNotActive: 'credential not active yet', InvalidAccessProfile: 'no access group here', Unauthorized: 'no access here',
}

/** An event in a few words, and how it should look: denied and forced are warnings, the rest information. */
export function describe(e: DoorEvent): { text: string; tone: 'ok' | 'info' | 'warning' | 'error' } {
  const t = e.topic
  // entry-link's own events for the intercoms (unlock from a call, tamper, calls): the API's words.
  if (t.startsWith('PhotonEntry/') && e.label) {
    const tone = e.severity === 'critical' ? 'error' : e.severity === 'warning' ? 'warning' : t.endsWith('/Unlock') ? 'ok' : 'info'
    return { text: e.label, tone }
  }
  if (t === 'AccessControl/AccessGranted/Credential') return { text: 'Access granted', tone: 'ok' }
  if (t === 'AccessControl/AccessGranted/Anonymous') return { text: 'Exit button', tone: 'info' }
  if (t === 'AccessControl/AccessTaken/Credential') return { text: 'Door opened after access', tone: 'info' }
  if (t === 'AccessControl/AccessNotTaken/Credential') return { text: 'Access not used', tone: 'info' }
  if (t === 'AccessControl/Denied/Credential') return { text: `Denied: ${REASONS[e.reason ?? ''] ?? (e.reason || 'refused')}`, tone: 'warning' }
  if (t.startsWith('AccessControl/Denied/CredentialNotFound')) return { text: 'Denied: unknown card or PIN', tone: 'warning' }
  if (t === 'Door/State/DoorAlarm') {
    if (e.state === 'DoorForcedOpen') return { text: 'Door forced open', tone: 'error' }
    if (e.state === 'DoorOpenTooLong') return { text: 'Door held open', tone: 'error' }
    return { text: 'Door alarm cleared', tone: 'ok' }
  }
  if (t === 'Door/State/DoorPhysicalState') return { text: e.state === 'Open' ? 'Door opened' : 'Door closed', tone: 'info' }
  if (t === 'Door/State/DoorMode') return { text: `Door ${({ Locked: 'locked', Unlocked: 'unlocked', Accessed: 'unlocked for access', LockedDown: 'locked down', LockedOpen: 'held open', Blocked: 'blocked' } as Record<string, string>)[e.state ?? ''] ?? (e.state ?? '').toLowerCase()}`, tone: e.state === 'LockedDown' ? 'warning' : 'info' }
  if (t === 'Door/State/DoorWarning') return { text: 'Door open too long soon', tone: 'warning' }
  return { text: t.split('/').slice(-2).join(' '), tone: 'info' }
}

const THINGS: Record<string, string> = { cardholder: 'person', credential: 'card or PIN', console_token: 'PhotonConsole key', group: 'access group', guard: 'PhotonGuard connection',
  vox: 'PhotonVox connection', pass: 'visitor’s pass', holidays: 'holidays' }
const DID: Record<string, string> = { add: 'Added', change: 'Changed', remove: 'Removed', rename: 'Renamed', replace: 'Replaced', issue: 'Made', revoke: 'Revoked', connect: 'Made', disconnect: 'Removed',
  pause: 'Paused', resume: 'Resumed', claim: 'Added', suspend: 'Suspended', disable: 'Took out of service', enable: 'Put back in service' }
// Written when it was asked for: what the door did is in Events. So "asked a door to lock", never "locked a door".
const WHOLE: Record<string, string> = {
  'controller.disable': 'Took a controller out of service', 'controller.enable': 'Put a controller back in service',
  'cardholder.groups': 'Changed a person’s access groups', 'cardholder.import': 'Imported people', 'cardholder.import_check': 'Checked a list of people to import',
  'cardholder.keep': 'Kept a person’s cards working', 'cardholder.access_lost': 'A person lost their access to the app', 'credential.clash': 'Tried a PIN or card somebody else has',
  'credential.issue': 'Gave a person a card or PIN', 'door.commission': 'Signed off a door', 'door.commission_void': 'Took back a door’s sign-off', 'door.open_own': 'Asked a door to open, from My doors',
  'door.access': 'Asked a door to open, from the app', 'door.lock': 'Asked a door to lock, from the app', 'door.unlock': 'Asked a door to stay unlocked, from the app', 'events.export': 'Exported events',
  'intercom.rotate': 'Changed an intercom’s passwords', 'intercom.setup_view': 'Looked at an intercom’s setup values', 'site.lockdown': 'Started a lockdown', 'site.lockdown_add': 'Added doors to a lockdown',
  'site.lockdown_end': 'Ended a lockdown', 'door.lockdown_release': 'Asked for a door to be released from a lockdown',
  'door.lockdown_test_allow': 'Allowed a lockdown test at a door', 'door.lockdown_test': 'Started a lockdown test at a door', 'door.lockdown_test_end': 'Ended a lockdown test at a door',
  'door.lockdown_test_result': 'Recorded the result of a lockdown test at a door', 'site.publish': 'Published a site’s settings', 'site.template': 'Set up a site from a template',
}

/** An audit entry in words: "Changed a schedule", never "schedule.change". One we have no words for (a newer API) is still said, plainly. */
export function did(action: string): string {
  // A try that was refused must not read as if it had been done.
  if (action.endsWith('_refused')) { const what = did(action.slice(0, -'_refused'.length)); return `Refused: ${what[0].toLowerCase()}${what.slice(1)}` }
  if (WHOLE[action]) return WHOLE[action]
  const [thing, verb = ''] = action.split('.')
  const what = THINGS[thing] ?? thing.replace(/_/g, ' ')
  if (!DID[verb]) return `${what[0].toUpperCase()}${what.slice(1)}: ${verb.replace(/_/g, ' ')}`
  return `${DID[verb]} ${what === 'holidays' ? 'the holidays' : /^[aeiou]/.test(what) ? `an ${what}` : `a ${what}`}`
}
