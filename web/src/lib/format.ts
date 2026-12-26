/** "5 minutes ago", for a status line. */
export function ago(iso: string, now: number = Date.now()): string {
  const s = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000))
  if (s < 90) return 'just now'
  const m = Math.round(s / 60)
  if (m < 90) return `${m} minutes ago`
  const h = Math.round(m / 60)
  if (h < 36) return `${h} hours ago`
  return `${Math.round(h / 24)} days ago`
}

/** The day and time of a visit, where the doors are: "Thu, Dec 24, 9:00 AM EST". */
export function siteVisit(iso: string, zone: string | undefined): string {
  const how: Intl.DateTimeFormatOptions = { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' }
  try { return new Date(iso).toLocaleString('en-US', { ...how, timeZone: zone || undefined }) } catch { return new Date(iso).toLocaleString('en-US', how) }
}

/** A time where the doors are, not where the reader is: "Dec 22, 2:05 PM EST". An unknown time zone falls back to the browser's. */
export function siteTime(iso: string, zone: string | undefined, seconds = false): string {
  const how: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short', ...(seconds ? { second: '2-digit' } : {}) }
  try { return new Date(iso).toLocaleString('en-US', { ...how, timeZone: zone || undefined }) } catch { return new Date(iso).toLocaleString('en-US', how) }
}

/** The clock at the site for a moment, as a date or datetime-local input wants it: "2026-12-23T21:30". */
export function siteInput(at: number, zone: string | undefined): string {
  const f = (timeZone?: string) => new Intl.DateTimeFormat('en-CA', { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone })
  let parts: Intl.DateTimeFormatPart[]
  try { parts = f(zone || undefined).formatToParts(at) } catch { parts = f().formatToParts(at) }
  const p = (t: string) => parts.find((x) => x.type === t)!.value
  return `${p('year')}-${p('month')}-${p('day')}T${p('hour')}:${p('minute')}`
}

/** The moment at which the site's clock shows `value` ("2026-12-23T21:30"): what someone typed is always the site's time, wherever they type it. */
export function fromSiteInput(value: string, zone: string | undefined): Date {
  const want = Date.parse(`${value}Z`)
  let at = want
  // Twice: the first guess can land on the other side of a clock change.
  for (let i = 0; i < 2; i++) at += want - Date.parse(`${siteInput(at, zone)}Z`)
  return new Date(at)
}
