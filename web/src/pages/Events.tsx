import { useState } from 'react'
import type { Door, DoorEvent, Site } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import { useTenant } from '../auth/TenantContext'
import { NoSites, SitePicker, useSite, useSites } from '../components/sites'
import { ErrorText, LoadFailed, Loading, Modal, PageHeader, StatusBadge } from '../components/ui'
import { siteInput, siteTime } from '../lib/format'
import { useLoad } from '../lib/useLoad'
import { describe } from '../lib/words'

/** What happened at the site's doors, newest first. The door-mode bookkeeping (locked, unlocked) is left out unless asked for. */
export function EventsPage() {
  const { api } = useAuth()
  const { current } = useTenant()
  const sites = useSites()
  const [site, pick] = useSite(sites.data)
  const events = useLoad(() => (site ? api.get<DoorEvent[]>(`/tenants/${current!.id}/sites/${site.id}/events?limit=200`) : Promise.resolve([])), [api, current?.id, site?.id])
  const [exporting, setExporting] = useState(false)
  if (sites.error || events.error) return <LoadFailed title="Events" error={(sites.error || events.error)!} retry={() => { void sites.reload(); void events.reload() }} />
  if (!sites.data || !events.data) return <Loading what="events" />
  if (sites.data.length === 0) return <NoSites title="Events" />
  const shown = events.data.filter((e) => !['Door/State/DoorMode', 'Door/State/DoorPhysicalState', 'IdPoint/Activity'].includes(e.topic))
  return (
    <>
      <PageHeader title="Events">
        <SitePicker sites={sites.data} site={site} onPick={pick} />
        {site && <button className="ph-btn ph-btn-secondary" onClick={() => setExporting(true)}>Export</button>}
        <button className="ph-btn ph-btn-secondary" onClick={() => void events.reload()}>Refresh</button>
      </PageHeader>
      {shown.length > 0 && site && <p className="ph-hint">Times are the site’s ({site.timezone.replace(/_/g, ' ')}). Names are the ones people had then. These are the newest; export a period for all of it.</p>}
      {exporting && site && <ExportDialog base={`/tenants/${current!.id}/sites/${site.id}`} site={site} onClose={() => setExporting(false)} />}
      {shown.length === 0 ? <div className="ph-empty"><p>Nothing has happened at {site?.name}’s doors yet.</p><p className="ph-hint">Every card, PIN, exit button and door alarm shows up here once this site’s doors are set up.</p></div> : (
        <div className="ph-table-wrap">
          <table className="ph-table pe-table">
            <thead><tr><th>When</th><th>What</th><th>Door</th><th>Who</th></tr></thead>
            <tbody>
              {shown.map((e) => {
                const d = describe(e)
                return (
                  <tr key={`${e.controller_id}-${e.seq}`} className={`ph-edge ph-edge-${d.tone}`}>
                    <td className="pe-who" data-label="When">{siteTime(e.occurred_at, site?.timezone, true)}</td>
                    <td data-label="What"><StatusBadge tone={d.tone}>{d.text}</StatusBadge></td>
                    <td data-label="Door">{e.door ?? <span className="ph-hint">Unknown door</span>}</td>
                    <td data-label="Who">{e.cardholder ?? (e.answered_by ? `Answered by ${e.answered_by}` : '')}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </>
  )
}

/** A period of the event log as a spreadsheet, for an investigation or an insurer (audit ENT-16). Exporting is recorded in the audit log. */
function ExportDialog({ base, site, onClose }: { base: string; site: Site; onClose: () => void }) {
  const { api } = useAuth()
  const today = siteInput(Date.now(), site.timezone).slice(0, 10)      // the site's day: in the evening the UTC one is already tomorrow
  const [from, setFrom] = useState(today)
  const [to, setTo] = useState(today)
  const [door, setDoor] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const doors = useLoad(() => api.get<Door[]>(`${base}/doors`), [api, base])
  const go = async () => {
    setError(null)
    setBusy(true)
    try {
      const url = await api.blobUrl(`${base}/events.csv?from=${from}&to=${to}${door ? `&door_id=${door}` : ''}`)
      const a = document.createElement('a')
      a.href = url
      a.download = `${site.slug || 'site'}-events-${from}-to-${to}.csv`
      a.click()
      setTimeout(() => URL.revokeObjectURL(url), 60_000)
      onClose()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }
  return (
    <Modal title={`Export events of ${site.name}`} onClose={onClose}>
      <p className="ph-hint">Every event the site’s controllers sent, oldest first, with each one’s number at its controller: a missing number shows. Whole days in the site’s time.</p>
      <div className="pe-row">
        <div className="ph-field"><label htmlFor="ex-from">From</label><input id="ex-from" type="date" className="ph-input" value={from} onChange={(e) => setFrom(e.target.value)} /></div>
        <div className="ph-field"><label htmlFor="ex-to">To</label><input id="ex-to" type="date" className="ph-input" value={to} onChange={(e) => setTo(e.target.value)} /></div>
      </div>
      <div className="ph-field"><label htmlFor="ex-door">Door</label>
        <select id="ex-door" className="ph-input" value={door} onChange={(e) => setDoor(e.target.value)}><option value="">Every door</option>
          {(doors.data ?? []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}</select></div>
      <ErrorText>{error}</ErrorText>
      <div className="ph-modal-footer">
        <button className="ph-btn" disabled={!from || !to || busy} onClick={() => void go()}>Export</button>
        <button className="ph-btn ph-btn-ghost" onClick={onClose}>Cancel</button>
      </div>
    </Modal>
  )
}
