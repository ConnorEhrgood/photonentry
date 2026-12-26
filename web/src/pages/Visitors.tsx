import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import logo from '../assets/photon-logo.png'
import type { PassPage, Site, VisitorPass } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import { useTenant } from '../auth/TenantContext'
import { NoSites, SitePicker, useSite, useSites } from '../components/sites'
import { ConfirmButton, ErrorText, LoadFailed, Loading, Modal, PageHeader, StatusBadge } from '../components/ui'
import { fromSiteInput, siteInput, siteVisit } from '../lib/format'
import { useLoad } from '../lib/useLoad'

const STATE: Record<VisitorPass['state'], { tone: 'ok' | 'info' | 'warning' | 'error'; text: string }> = {
  active: { tone: 'ok', text: 'Active' }, upcoming: { tone: 'info', text: 'Upcoming' }, over: { tone: 'info', text: 'Over' }, revoked: { tone: 'error', text: 'Revoked' },
}

/** Visitors' passes at a site: the front desk issues one (a PIN, and a link for the visitor), and revokes it. */
export function VisitorsPage() {
  const { api } = useAuth()
  const { current } = useTenant()
  const t = current!.id
  const sites = useSites()
  const [site, pick] = useSite(sites.data)
  const base = site ? `/tenants/${t}/sites/${site.id}` : ''
  const list = useLoad(() => (site ? api.get<VisitorPass[]>(`${base}/passes`) : Promise.resolve([])), [api, base])
  const [making, setMaking] = useState(false)
  const [made, setMade] = useState<VisitorPass | null>(null)
  const [error, setError] = useState<string | null>(null)
  const when = (iso: string) => siteVisit(iso, site?.timezone)      // the doors' own time, also when the front desk is elsewhere
  if (sites.error || list.error) return <LoadFailed title="Visitors" error={(sites.error || list.error)!} retry={() => { void sites.reload(); void list.reload() }} />
  if (!sites.data || !list.data) return <Loading what="visitors' passes" />
  if (sites.data.length === 0) return <NoSites title="Visitors" />
  return (
    <>
      <PageHeader title="Visitors">
        <SitePicker sites={sites.data} site={site} onPick={pick} />
        {site && <button className="ph-btn" onClick={() => setMaking(true)}>Make a pass</button>}
      </PageHeader>
      <p className="ph-hint">A pass lets a visitor in with a PIN through the doors of one group, for the hours you choose (at most 31 days). The visitor gets a link
        to their pass. Revoke it and it stops working within seconds, but at a door whose controller is offline only when that is back.</p>
      <ErrorText>{error}</ErrorText>
      {list.data.length === 0 ? <div className="ph-empty"><p>No passes at {site?.name} yet.</p></div> : (
        <div className="ph-table-wrap">
          <table className="ph-table pe-table">
            <thead><tr><th>Visitor</th><th>When</th><th>Doors</th><th>State</th><th><span className="ph-sr-only">Actions</span></th></tr></thead>
            <tbody>
              {list.data.map((p) => (
                <tr key={p.id}>
                  <td className="pe-who" data-label="Visitor"><strong>{p.visitor_name}</strong><span className="ph-hint"> by {p.host}</span></td>
                  <td data-label="When">{when(p.valid_from)} to {when(p.valid_to)}</td>
                  <td data-label="Doors">{p.group}</td>
                  <td data-label="State"><StatusBadge tone={STATE[p.state].tone}>{STATE[p.state].text}</StatusBadge>
                    {(p.may_still_open?.length ?? 0) > 0 && <><br /><strong className="ph-error">May still open {p.may_still_open!.join(', ')}</strong><span className="ph-hint">: the controller there has not taken the change yet.</span></>}</td>
                  <td data-label="">{(p.state === 'active' || p.state === 'upcoming') && (
                    <ConfirmButton small label="Revoke" confirm="Revoke this pass now?" onConfirm={async () => {
                      setError(null)
                      try {
                        const r = await api.post<{ doors?: string }>(`${base}/passes/${p.id}/revoke`)
                        // Revoked all the same; the site's doors get it as soon as they can take new settings (retried every few seconds).
                        if (r?.doors === 'waiting') setError('Revoked, but not at the doors yet: the site cannot take new settings right now. It is retried every few seconds.')
                        await list.reload()
                      } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
                    }} />
                  )}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {making && site && <PassDialog base={base} site={site} onClose={() => setMaking(false)} onMade={async (p) => { setMade(p); await list.reload() }} />}
      {made && (
        <Modal title={`Pass for ${made.visitor_name}`} onClose={() => setMade(null)}>
          <p>{made.emailed ? `It was emailed to ${made.visitor_email}.` : 'Give the visitor this link (or read them the PIN).'}</p>
          <dl className="pe-setup">
            {made.qr && <><dt>QR code</dt><dd><img className="pe-qr pe-qr-sm" src={made.qr} alt={`QR code for ${made.visitor_name}'s pass`} /></dd></>}
            <dt>PIN</dt><dd><code className="pe-code pe-secret pe-pin">{made.pin}</code> <span className="ph-hint">then #</span></dd>
            <dt>Link</dt><dd><code className="pe-code pe-secret">{made.link}</code></dd>
            <dt>When</dt><dd>{when(made.valid_from)} to {when(made.valid_to)}, {made.group}</dd>
          </dl>
          <div className="ph-modal-footer"><button className="ph-btn" onClick={() => setMade(null)}>Done</button></div>
        </Modal>
      )}
    </>
  )
}

function PassDialog({ base, site, onClose, onMade }: { base: string; site: Site; onClose: () => void; onMade: (p: VisitorPass) => Promise<void> }) {
  const { api } = useAuth()
  const { can, path } = useTenant()
  const groups = useLoad(() => api.get<{ id: string; name: string }[]>(`${base}/visitor-groups`), [api, base])
  const [f, setF] = useState({ visitor_name: '', visitor_email: '', group_id: '', valid_from: siteInput(Date.now(), site.timezone), valid_to: siteInput(Date.now() + 8 * 3_600_000, site.timezone) })
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value })
  const group = f.group_id || groups.data?.[0]?.id || ''
  const save = async () => {
    setError(null)
    setBusy(true)
    try {
      const p = await api.post<VisitorPass>(`${base}/passes`, { visitor_name: f.visitor_name.trim(), visitor_email: f.visitor_email.trim() || null, group_id: group,
        valid_from: fromSiteInput(f.valid_from, site.timezone).toISOString(), valid_to: fromSiteInput(f.valid_to, site.timezone).toISOString() })
      await onMade(p)
      onClose()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }
  return (
    <Modal title={`A pass for ${site.name}`} onClose={onClose}>
      {groups.data && groups.data.length === 0 ? <p>No access group at {site.name} is open to visitors yet. {can('entry.config.manage')
          ? <>On <Link to={path(`/access?site=${site.id}`)}>Access</Link>, change the group visitors should use (or add one with only the front door) and tick “Visitors’ passes may use this group”. Then come back here.</>
          : 'Ask an admin of your organization to open one: they do it on the Access page.'}</p> : (
        <>
          <div className="ph-field"><label htmlFor="pass-name">Visitor’s name</label><input id="pass-name" className="ph-input" value={f.visitor_name} onChange={set('visitor_name')} /></div>
          <div className="ph-field"><label htmlFor="pass-email">Their email (optional)</label><input id="pass-email" type="email" className="ph-input" value={f.visitor_email} onChange={set('visitor_email')} />
            <span className="ph-hint">They get the link to their pass.</span></div>
          <div className="ph-field"><label htmlFor="pass-group">Doors</label>
            <select id="pass-group" className="ph-input" value={group} onChange={set('group_id')}>{(groups.data ?? []).map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}</select></div>
          <div className="pe-row">
            <div className="ph-field"><label htmlFor="pass-from">From</label><input id="pass-from" type="datetime-local" className="ph-input" value={f.valid_from} onChange={set('valid_from')} /></div>
            <div className="ph-field"><label htmlFor="pass-to">Until</label><input id="pass-to" type="datetime-local" className="ph-input" value={f.valid_to} onChange={set('valid_to')} /></div>
          </div>
          <p className="ph-hint">These are the times at {site.name}{site.timezone ? ` (${site.timezone.replace(/_/g, ' ')})` : ''}.</p>
        </>
      )}
      <ErrorText>{error}</ErrorText>
      <div className="ph-modal-footer">
        <button className="ph-btn" disabled={!f.visitor_name.trim() || !group || !f.valid_from || !f.valid_to || busy} onClick={() => void save()}>Make the pass</button>
        <button className="ph-btn ph-btn-ghost" onClick={onClose}>Cancel</button>
      </div>
    </Modal>
  )
}

/** The visitor's own page (no sign-in): where, when, and the PIN while the pass is good. */
export function PassPageRoute() {
  const { token = '' } = useParams()
  const { api } = useAuth()                 // with no session the client sends no token: the link's token is the secret
  const [page, setPage] = useState<PassPage | null>(null)
  const [missing, setMissing] = useState(false)
  useEffect(() => {
    let live = true
    api.get<PassPage>(`/passes/v1/${encodeURIComponent(token)}`)
      .then((p) => { if (live) setPage(p) })
      .catch(() => { if (live) setMissing(true) })
    return () => { live = false }
  }, [api, token])
  const tz = page?.timezone
  const at = (iso: string) => new Date(iso).toLocaleString(undefined, { weekday: 'long', month: 'long', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZone: tz })
  return (
    <div className="ph-auth">
      <div className="ph-card pe-pass">
        <img className="ph-auth-logo" src={logo} alt="Photon" />
        {missing ? <><h1>No such pass</h1><p>Check the link, or ask the person who invited you.</p></>
          : !page ? <p role="status">Loading your pass…</p> : (
            <>
              <h1>{page.visitor_name}</h1>
              <p><strong>{page.site}</strong>{page.address ? <><br />{page.address}</> : null}</p>
              <p>{at(page.valid_from)} to {at(page.valid_to)}<br /><span className="ph-hint">Invited by {page.host}</span></p>
              {page.pin ? (
                <>
                  {page.qr && (
                    <>
                      <p className="ph-hint">Show this to the intercom’s camera</p>
                      <img className="pe-qr" src={page.qr} alt="Your pass's QR code" />
                    </>
                  )}
                  <p className="ph-hint">{page.qr ? 'or, at the door’s keypad, enter' : 'At the door’s keypad, enter'}</p>
                  <p className="pe-pass-pin" aria-label="Your PIN">{page.pin}</p>
                  <p className="ph-hint">Then press #.</p>
                  {page.state === 'upcoming' && <p className="ph-hint">It works from the time above.</p>}
                </>
              ) : <p className="ph-banner ph-banner-warning" role="status">{page.state === 'revoked' ? 'This pass was revoked.' : 'This pass is over.'}</p>}
            </>
          )}
      </div>
    </div>
  )
}
