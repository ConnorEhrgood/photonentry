import { useState } from 'react'
import type { Controller, Door } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import { useLoad } from '../lib/useLoad'
import { ConfirmButton, count, ErrorText, Modal } from './ui'

/** Taking a controller out of service, saying that one is wiped, and replacing one (audit ENT-5). A controller decides alone, so one that is only cut
 *  off goes on opening its doors for the cards it has: the words here say what each step does to the doors. */
export function ControllerDialog({ tenant, controller, others, onClose, onChanged }: {
  tenant: string; controller: Controller; others: Controller[]; onClose: () => void; onChanged: () => Promise<void>
}) {
  const { api } = useAuth()
  const [c, setC] = useState(controller)
  const [error, setError] = useState<string | null>(null)
  const [replacing, setReplacing] = useState(false)
  const url = `/tenants/${tenant}/controllers/${c.id}`
  const act = async (body: unknown) => {
    setError(null)
    try { setC(await api.patch<Controller>(url, body)); await onChanged() } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }
  // `warning` is always in the answer of an API that empties a controller before it leaves service, and that can replace one.
  const steps = c.warning !== undefined
  return (
    <Modal title={c.name || c.device.model || 'Controller'} onClose={onClose} wide>
      {c.warning && <p className="ph-banner ph-banner-error" role="alert">{c.warning}</p>}
      {c.state === 'claimed' ? (
        <section className="pe-section" aria-label="Out of service">
          <h3>Take it out of service</h3>
          <p className="ph-hint">{steps ? 'It first gets empty settings: its cards and PINs stop, and its doors no longer unlock by schedule. Until it confirms that, it still opens its doors for the cards it has.'
            : 'It keeps the cards it has and goes on opening its doors for them: reset it to factory settings too.'} Lockdowns and opening doors from this app stop working there.</p>
          <ConfirmButton small danger label="Take out of service" confirm={`Take ${c.name} out of service? Nobody’s card opens its doors after that.`} onConfirm={() => act({ in_service: false })} />
        </section>
      ) : (
        <section className="pe-section" aria-label="Back in service">
          <h3>Put it back in service</h3>
          <p className="ph-hint">It gets the site’s settings as last published, and opens its doors for people again.</p>
          <ConfirmButton small label="Back in service" confirm={`Put ${c.name} back in service?`} onConfirm={() => act({ in_service: true })} />
        </section>
      )}
      {steps && c.state !== 'disabled' && (
        <section className="pe-section" aria-label="Wiped">
          <h3>It was reset or destroyed</h3>
          <p className="ph-hint">Only for a controller that you know has nothing on it any more. PhotonEntry then stops trying to take its cards away. If it still works somewhere,
            <strong> its doors go on opening for every card it has, and nobody is told.</strong></p>
          <ConfirmButton small danger label="It is wiped" confirm="Are you sure that it was reset to factory settings or destroyed?" onConfirm={() => act({ in_service: false, wiped: true })} />
        </section>
      )}
      {steps && !replacing && (
        <section className="pe-section" aria-label="Replace">
          <h3>Replace it</h3>
          <p className="ph-hint">Moves its doors to another controller of this site and takes this one out of service. Claim the new one first, under Set up this site.</p>
          <button className="ph-btn ph-btn-secondary ph-btn-sm" disabled={others.length === 0} onClick={() => setReplacing(true)}>Replace it</button>
          {others.length === 0 && <span className="ph-hint"> There is no other controller in service at this site.</span>}
        </section>
      )}
      {replacing && <Replace tenant={tenant} old={c} others={others} onCancel={() => setReplacing(false)} onDone={async () => { await onChanged(); onClose() }} />}
      <ErrorText>{error}</ErrorText>
      <div className="ph-modal-footer"><button className="ph-btn" onClick={onClose}>Close</button></div>
    </Modal>
  )
}

function Replace({ tenant, old, others, onCancel, onDone }: { tenant: string; old: Controller; others: Controller[]; onCancel: () => void; onDone: () => Promise<void> }) {
  const { api } = useAuth()
  const doors = useLoad(async () => (await api.get<Door[]>(`/tenants/${tenant}/sites/${old.site_id}/doors`)), [api, tenant, old.site_id])
  const [by, setBy] = useState(others[0].id)
  const [map, setMap] = useState<Record<string, string>>({})
  const [wiped, setWiped] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const mine = (doors.data ?? []).filter((d) => d.controller_id === old.id)
  const used = new Set((doors.data ?? []).filter((d) => d.controller_id === by).map((d) => d.controller_door))
  const free = (others.find((c) => c.id === by)?.inventory?.doors ?? []).filter((d) => !used.has(d.token))
  const chosen = mine.map((d) => map[d.id]).filter(Boolean)
  const ready = !!doors.data && chosen.length === mine.length && new Set(chosen).size === chosen.length
  const go = async () => {
    setError(null)
    try { await api.post(`/tenants/${tenant}/controllers/${old.id}/replace`, { by, doors: map, wiped }); await onDone() } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }
  return (
    <fieldset className="pe-fieldset"><legend>Replace {old.name}</legend>
      <div className="ph-field"><label htmlFor="r-by">The new controller</label>
        <select id="r-by" className="ph-input" value={by} onChange={(e) => { setBy(e.target.value); setMap({}) }}>{others.map((c) => <option key={c.id} value={c.id}>{c.name || c.device.serial}</option>)}</select></div>
      {mine.map((d) => (
        <div key={d.id} className="ph-field"><label htmlFor={`r-${d.id}`}>{d.name} is now wired to</label>
          <select id={`r-${d.id}`} className="ph-input" value={map[d.id] ?? ''} onChange={(e) => setMap({ ...map, [d.id]: e.target.value })}><option value="">Choose…</option>
            {free.map((x) => <option key={x.token} value={x.token}>{x.name || x.token}</option>)}</select></div>
      ))}
      {free.length < mine.length && doors.data && <p className="ph-error" role="alert">The new controller has {count(free.length, 'free door')} for {mine.length}.</p>}
      <label className="ph-check"><input type="checkbox" checked={wiped} onChange={(e) => setWiped(e.target.checked)} /> The old one was reset to factory settings or destroyed</label>
      {!wiped && <p className="ph-hint">Otherwise it still opens doors for its cards until it confirms that they are gone.</p>}
      <ErrorText>{doors.error ?? error}</ErrorText>
      <div className="ph-actions">
        {ready ? <ConfirmButton small danger label="Replace it now" onConfirm={go}
          confirm={`Move ${mine.length === 1 ? 'this door' : `these ${mine.length} doors`} to the new controller? Each one needs a new sign-off: until then only the installer’s test cards open it.`} />
          : <button className="ph-btn ph-btn-ghost ph-btn-sm" disabled>Replace it now</button>}
        <button className="ph-btn ph-btn-ghost ph-btn-sm" onClick={onCancel}>Cancel</button>
      </div>
    </fieldset>
  )
}
