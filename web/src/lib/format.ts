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

/** A time where the doors are, not where the reader is: "Dec 22, 2:05 PM EST". An unknown time zone falls back to the browser's. */
export function siteTime(iso: string, zone: string | undefined, seconds = false): string {
  const how: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short', ...(seconds ? { second: '2-digit' } : {}) }
  try { return new Date(iso).toLocaleString('en-US', { ...how, timeZone: zone || undefined }) } catch { return new Date(iso).toLocaleString('en-US', how) }
}
