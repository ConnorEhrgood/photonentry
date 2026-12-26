import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import type { Door, Lockdown, LockdownDoor } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import { useTenant } from '../auth/TenantContext'
import { ago } from '../lib/format'
import { useLoad } from '../lib/useLoad'
import { ErrorText, Modal, StatusBadge } from './ui'

/** How often the banner checks for lockdowns: it is a safety notice, so it must not wait for the next page. */
export const LOCKDOWN_POLL_MS = 15_000

interface Said { tone: 'ok' | 'info' | 'warning' | 'error'; text: string; more?: string }
const STATE: Record<string, Said> = {
  done: { tone: 'ok', text: 'Confirmed' }, sent: { tone: 'info', text: 'Waiting for the controller' },
  failed: { tone: 'error', text: 'The controller refused; trying again' }, expired: { tone: 'error', text: 'Not confirmed in time; trying again' },
  not_sent: { tone: 'error', text: 'Controller out of service' }, left: { tone: 'error', text: 'Not locked down any more' },
}
const RELEASE: Record<string, Said> = {
  done: { tone: 'ok', text: 'Released' }, sent: { tone: 'info', text: 'Release on its way' }, not_sent: { tone: 'error', text: 'Controller out of service' },
  failed: { tone: 'error', text: 'The controller refused the release; trying again' }, expired: { tone: 'error', text: 'Release not confirmed in time; trying again' },
}

/** How a door of the lockdown is, as far as anybody can know: a controller that is away said what it said before it went. */
export function lockedDoor(d: LockdownDoor): Said {
  if (!d.offline_since) return STATE[d.state] ?? { tone: 'info', text: d.state }
  const gone = `Its controller went offline ${ago(d.offline_since)}`
  if (d.state === 'done') return { tone: 'warning', text: 'Confirmed, then offline', more: `${gone}: nobody knows how the door is now.` }
  if (d.state === 'left') return { ...STATE.left, more: `${gone}.` }
  return { tone: 'error', text: 'Not confirmed: treat it as open', more: `${gone}. The lockdown is sent when it is back.` }
}

/** The same for a door that was taken out: until its controller confirms, it is as locked down as before. */
export function releasedDoor(d: NonNullable<Lockdown['released']>[number]): Said {
  if (d.state === 'done' || !d.offline_since) return RELEASE[d.state] ?? { tone: 'info', text: d.state }
  return { tone: 'error', text: d.was_locked_down ? 'STILL LOCKED DOWN' : 'Release not confirmed', more: `Its controller went offline ${ago(d.offline_since)}. The release is sent when it is back.` }
}

/** The organization's sites that are locked down now, checked again every few seconds. `old`: the last look failed, so they may not be any more. */
export function useActiveLockdowns(): { list: Lockdown[]; old: boolean } {
  const { api } = useAuth()
  const { current, can } = useTenant()
  const allowed = !!current && can('entry.view')
  const found = useLoad(() => (allowed ? api.get<Lockdown[]>(`/tenants/${current!.id}/lockdowns/active`) : Promise.resolve([])), [api, current?.id, allowed])
  const { reload } = found
  useEffect(() => {
    if (!allowed) return
    const t = setInterval(() => void reload(), LOCKDOWN_POLL_MS)
    return () => clearInterval(t)
  }, [allowed, reload])
  return { list: found.data ?? [], old: !!found.error }
}

/** What a lockdown does not cover (yet), in words for the banner: a door that is not locked down must never look as if it were. */
function openStill(l: Lockdown): string {
  const doors = (n: number) => `${n} door${n === 1 ? '' : 's'}`
  const gone = l.doors.filter((d) => d.state === 'left').length, left = (l.skipped?.length ?? 0) + gone
  const waiting = l.doors.filter((d) => d.state !== 'done' && d.state !== 'left').length
  const away = l.doors.filter((d) => d.state === 'done' && d.offline_since).length
  const out = l.released ?? [], stuck = out.filter((d) => d.state !== 'done')
  return [left > 0 && `${doors(left)} NOT locked down`, waiting > 0 && `${doors(waiting)} not confirmed yet`,
    away > 0 && `${doors(away)} confirmed by a controller that is offline now`,
    out.length > stuck.length && `${doors(out.length - stuck.length)} released`,
    stuck.length > 0 && `${stuck.map((d) => d.door).join(', ')}: release not confirmed yet`].filter(Boolean).join(', ')
}

