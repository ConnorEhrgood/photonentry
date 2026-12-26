import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import type { Cardholder, Credential, Group, Site, Member } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import { DIRECTORY_URL } from '../components/Layout'
import { useTenant } from '../auth/TenantContext'
import { useSites } from '../components/sites'
import { ConfirmButton, ErrorText, LoadFailed, Loading, Modal, PageHeader, StatusBadge } from '../components/ui'
import { siteTime } from '../lib/format'
import { useLoad } from '../lib/useLoad'

/** How many people the list shows at once; Find reaches the rest. */
export const MOST = 200
/** Somebody has to decide or do something about them: they lost their access to the app but their card works, or a door has not heard of their last change. */
const needsYou = (p: Cardholder) => !!p.access_lost_at || p.doors === 'waiting'

/** Every site's access groups, for naming a cardholder's groups and choosing them. */
function useAllGroups(sites: Site[] | null) {
  const { api } = useAuth()
  const { current } = useTenant()
  return useLoad(async () => {
    if (!sites) return null            // not "no groups": the sites are not here yet
    const each = await Promise.all(sites.map(async (s) => (await api.get<Group[]>(`/tenants/${current!.id}/sites/${s.id}/groups`)).map((g) => ({ ...g, site: s }))))
    return each.flat()
  }, [api, current?.id, sites])
}

/** What the doors have of a person's last change: suspending someone, or removing or turning off a card, reaches the doors without a publish,
 *  but only once each controller has applied it. */
export function DoorsBadge({ doors }: { doors?: Cardholder['doors'] }) {
  if (doors === 'updating') return <StatusBadge tone="info">Reaching the doors</StatusBadge>
  if (doors === 'waiting') return <StatusBadge tone="error">Not at the doors yet</StatusBadge>
  return null
}

/** What a card or PIN does at the doors now: never "Works" before the publish that sends it (audit ENT-15). */
export function CredentialBadge({ c, holder, now = Date.now() }: { c: Credential; holder: Cardholder; now?: number }) {
  if (!c.enabled) return <StatusBadge tone="warning">Turned off</StatusBadge>
  if (holder.suspended) return <StatusBadge tone="warning">Suspended</StatusBadge>
  const ends = [c.valid_to, holder.valid_to].some((t) => t && new Date(t).getTime() <= now)
  if (ends) return <StatusBadge tone="warning">Expired</StatusBadge>
  if (holder.groups.length === 0) return <StatusBadge tone="info">No access group yet</StatusBadge>
  if (c.published === false) return <StatusBadge tone="info">Not published yet</StatusBadge>
  if ([c.valid_from, holder.valid_from].some((t) => t && new Date(t).getTime() > now)) return <StatusBadge tone="info">Not valid yet</StatusBadge>
  return <StatusBadge tone="ok">Works</StatusBadge>
}

