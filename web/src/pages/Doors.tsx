import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import type { Alert, Controller, Door, DoorCommissioning, Lockdown, LockdownDoor, Schedule, Site, SiteCommissioning, WhoCanOpen } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import { useTenant } from '../auth/TenantContext'
import { SitePicker, useSite, useSites } from '../components/sites'
import { ErrorText, Loading, Modal, PageHeader, StatusBadge } from '../components/ui'
import { ago, siteTime } from '../lib/format'
import { outcome } from '../lib/command'
import { useLoad } from '../lib/useLoad'
import { IntercomsSection } from './Intercoms'
import { LockdownDialog, LockdownPanel, unreleased } from '../components/Lockdown'
import { ControllerDialog } from '../components/ControllerDialog'
import { EmergencyOpen, MoreDoors, OneDoorDialog } from '../components/LockdownMore'
import { CommissionDialog, CommissioningBadge, HeldBackBanner, RecordDialog } from './Commissioning'

/** How a controller is doing, in a word: offline, refusing its settings, applying them, or fine. Never colour alone (DESIGN.md). */
export function controllerState(c: Controller, now = Date.now()): { tone: 'ok' | 'info' | 'warning' | 'error'; text: string } {
  if (c.state === 'disabled') return { tone: 'warning', text: 'Out of service' }
  if (c.state === 'retiring') return { tone: 'error', text: 'Going out of service: still opens doors for its cards' }
  // Refused a moment ago because of its clock: it is there, and "offline" would send someone to look for the wrong thing.
  if (c.clock && c.health.clock_refused_at && now - new Date(c.health.clock_refused_at).getTime() < 120_000) return { tone: 'error', text: 'Wrong clock' }
  if (!c.last_seen || now - new Date(c.last_seen).getTime() > 120_000) return { tone: 'error', text: c.last_seen ? `Offline since ${ago(c.last_seen, now)}` : 'Never connected' }
  if (c.clock?.severity === 'critical') return { tone: 'error', text: 'Wrong clock' }
  if (c.settings.error) return { tone: 'error', text: 'Settings refused' }
  if (c.clock) return { tone: 'warning', text: 'Wrong clock' }
  if (!c.settings.current) return { tone: 'info', text: c.settings.latest === 0 ? 'Not published yet' : 'Applying settings' }
  return { tone: 'ok', text: 'Online' }
}

/** How often the Doors page asks again while a lockdown, or a release, is under way. */
export const LOCKDOWN_PAGE_POLL_MS = 5_000