/** Every door of it was released, one by one, and nobody ended it. */
const noDoor = (l: Lockdown) => l.doors.length === 0 && (l.released ?? []).length > 0

/** The doors that have not confirmed that they are released: of a lockdown that ended, or taken out of one that is on. */
export const unreleased = (l: Lockdown) => [...(l.active ? [] : l.doors), ...(l.released ?? [])].filter((d) => d.state !== 'done' && d.door !== '(removed)')

/** On every page while a site is locked down: where, why, since when, and by whom. */
export function LockdownBanner({ lockdowns, old = false }: { lockdowns: Lockdown[]; old?: boolean }) {
  const { path } = useTenant()
  return (
    <div className="ph-banner ph-banner-error pe-lockdown-banner" role="alert">
      {old && <p><strong>This may be out of date: we can’t check the lockdown right now.</strong> Don’t rely on it that these doors are still locked down. We keep trying.</p>}
      {lockdowns.map((l) => l.releasing ? (
        <p key={l.id}>
          <strong>{l.site}: the lockdown ended, but {unreleased(l).length} door(s) have not confirmed the release yet</strong>.
          {' '}It is sent again until they do. <Link to={path(`/doors?site=${l.site_id}`)}>See the doors</Link>
        </p>
      ) : (
        <p key={l.id}>
          <strong>{noDoor(l) ? `The lockdown at ${l.site} is on, but no door is in it any more` : `${l.site} is locked down`}</strong>
          {l.whole_site || noDoor(l) ? '' : ` (${l.doors.length} door${l.doors.length === 1 ? '' : 's'})`}
          {openStill(l) && <strong>, {openStill(l)}</strong>}: {l.reason}.
          {' '}Since {ago(l.started_at)}, by {l.started_by}. <Link to={path(`/doors?site=${l.site_id}`)}>See the doors</Link>
        </p>
      ))}
    </div>
  )
}

const State = ({ s }: { s: Said }) => <span><StatusBadge tone={s.tone}>{s.text}</StatusBadge>{s.more && <span className="ph-hint"> {s.more}</span>}</span>

/** The site's lockdown on the Doors page: each door's state, and the way to end it. */
export function LockdownPanel({ lockdown, canEnd, onEnd, onDoor }: { lockdown: Lockdown; canEnd: boolean; onEnd: () => void; onDoor: (d: LockdownDoor, back: boolean) => void }) {
  const out = lockdown.released ?? []
  // `released` is in the answer of an API that can release one door.
  const one = canEnd && lockdown.released !== undefined
  return (
    <section className="ph-card pe-lockdown" aria-labelledby="lockdown-h">
      <h2 id="lockdown-h">Locked down <StatusBadge tone="error">{lockdown.whole_site && !lockdown.skipped?.length && out.length === 0 ? 'Whole site' : noDoor(lockdown) ? 'No door any more' : 'Some doors'}</StatusBadge></h2>
      <p>{lockdown.reason}. Started {ago(lockdown.started_at)} by {lockdown.started_by}. Credentials, schedules and remote unlocks are ignored
        at these doors until it ends.</p>
      {(lockdown.skipped ?? []).length > 0 && (
        <div className="ph-banner ph-banner-error" role="alert">
          <strong>Not locked down.</strong> Send someone if these doors must be closed:
          <ul className="pe-plain">{lockdown.skipped!.map((s) => <li key={s.door_id}>{s.door}: {s.detail}.</li>)}</ul>
        </div>
      )}
      <ul className="pe-plain">
        {lockdown.doors.map((d) => (
          <li key={d.door_id} className="pe-item"><span>{d.door}</span>
            <State s={lockedDoor(d)} />
            {one && <button className="ph-btn ph-btn-ghost ph-btn-sm" onClick={() => onDoor(d, d.state === 'left')}>{d.state === 'left' ? `Lock down ${d.door} again` : `Release ${d.door}`}</button>}</li>
        ))}
      </ul>
      {out.length > 0 && (
        <>
          <h3>Released from this lockdown</h3>
          <ul className="pe-plain">
            {out.map((d) => (
              <li key={d.door_id} className="pe-item"><span>{d.door} <span className="ph-hint">by {d.by}, {ago(d.at)}: {d.reason}</span></span>
                <State s={releasedDoor(d)} />
                {one && <button className="ph-btn ph-btn-ghost ph-btn-sm" onClick={() => onDoor(d, true)}>Lock down {d.door} again</button>}</li>
            ))}
          </ul>
          {out.some((d) => d.state !== 'done') && <p className="ph-hint">Until a door confirms its release, no card and no app opens it. If somebody is waiting there, send someone with the key.</p>}
        </>
      )}
      {canEnd && <div className="ph-actions"><button className="ph-btn" onClick={onEnd}>End the lockdown</button></div>}
    </section>
  )
}