/** The people who open doors (cardholders: PhotonEntry's own records), their groups and their cards and PINs. */
export function PeoplePage() {
  const { api } = useAuth()
  const { current, can, path } = useTenant()
  const t = current!.id
  const sites = useSites()
  const groups = useAllGroups(sites.data)
  const people = useLoad(() => api.get<Cardholder[]>(`/tenants/${t}/cardholders`), [api, t])
  const [open, setOpen] = useState<Cardholder | 'new' | null>(null)
  const [filter, setFilter] = useState('')
  if (people.error) return <LoadFailed title="People" error={people.error} retry={() => void people.reload()} />
  if (!people.data) return <Loading what="people" />
  const groupName = (id: string) => groups.data?.find((g) => g.id === id)
  const multi = (sites.data?.length ?? 0) > 1
  const found = people.data.filter((p) => !filter || `${p.name} ${p.ref ?? ''} ${p.email}`.toLowerCase().includes(filter.toLowerCase()))
  // Thousands of rows would make every letter typed in Find wait. Nobody whose card still works although it should not may end up below the cut.
  const first = found.length > MOST ? found.filter(needsYou) : []
  const shown = first.length > 0 ? [...first, ...found.filter((p) => !needsYou(p))].slice(0, MOST) : found.slice(0, MOST)
  return (
    <>
      <PageHeader title="People">
        {can('entry.cardholders.manage') && <button className="ph-btn" onClick={() => setOpen('new')}>Add a person</button>}
      </PageHeader>
      {people.data.length > 5 && (
        <div className="ph-field pe-filter"><label htmlFor="people-filter">Find</label>
          <input id="people-filter" className="ph-input" value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Name, reference or email" /></div>
      )}
      {people.data.length === 0 ? (
        <div className="ph-empty"><p>No one can open a door with a card or PIN yet. Add people here one by one{can('entry.config.manage') ? <>, or many at once in <Link to={path('/setup')}>Set up a site</Link></> : ''}.</p></div>
      ) : (
        <div className="ph-table-wrap">
          <table className="ph-table pe-table">
            <thead><tr><th>Name</th><th>Reference</th><th>Access groups</th><th>State</th></tr></thead>
            <tbody>
              {shown.map((p) => (
                <tr key={p.id}>
                  <td className="pe-who" data-label="Name">
                    {can('entry.cardholders.manage') ? <button className="ph-link-button" onClick={() => setOpen(p)}>{p.name}</button> : p.name}
                  </td>
                  <td data-label="Reference">{p.ref ?? ''}</td>
                  <td data-label="Groups">{p.groups.map((id) => { const g = groupName(id); return g ? (multi ? `${g.name} (${g.site.name})` : g.name) : null }).filter(Boolean).join(', ') || <span className="ph-hint">None</span>}</td>
                  <td data-label="State">{p.suspended ? <StatusBadge tone="warning">Suspended</StatusBadge> : <StatusBadge tone="ok">Active</StatusBadge>} {p.access_lost_at && <StatusBadge tone="warning">Lost app access: keep their card?</StatusBadge>} <DoorsBadge doors={p.doors} /></td>
                </tr>
              ))}
            </tbody>
          </table>
          {found.length === 0 && <p className="ph-hint">Nobody matches “{filter}”.</p>}
          {found.length > shown.length && <p className="ph-hint" role="status">Showing {shown.length} of {found.length.toLocaleString('en-US')} people{first.length > 0 && `, first the ${first.length.toLocaleString('en-US')} that ${first.length === 1 ? 'needs' : 'need'} someone`}. Type a name, reference or email in Find to see the rest.</p>}
        </div>
      )}
      {open && <PersonDialog person={open === 'new' ? null : open} groups={groups.data ?? []} groupsReady={!!groups.data} sites={sites.data ?? []} multi={multi}
        onClose={() => setOpen(null)} onSaved={async () => { await people.reload() }} />}
    </>
  )
}

