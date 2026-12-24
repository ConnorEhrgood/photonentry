import { useState } from 'react'
import type { Door, Lockdown, LockdownDoor } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import { ConfirmButton, ErrorText, Modal } from './ui'

/** While some doors are locked down: lock down more of them, without ending the lockdown first (audit ENT-7). */
export function MoreDoors({ base, siteName, lockdown, doors, onDone }: { base: string; siteName: string; lockdown: Lockdown; doors: Door[]; onDone: () => Promise<void> }) {
  const { api } = useAuth()
  const [open, setOpen] = useState(false)
  const [chosen, setChosen] = useState<string[]>([])
  const [reason, setReason] = useState('')
  const [error, setError] = useState<string | null>(null)
  // A released door has its own way back in the list above: nobody puts it back without seeing why it is out.
  const left = doors.filter((d) => ![...lockdown.doors, ...(lockdown.released ?? [])].some((x) => x.door_id === d.id))
  // `skipped` is in the answer of an API that can add doors to a lockdown.
  if (lockdown.skipped === undefined || left.length === 0) return null
  const close = () => { setOpen(false); setChosen([]); setReason(''); setError(null) }
  const go = async () => {
    setError(null)
    try { await api.post(`${base}/lockdown`, { on: true, reason: reason.trim(), door_ids: chosen }); await onDone(); close() } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }
  return (
    <>
      <p><button className="ph-btn ph-btn-danger" onClick={() => setOpen(true)}>Lock down more doors</button></p>
      {open && (
        <Modal title={`Lock down more doors at ${siteName}`} onClose={close}>
          <p className="ph-hint">They join the lockdown that is on. A door that people may not be able to leave through is left as it is, and the page says so.</p>
          <div className="pe-days" role="group" aria-label="More doors to lock down">
            {left.map((d) => <label key={d.id} className="ph-check"><input type="checkbox" checked={chosen.includes(d.id)}
              onChange={(e) => setChosen(e.target.checked ? [...chosen, d.id] : chosen.filter((x) => x !== d.id))} /> {d.name}</label>)}
          </div>
          <div className="ph-field"><label htmlFor="more-reason">Why</label>
            <input id="more-reason" className="ph-input" maxLength={200} value={reason} onChange={(e) => setReason(e.target.value)} />
            <span className="ph-hint">Kept in the audit trail.</span></div>
          <ErrorText>{error}</ErrorText>
          <div className="ph-modal-footer">
            <button className="ph-btn ph-btn-danger" disabled={chosen.length === 0 || !reason.trim()} onClick={() => void go()}>Lock down now</button>
            <button className="ph-btn ph-btn-ghost" onClick={close}>Cancel</button>
          </div>
        </Modal>
      )}
    </>
  )
}

/** The owner's emergency override: one opening of a locked-down door (audit ENT-7). */
export function EmergencyOpen({ door, onConfirm }: { door: Door; onConfirm: () => Promise<void> }) {
  return <ConfirmButton small danger label="Emergency open" onConfirm={onConfirm}
    confirm={`Open ${door.name} once, during the lockdown? It is out of the lockdown for ${door.access_time_s} seconds: whoever stands there gets in, and a valid card works too. Then it locks down again. Recorded with your name.`} />
}

/** Take one door out of the lockdown that is on, or put it back: both need a reason, shown to everyone at the site. */
export function OneDoorDialog({ base, door, back, onClose, onDone }: { base: string; door: LockdownDoor; back: boolean; onClose: () => void; onDone: () => Promise<void> }) {
  const { api } = useAuth()
  const [reason, setReason] = useState('')
  const [error, setError] = useState<string | null>(null)
  const go = async () => {
    setError(null)
    try {
      await api.post(`${base}/lockdown${back ? '' : '/release'}`, { ...(back ? { on: true } : {}), door_ids: [door.door_id], reason: reason.trim() })
      await onDone()
      onClose()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }
  return (
    <Modal title={back ? `Lock down ${door.door} again` : `Release ${door.door} from the lockdown`} onClose={onClose}>
      <p className="ph-hint">{back ? 'Make sure that nobody needs to pass there. The door joins the lockdown that is on.'
        : 'Cards, schedules and remote opening work at this door again: if its schedule holds it unlocked now, it unlocks. The other doors stay locked down.'}</p>
      {!back && door.offline_since && <p className="ph-banner ph-banner-warning" role="status">Its controller is offline, so the door stays locked down until it is back. If somebody is waiting
        there now, send someone with the key.</p>}
      <div className="ph-field"><label htmlFor="one-reason">Why</label>
        <input id="one-reason" className="ph-input" maxLength={200} value={reason} onChange={(e) => setReason(e.target.value)} placeholder={back ? 'For example: they are out' : 'For example: somebody is stuck inside'} />
        <span className="ph-hint">Kept in the audit trail with your name, and shown to everyone at the site.</span></div>
      <ErrorText>{error}</ErrorText>
      <div className="ph-modal-footer">
        <button className={`ph-btn${back ? ' ph-btn-danger' : ''}`} disabled={!reason.trim()} onClick={() => void go()}>{back ? 'Lock down now' : 'Release now'}</button>
        <button className="ph-btn ph-btn-ghost" onClick={onClose}>Cancel</button>
      </div>
    </Modal>
  )
}