/** The site at a glance: its controllers, how each is doing, and the way to set the site up. */
export function OverviewPage() {
  const { api } = useAuth()
  const { current, can, path } = useTenant()
  const sites = useSites()
  const [site, pick] = useSite(sites.data)
  const controllers = useLoad(() => api.get<Controller[]>(`/tenants/${current!.id}/controllers`), [api, current?.id])
  const doors = useLoad(() => (site ? api.get<Door[]>(`/tenants/${current!.id}/sites/${site.id}/doors`) : Promise.resolve([])), [api, current?.id, site?.id])
  const [managing, setManaging] = useState<Controller | null>(null)
  const alerts = useLoad(() => api.get<Alert[]>(`/tenants/${current!.id}/alerts`), [api, current?.id])
  if (sites.error || controllers.error) return <ErrorText>{sites.error || controllers.error}</ErrorText>
  if (!sites.data || !controllers.data) return <Loading what="the overview" />
  const needs = (alerts.data ?? []).filter((a) => a.site_id === site?.id)
  const here = controllers.data.filter((c) => c.site_id === site?.id)
  const trouble = here.filter((c) => controllerState(c).tone === 'error').length
  return (
    <>
      <PageHeader title="Overview">
        <SitePicker sites={sites.data} site={site} onPick={pick} />
        {can('entry.config.manage') && site && <Link className="ph-btn" to={path(`/setup?site=${site.id}`)}>Set up this site</Link>}
      </PageHeader>
      <div className="ph-stat-grid">
        <div className={`ph-stat ph-edge ph-edge-${here.length ? 'ok' : 'info'}`}><b>{here.length}</b><span>Controllers</span></div>
        <div className="ph-stat ph-edge"><b>{doors.data?.length ?? '…'}</b><span>Doors</span></div>
        <div className={`ph-stat ph-edge ph-edge-${trouble ? 'error' : 'ok'}`}><b>{trouble}</b><span>Need attention</span></div>
      </div>
      <ErrorText>{alerts.error}</ErrorText>
      {managing && <ControllerDialog tenant={current!.id} controller={managing} others={here.filter((c) => c.id !== managing.id && c.state === 'claimed')}
        onClose={() => setManaging(null)} onChanged={controllers.reload} />}
      {needs.length > 0 && (
        <section aria-labelledby="needs-h" className="pe-section">
          <h2 id="needs-h">Needs someone</h2>
          <ul className="pe-plain">
            {needs.map((a) => (
              <li key={a.id} className="pe-item"><StatusBadge tone={a.severity === 'critical' ? 'error' : 'warning'}>{a.severity === 'critical' ? 'Critical' : 'Warning'}</StatusBadge>
                <span><strong>{a.title}</strong> <span className="ph-hint">since {siteTime(a.since, site?.timezone)}</span><br />{a.detail}</span></li>
            ))}
          </ul>
          <p className="ph-hint">The admins of this site are told by email.</p>
        </section>
      )}
      {here.length === 0 ? (
        <div className="ph-empty"><p>No controllers at {site?.name} yet.</p>
          {can('entry.config.manage') && site && <Link className="ph-btn" to={path(`/setup?site=${site.id}`)}>Set up {site.name}</Link>}</div>
      ) : (
        <div className="ph-table-wrap">
          <table className="ph-table pe-table">
            <thead><tr><th>Controller</th><th>State</th><th>Doors</th><th>Settings</th></tr></thead>
            <tbody>
              {here.map((c) => {
                const st = controllerState(c)
                return (
                  <tr key={c.id} className={`ph-edge ph-edge-${st.tone}`}>
                    <td className="pe-who" data-label="Controller">{can('entry.controller.manage') ? <button className="ph-link-button" onClick={() => setManaging(c)}>{c.name || c.device.model}</button> : <strong>{c.name || c.device.model}</strong>}{c.simulated && <> <StatusBadge tone="info">Simulated</StatusBadge></>}<br /><span className="ph-hint">{c.device.model} {c.device.serial}</span></td>
                    <td data-label="State"><StatusBadge tone={st.tone}>{st.text}</StatusBadge></td>
                    <td data-label="Doors">{c.inventory?.doors.length ?? 0}</td>
                    <td data-label="Settings">{c.settings.latest ? `version ${c.settings.applied} of ${c.settings.latest}` : 'none yet'}{[c.settings.error, c.clock?.text, c.warning].filter(Boolean).map((x) => <span key={x} className="ph-error"><br />{x}</span>)}</td>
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

/** The site's doors: who may open them is on Access; here, opening one remotely and locking the site down. */
export function DoorsPage() {
  const { api } = useAuth()
  const { current, can, path } = useTenant()
  const t = current!.id
  const sites = useSites()
  const [site, pick] = useSite(sites.data)
  const doors = useLoad(() => (site ? api.get<Door[]>(`/tenants/${t}/sites/${site.id}/doors`) : Promise.resolve([])), [api, t, site?.id])
  const schedules = useLoad(() => (site ? api.get<Schedule[]>(`/tenants/${t}/sites/${site.id}/schedules`) : Promise.resolve([])), [api, t, site?.id])
  const lockdowns = useLoad(() => (site ? api.get<Lockdown[]>(`/tenants/${t}/sites/${site.id}/lockdowns`) : Promise.resolve([])), [api, t, site?.id])
  const commissioning = useLoad(() => (site ? api.get<SiteCommissioning>(`/tenants/${t}/sites/${site.id}/commissioning`) : Promise.resolve(null)), [api, t, site?.id])
  const [dialog, setDialog] = useState<'start' | 'end' | null>(null)
  const [opened, setOpened] = useState<{ d: DoorCommissioning; sign: boolean } | null>(null)
  const [whoOf, setWhoOf] = useState<Door | null>(null)
  const [one, setOne] = useState<{ d: LockdownDoor; back: boolean } | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const underWay = (lockdowns.data ?? []).some((l) => l.active || l.releasing)
  const again = lockdowns.reload
  useEffect(() => {
    if (!underWay) return
    const timer = setInterval(() => void again(), LOCKDOWN_PAGE_POLL_MS)
    return () => clearInterval(timer)
  }, [underWay, again])
  if (sites.error || doors.error) return <ErrorText>{sites.error || doors.error}</ErrorText>
  if (!sites.data || !doors.data) return <Loading what="doors" />
  const unlocking = (d: Door) => schedules.data?.find((s) => s.id === d.unlock_schedule_id)?.name
  const active = lockdowns.data?.find((l) => l.active) ?? null
  // The controller ignores remote opens on a locked-down door: no button that would seem to work.
  const lockedDown = new Map((active?.doors ?? []).map((d) => [d.door_id, d]))
  const stuck = new Set((lockdowns.data ?? []).filter((l) => l.active || l.releasing).flatMap((l) => unreleased(l).map((d) => d.door_id)))
  const open = async (d: Door, override = false) => {
    setError(null)
    setNote(`${d.name}: asking its controller to open…`)
    try {
      const { id } = await api.post<{ id: string }>(`/tenants/${t}/doors/${d.id}/action`, { action: 'access', ...(override ? { override_lockdown: true } : {}) })
      const r = await outcome(api, `/tenants/${t}/commands/${id}`)
      setNote(r.ok ? `${d.name}: open for ${d.access_time_s} seconds.` : null)
      if (!r.ok) setError(`${d.name} did not open: ${r.why || 'its controller refused'}.`)
    } catch (e) { setNote(null); setError(e instanceof Error ? e.message : String(e)) }
  }
  return (
    <>
      <PageHeader title="Doors">
        <SitePicker sites={sites.data} site={site} onPick={pick} />
        {can('entry.lockdown') && site && doors.data.length > 0 && !active && (
          <button className="ph-btn ph-btn-danger" onClick={() => setDialog('start')}>Lock down</button>
        )}
      </PageHeader>
      {note && <p className="ph-banner ph-banner-info" role="status">{note}</p>}
      <ErrorText>{error}</ErrorText>
      {commissioning.data && <HeldBackBanner doors={commissioning.data.doors} />}
      {active && <LockdownPanel lockdown={active} canEnd={can('entry.lockdown')} onEnd={() => setDialog('end')} onDoor={(d, back) => setOne({ d, back })} />}
      {one && site && <OneDoorDialog base={`/tenants/${t}/sites/${site.id}`} door={one.d} back={one.back} onClose={() => setOne(null)} onDone={lockdowns.reload} />}
      {active && site && can('entry.lockdown') && <MoreDoors base={`/tenants/${t}/sites/${site.id}`} siteName={site.name} lockdown={active} doors={doors.data} onDone={lockdowns.reload} />}
      {opened && site && commissioning.data && (opened.sign
        ? <CommissionDialog base={`/tenants/${t}/sites/${site.id}`} d={opened.d} choices={commissioning.data} onClose={() => setOpened(null)}
            onSaved={async (settings) => {
              await commissioning.reload()
              setNote(settings === 'updated' ? `${opened.d.door} is in service: its real settings are on their way to the controller.`
                : settings === 'not_published' ? `${opened.d.door} is signed off; its real settings go out with the site's first publish.`
                  : `${opened.d.door} is signed off, but its controller's settings could not be updated: publish the site to see why.`)
            }} />
        : <RecordDialog base={`/tenants/${t}/sites/${site.id}`} d={opened.d} choices={commissioning.data} canVoid={can('entry.config.manage')}
            onClose={() => setOpened(null)} onChanged={commissioning.reload} />)}
      {whoOf && site && <WhoDialog base={`/tenants/${t}/sites/${site.id}`} site={site} door={whoOf} onClose={() => setWhoOf(null)} />}
      {dialog && site && <LockdownDialog base={`/tenants/${t}/sites/${site.id}`} siteName={site.name} doors={doors.data} ending={dialog === 'end'}
        onClose={() => setDialog(null)} onDone={lockdowns.reload} />}
      {doors.data.length === 0 ? (
        <div className="ph-empty"><p>No doors at {site?.name} yet.</p>{can('entry.config.manage') && site && <Link className="ph-btn" to={path(`/setup?site=${site.id}`)}>Set up {site.name}</Link>}</div>
      ) : (
        <div className="ph-table-wrap">
          <table className="ph-table pe-table">
            <thead><tr><th>Door</th><th>Unlocked by schedule</th><th>Timing</th><th>Commissioning</th><th></th></tr></thead>
            <tbody>
              {doors.data.map((d) => (
                <tr key={d.id}>
                  <td className="pe-who" data-label="Door"><strong>{d.name}</strong>
                    {d.pin_problem && <details className="pe-note"><summary><StatusBadge tone="warning">Some PINs do not work here</StatusBadge></summary><span className="ph-hint">{d.pin_problem}.</span></details>}</td>
                  <td data-label="Schedule">{unlocking(d)
                    ? (commissioning.data?.doors.find((x) => x.door_id === d.id)?.in_service === false
                      ? <>{unlocking(d)} <span className="ph-hint">(once commissioned)</span></> : unlocking(d))
                    : <span className="ph-hint">No: locked unless someone has access</span>}</td>
                  <td data-label="Timing">{d.access_time_s} s to open; alarm after {d.open_too_long_s} s</td>
                  <td data-label="Commissioning">{(() => {
                    const c = commissioning.data?.doors.find((x) => x.door_id === d.id)
                    if (!c) return null
                    const sign = !c.in_service && can('entry.config.manage')
                    return (
                      <button className="ph-btn ph-btn-ghost ph-btn-sm pe-badge-btn" aria-label={`${d.name}: ${sign ? 'commission' : 'commissioning record'}`}
                        onClick={() => setOpened({ d: c, sign })}><CommissioningBadge d={c} /></button>
                    )
                  })()}</td>
                  <td data-label="">{can('entry.cardholders.view') && <button className="ph-btn ph-btn-ghost ph-btn-sm" onClick={() => setWhoOf(d)}>Who can open it</button>}{' '}{lockedDown.has(d.id) ? (active?.skipped !== undefined && can('entry.emergency.open') ? <EmergencyOpen door={d} onConfirm={() => open(d, true)} />
                    : <span className="ph-hint">{lockedDown.get(d.id)!.state === 'done' ? 'Locked down' : 'In the lockdown, not confirmed'}</span>) : stuck.has(d.id) ? <span className="ph-hint">Its release is not confirmed: it may still be locked down</span> : can('entry.door.unlock') && (
                    <button className="ph-btn ph-btn-secondary ph-btn-sm" onClick={() => void open(d)}>
                      Open now
                    </button>
                  )}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {can('entry.config.manage') && site && doors.data.length > 0 && <IntercomsSection base={`/tenants/${t}/sites/${site.id}`} doors={doors.data} />}
    </>
  )
}

/** Who can open the door at this moment, from what its controller was sent (audit ENT-16). */
function WhoDialog({ base, site, door, onClose }: { base: string; site: Site; door: Door; onClose: () => void }) {
  const { api } = useAuth()
  const who = useLoad(() => api.get<WhoCanOpen>(`${base}/doors/${door.id}/who`), [api, base, door.id])
  const w = who.data
  return (
    <Modal title={`Who can open ${door.name} now`} onClose={onClose} wide>
      <ErrorText>{who.error}</ErrorText>
      {!w ? !who.error && <Loading what="the list" /> : (
        <>
          <p className="ph-hint">At {siteTime(w.at, site.timezone)}, by card or PIN. {w.people.length} {w.people.length === 1 ? 'person' : 'people'}. Whoever may open doors from this app is not listed.</p>
          {w.unlocked && <p className="ph-banner ph-banner-warning" role="status">Its schedule holds this door unlocked now: anybody can open it.</p>}
          {w.locked_down && <p className="ph-banner ph-banner-error" role="status">This door is locked down: no card or PIN opens it until the lockdown ends.</p>}
          {w.behind && <p className="ph-banner ph-banner-warning" role="status">Its controller has not taken the newest settings yet: somebody who is not listed may still get in.</p>}
          {w.people.length > 0 && (
            <div className="ph-table-wrap"><table className="ph-table pe-table">
              <thead><tr><th>Name</th><th>Through</th><th>With</th></tr></thead>
              <tbody>{w.people.map((p) => (
                <tr key={p.id}><td className="pe-who" data-label="Name">{p.name}</td><td data-label="Through">{p.groups.join(', ')}</td>
                  <td data-label="With">{[p.cards ? `${p.cards} card${p.cards === 1 ? '' : 's'}` : '', p.pins ? 'PIN' : ''].filter(Boolean).join(', ')}</td></tr>
              ))}</tbody>
            </table></div>
          )}
        </>
      )}
      <div className="ph-modal-footer"><button className="ph-btn" onClick={onClose}>Close</button></div>
    </Modal>
  )
}