function PersonDialog({ person, groups, groupsReady, sites, multi, onClose, onSaved }: {
  person: Cardholder | null; groups: (Group & { site: Site })[]; groupsReady: boolean; sites: Site[]; multi: boolean; onClose: () => void; onSaved: () => Promise<void>
}) {
  const { api } = useAuth()
  const { current, can } = useTenant()
  const t = current!.id
  const [name, setName] = useState(person?.name ?? '')
  const [ref, setRef] = useState(person?.ref ?? '')
  const [email, setEmail] = useState(person?.email ?? '')
  const [suspended, setSuspended] = useState(person?.suspended ?? false)
  const [personId, setPersonId] = useState(person?.person_id ?? '')
  // The organization's PhotonID people with PhotonEntry access: one of them may be this cardholder, and open its doors from the app (decision 25).
  const members = useLoad(() => (can('entry.members.view') ? api.get<Member[]>(`/tenants/${t}/members`) : Promise.resolve([])), [api, t])
  const [chosen, setChosen] = useState<string[]>(person?.groups ?? [])
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState<Cardholder | null>(person)
  const [busy, setBusy] = useState(false)
  const [added, setAdded] = useState(false)
  // The list does not say which doors are behind: ask for this person.
  useEffect(() => {
    if (!person?.doors || person.doors === 'current') return
    let gone = false
    api.get<Cardholder>(`/tenants/${t}/cardholders/${person.id}`).then((p) => { if (!gone) setSaved(p) }).catch(() => {})
    return () => { gone = true }
  }, [api, t, person])
  const save = async () => {
    setError(null)
    setBusy(true)
    try {
      // The account is sent only with its picker on screen: otherwise a link made by email must not be undone by a save.
      const body = { name: name.trim(), ref: ref.trim() || null, email: email.trim(), suspended, ...(can('entry.members.view') ? { person_id: personId || null } : {}) }
      const p = saved ? await api.patch<Cardholder>(`/tenants/${t}/cardholders/${saved.id}`, body) : await api.post<Cardholder>(`/tenants/${t}/cardholders`, body)
      setSaved(p)                   // from here on it is a change: trying again after a failure below must not add the person twice
      const withGroups = await api.put<Cardholder>(`/tenants/${t}/cardholders/${p.id}/groups`, { group_ids: chosen })
      setSaved(withGroups)
      await onSaved()
      if (!saved) { setAdded(true); return }            // a new person: stay, so a card or PIN can be added next
      onClose()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }
  // Their PhotonID access to the app ended (audit PID-12): suspend their cards, or keep them.
  const answer = async (keep: boolean) => {
    setError(null)
    try {
      const url = `/tenants/${t}/cardholders/${saved!.id}`
      const p = await (keep ? api.post<Cardholder>(`${url}/keep`) : api.patch<Cardholder>(url, { suspended: true }))
      setSaved(p)
      setSuspended(p.suspended)
      await onSaved()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }
  return (
    <Modal title={person ? person.name : 'Add a person'} onClose={onClose} wide>
      {saved?.access_lost_at && (
        <div className="ph-banner ph-banner-warning" role="status">
          <p><strong>Their access to PhotonEntry ended on {new Date(saved.access_lost_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })}; their cards and PINs still work.</strong>{' '}
            {saved.access_lost_why === 'app_only' ? 'They are still in this organization in PhotonID.' : 'Whether they are still in this organization is not known yet: PhotonID is asked.'}</p>
          <div className="ph-actions">
            <button className="ph-btn ph-btn-danger ph-btn-sm" onClick={() => void answer(false)}>Suspend their cards</button>
            <button className="ph-btn ph-btn-secondary ph-btn-sm" onClick={() => void answer(true)}>Keep them working</button>
          </div>
        </div>
      )}
      {saved?.suspended && saved.suspended_why && <p className="ph-banner ph-banner-info" role="status">
        Suspended by PhotonEntry: they {saved.suspended_why === 'left' ? 'left this organization in PhotonID' : 'lost their access to PhotonEntry'}.</p>}
      <div className="pe-row">
        <div className="ph-field"><label htmlFor="p-name">Name</label><input id="p-name" className="ph-input" value={name} onChange={(e) => setName(e.target.value)} /></div>
        <div className="ph-field"><label htmlFor="p-ref">Reference</label><input id="p-ref" className="ph-input" value={ref} onChange={(e) => setRef(e.target.value)} placeholder="Employee or unit number" /></div>
        <div className="ph-field"><label htmlFor="p-email">Email</label><input id="p-email" className="ph-input" type="email" value={email} onChange={(e) => setEmail(e.target.value)} /></div>
        {can('entry.members.view') && (
          <div className="ph-field"><label htmlFor="p-account">PhotonID account (opens their doors from the app)</label>
            <select id="p-account" className="ph-input" value={personId} onChange={(e) => setPersonId(e.target.value)}>
              <option value="">None</option>
              {(members.data ?? []).filter((m) => !m.pending).map((m) => <option key={m.person_id} value={m.person_id}>{m.name || m.email}{m.email && m.name ? ` (${m.email})` : ''}</option>)}
            </select>
            {!personId && <span className="ph-hint">Matched by email when they first open the app. To give them the app, invite them as a Door user in <a href={DIRECTORY_URL} target="_blank" rel="noreferrer">Manage organization</a>.</span>}
          </div>
        )}
      </div>
      <fieldset className="pe-fieldset">
        <legend>Access groups</legend>
        {!groupsReady ? <Loading what="the access groups" /> : groups.length === 0 && <p className="ph-hint">No access groups yet: set up a site first.</p>}
        {groups.map((g) => (
          <label key={g.id} className="ph-check">
            <input type="checkbox" checked={chosen.includes(g.id)} onChange={(e) => setChosen(e.target.checked ? [...chosen, g.id] : chosen.filter((x) => x !== g.id))} />
            {' '}{g.name}{multi ? ` (${g.site.name})` : ''}
          </label>
        ))}
      </fieldset>
      {saved && <label className="ph-check"><input type="checkbox" checked={suspended} onChange={(e) => setSuspended(e.target.checked)} /> Suspended (their cards and PINs stop working once the doors have the change)</label>}
      {saved && saved.doors && saved.doors !== 'current' && (
        <p className="ph-hint" role="status"><DoorsBadge doors={saved.doors} />{' '}
          {saved.doors === 'waiting' ? 'A site could not take the change yet; it is retried every few seconds. Until then the old settings still work there.'
            : 'The change is on its way: the doors keep the old settings until their controller applies it.'}</p>
      )}
      {saved && (saved.behind?.length ?? 0) > 0 && (
        <ul className="pe-plain" aria-label="Doors without the change">
          {saved.behind!.map((b) => {
            const at = sites.find((s) => s.id === b.site_id)
            return (
              <li key={`${b.site_id}-${b.door}`} className="pe-item"><span>{b.door}{multi && at ? ` (${at.name})` : ''}: not applied{b.offline_since ? `, offline since ${siteTime(b.offline_since, at?.timezone)}` : ' yet'}</span>
                {b.offline_since && <StatusBadge tone="error">Old settings</StatusBadge>}</li>
            )
          })}
        </ul>
      )}
      <ErrorText>{error}</ErrorText>
      <div className="ph-modal-footer">
        <button className="ph-btn" disabled={!name.trim() || busy} onClick={() => void save()}>{saved ? 'Save' : 'Add'}</button>
        <button className="ph-btn ph-btn-ghost" onClick={onClose}>Close</button>
      </div>
      {added && <p className="ph-banner ph-banner-ok" role="status">{saved?.name} was added.{can('entry.credential.issue') ? ' Give them a card or a PIN below, or close this and do it later.' : ''}</p>}
      {saved && can('entry.credential.issue') && <Credentials holder={saved} onChanged={async () => {
        setSaved(await api.get<Cardholder>(`/tenants/${t}/cardholders/${saved.id}`)); await onSaved()
      }} />}
    </Modal>
  )
}

/** A PIN nobody chose, from the browser's own random source. The API refuses the few obvious ones it could still draw. */
export function randomPin(length: number): string {
  return Array.from(crypto.getRandomValues(new Uint32Array(length)), (n) => String(n % 10)).join('')
}

const FORMATS = [{ key: 'h10301', label: '26-bit (facility + number)' }, { key: 'w34', label: '34-bit (intercom readers)' }, { key: 'raw', label: 'Other: the number as the reader sends it' }]

/** A person's cards and PINs. A card number and a PIN are never shown again after they are entered: a card shows its last digits. */
function Credentials({ holder, onChanged }: { holder: Cardholder; onChanged: () => Promise<void> }) {
  const { api, me } = useAuth()
  const { current } = useTenant()
  const digits = me?.pin_digits ?? { min: 6, max: 8 }
  const base = `/tenants/${current!.id}/cardholders/${holder.id}/credentials`
  const list = useLoad(() => api.get<Credential[]>(base), [api, base])
  const [kind, setKind] = useState<'card' | 'pin'>('card')
  const [format, setFormat] = useState('h10301')
  const [facility, setFacility] = useState('')
  const [number, setNumber] = useState('')
  const [pin, setPin] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  /** Turning one off (or on) or removing it. One that is still on after all must never look as if it were off. */
  const change = async (c: Credential, off: boolean, go: () => Promise<unknown>) => {
    setProblem(null)
    try { await go() } catch (e) {
      setProblem(`${off ? `This ${c.kind === 'card' ? 'card' : 'PIN'} may still open doors. ` : ''}${e instanceof Error ? e.message : String(e)}`)
    }
    await list.reload()
    await onChanged().catch(() => {})
  }
  const add = async () => {
    setError(null)
    try {
      await api.post(base, kind === 'pin' ? { kind, pin } : { kind, card: { format, number: Number(number), ...(format === 'h10301' ? { facility: Number(facility) } : {}) } })
      setNumber(''); setPin(''); setFacility('')
      await list.reload()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }
  const valid = kind === 'pin' ? /^\d+$/.test(pin) && pin.length >= digits.min && pin.length <= digits.max : /^\d+$/.test(number) && (format !== 'h10301' || /^\d+$/.test(facility))
  return (
    <section aria-labelledby="cred-h" className="pe-section">
      <h3 id="cred-h">Cards and PINs</h3>
      <ul className="pe-plain">
        {(list.data ?? []).map((c) => (
          <li key={c.id} className="pe-item">
            {c.kind === 'card' ? <>Card {c.card_facility != null ? `facility ${c.card_facility} ` : ''}{c.hint}</> : 'PIN'}{' '}
            <CredentialBadge c={c} holder={holder} />{' '}
            <button className="ph-btn ph-btn-ghost ph-btn-sm" onClick={() => void change(c, c.enabled, () => api.patch(`${base}/${c.id}`, { enabled: !c.enabled }))}>{c.enabled ? 'Turn off' : 'Turn on'}</button>
            <ConfirmButton small danger label="Remove" confirm="Remove it?" onConfirm={() => change(c, true, () => api.del(`${base}/${c.id}`))} />
          </li>
        ))}
        {list.data?.length === 0 && <li className="ph-hint">None yet.</li>}
      </ul>
      <ErrorText>{problem ?? list.error}</ErrorText>
      <div className="pe-row">
        <div className="ph-field"><label htmlFor="c-kind">Add</label>
          <select id="c-kind" className="ph-input" value={kind} onChange={(e) => setKind(e.target.value as 'card' | 'pin')}><option value="card">A card</option><option value="pin">A PIN</option></select></div>
        {kind === 'card' ? (
          <>
            <div className="ph-field"><label htmlFor="c-format">Format</label>
              <select id="c-format" className="ph-input" value={format} onChange={(e) => setFormat(e.target.value)}>{FORMATS.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}</select></div>
            {format === 'h10301' && <div className="ph-field"><label htmlFor="c-fac">Facility code</label><input id="c-fac" className="ph-input" inputMode="numeric" value={facility} onChange={(e) => setFacility(e.target.value)} /></div>}
            <div className="ph-field"><label htmlFor="c-num">Card number</label><input id="c-num" className="ph-input" inputMode="numeric" value={number} onChange={(e) => setNumber(e.target.value)} />
              <span className="ph-hint">Ordinary cards (125 kHz proximity, MIFARE Classic, or any card read by its serial number) can be copied in seconds.
                For doors that matter use DESFire EV3 cards with their own key.</span></div>
          </>
        ) : (
          <>
            <div className="ph-field"><label htmlFor="c-pin">PIN ({digits.min === digits.max ? digits.min : `${digits.min} to ${digits.max}`} digits)</label>
              <input id="c-pin" className="ph-input" inputMode="numeric" autoComplete="off" value={pin} onChange={(e) => setPin(e.target.value)} />
              <span className="ph-hint">A PIN alone opens the door, so it should not be one people can guess. It is not shown again.{digits.min !== digits.max ? ' At the reader: the PIN, then #.' : ''}</span></div>
            <div className="ph-field pe-end"><button className="ph-btn ph-btn-ghost" onClick={() => setPin(randomPin(Math.max(digits.min, Math.min(6, digits.max))))}>Suggest one</button></div>
          </>
        )}
      </div>
      <ErrorText>{error}</ErrorText>
      <button className="ph-btn ph-btn-secondary" disabled={!valid} onClick={() => void add()}>Add {kind === 'card' ? 'the card' : 'the PIN'}</button>
    </section>
  )
}