/** Start a lockdown (the whole site, or some doors) or end one: both need a reason, kept in the audit log. */
export function LockdownDialog({ base, siteName, doors, ending, onClose, onDone }: {
  base: string; siteName: string; doors: Door[]; ending: boolean; onClose: () => void; onDone: () => Promise<void>
}) {
  const { api } = useAuth()
  const [reason, setReason] = useState('')
  const [whole, setWhole] = useState(true)
  const [chosen, setChosen] = useState<string[]>([])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const ready = reason.trim().length > 0 && (ending || whole || chosen.length > 0) && !busy
  const go = async () => {
    setError(null)
    setBusy(true)
    try {
      await api.post(`${base}/lockdown`, { on: !ending, reason: reason.trim(), ...(ending || whole ? {} : { door_ids: chosen }) })
      await onDone()
      onClose()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }
  return (
    <Modal title={ending ? `End the lockdown at ${siteName}` : `Lock down ${siteName}`} onClose={onClose}>
      {!ending && (
        <>
          <p className="ph-hint">Locked-down doors stay locked: cards, PINs, schedules and remote unlocks are ignored until the lockdown ends. Only
            doors that people can always leave through, as recorded when the door was signed off, are locked down. You see which doors were not.</p>
          <fieldset className="pe-fieldset">
            <legend>Which doors</legend>
            <label className="ph-check"><input type="radio" name="scope" checked={whole} onChange={() => setWhole(true)} /> Every door at {siteName}</label>
            <label className="ph-check"><input type="radio" name="scope" checked={!whole} onChange={() => setWhole(false)} /> Some doors</label>
            {!whole && (
              <div className="pe-days" role="group" aria-label="Doors to lock down">
                {doors.map((d) => (
                  <label key={d.id} className="ph-check"><input type="checkbox" checked={chosen.includes(d.id)}
                    onChange={(e) => setChosen(e.target.checked ? [...chosen, d.id] : chosen.filter((x) => x !== d.id))} /> {d.name}</label>
                ))}
              </div>
            )}
          </fieldset>
        </>
      )}
      <div className="ph-field">
        <label htmlFor="lockdown-reason">{ending ? 'Why it can end' : 'Why'}</label>
        <input id="lockdown-reason" className="ph-input" maxLength={200} value={reason} onChange={(e) => setReason(e.target.value)}
          placeholder={ending ? 'For example: all clear from police' : 'For example: threat reported in the parking lot'} />
        <span className="ph-hint">Kept in the audit log, and shown to everyone at the site.</span>
      </div>
      <ErrorText>{error}</ErrorText>
      <div className="ph-modal-footer">
        <button className={`ph-btn${ending ? '' : ' ph-btn-danger'}`} disabled={!ready} onClick={() => void go()}>{ending ? 'End the lockdown' : 'Lock down now'}</button>
        <button className="ph-btn ph-btn-ghost" onClick={onClose}>Cancel</button>
      </div>
    </Modal>
  )
}
