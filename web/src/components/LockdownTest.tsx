import { useEffect, useRef, useState } from 'react'
import type { LockdownTest, LockdownTestInfo } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import { siteTime } from '../lib/format'
import { useLoad } from '../lib/useLoad'
import { ErrorText, StatusBadge } from './ui'

export const TEST_POLL_MS = 1000
const DAY_MS = 86_400_000

/** The test the sign-off may name: somebody got out, at this door as it is wired now, today. */
export const passed = (t: LockdownTest | null | undefined, now = Date.now()) => !!t && t.got_out === true && t.here && now - new Date(t.started_at).getTime() < DAY_MS

/** Whether a test says anything about leaving this way ("": not said yet). */
export const shows = (t: LockdownTest, exitPath: string) => !exitPath || !t.exit_path || t.exit_path === exitPath

const AnotherWay = () => (
  <details><summary>Another way to try it</summary>
    <p className="ph-hint">A lockdown keeps the lock locked and ignores every button and sensor on the controller: unplug them from the controller, and leave.</p></details>
)

/** Try a lockdown at one door, before it is signed off: the door is really locked down, for a minute at most, and somebody goes out. The controller ends
 *  it by itself, also when this page, the phone or the internet is gone (acap/entry-link/app/doortest.h). `onTest` hears of the newest test. */
export function LockdownTestSection({ base, door, exitPath, onTest }: { base: string; door: string; exitPath: string; onTest?: (t: LockdownTest | null) => void }) {
  const { api } = useAuth()
  const info = useLoad(() => api.get<LockdownTestInfo>(base), [api, base])
  const [ready, setReady] = useState({ at_door: false, way_out: false })
  const [again, setAgain] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [since, setSince] = useState<number | null>(null)
  const [now, setNow] = useState(Date.now())
  const t = info.data?.test ?? null
  const on = t?.state === 'waiting' || t?.state === 'running', late = t?.state === 'not_confirmed'
  const { reload } = info
  useEffect(() => {
    if (!on && !late) return
    const timer = setInterval(() => { setNow(Date.now()); void reload() }, TEST_POLL_MS)
    return () => clearInterval(timer)
  }, [on, late, reload])
  useEffect(() => { setSince(t?.state === 'running' ? Date.now() : null); setNow(Date.now()) }, [t?.state, t?.id])
  const hear = useRef(onTest)
  hear.current = onTest
  useEffect(() => { if (info.data) hear.current?.(info.data.test) }, [info.data])

  const go = async (what: string, body: unknown) => {
    setError(null)
    try { await api.post(`${base}${what}`, body); setAgain(false) } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    setReady({ at_door: false, way_out: false })
    await reload()
  }
  if (!info.data) {
    return info.error ? <><p className="ph-hint">The app cannot try a lockdown at this door now: {info.error}</p><AnotherWay /></> : <p className="ph-hint">Looking for lockdown tests…</p>
  }
  const i = info.data
  // Off, and nothing left of an earlier one: only the way by hand.
  if (i.on === false && t === null) return <><p className="ph-hint">A lockdown cannot be tried from this app yet.</p><AnotherWay /></>
  const got = (got_out: boolean) => void go('/result', { test_id: t!.id, got_out })
  const stuck = <button className="ph-btn ph-btn-danger" onClick={() => got(false)}>I cannot get out</button>

  if (t && on) {
    const left = since === null ? null : Math.max(0, Math.ceil(t.seconds - (now - since) / 1000))
    return (
      <div className="ph-banner ph-banner-error pe-test" role="alert">
        {t.state === 'waiting' ? <p><strong>Asking the controller to lock {door} down…</strong> Wait inside, with the door closed.</p> : (
          <p><strong>{door} is locked down. Go out now, the way people leave.</strong>{' '}
            {left ? `It ends when the door opens, or by itself in ${left} seconds.` : 'Its time is up: the controller is releasing it.'}</p>
        )}
        {info.error && <p>This phone does not reach the app. That does not matter: the controller ends the test by itself.</p>}
        <div className="ph-actions">
          {t.state === 'running' && stuck}
          <button className="ph-btn ph-btn-secondary" onClick={() => void go('/end', {})}>End it now</button>
        </div>
        <ErrorText>{error}</ErrorText>
      </div>
    )
  }
  if (t && late) {
    return (
      <div className="ph-banner ph-banner-error" role="alert">
        <p><strong>The controller has not said that the test is over.</strong> It ends by itself there, and the app sends the release again until the door confirms it. Look at the
          door: if it is still locked down, open it with the key and release it at the controller’s own page.</p>
        <div className="ph-actions">{t.got_out === null && stuck}<button className="ph-btn ph-btn-secondary" onClick={() => void go('/end', {})}>Send the release again</button></div>
        <ErrorText>{error}</ErrorText>
      </div>
    )
  }
  // Only a door that the controller saw open while it was locked down shows anything: whoever pushed for a minute and got through afterward got out of nothing.
  if (t && t.state === 'ended' && t.got_out === null && t.opened_after_s === null && (!t.cut_short || t.why === 'lockdown') && !again) {
    return (
      <div className="ph-banner ph-banner-warning" role="alert">
        {t.why === 'lockdown' ? <p><strong>A real lockdown began and took this door over: it does not end after a minute.</strong> If you cannot get out, say so: the door is then
          released, and no lockdown locks it.</p>
          : <p><strong>The test is over, and it shows nothing:</strong> the controller did not see the door open while it was locked down. If you could not get out until then, say so.
            If you did get out, check the door contact. Then try it again.</p>}
        <div className="ph-actions"><button className="ph-btn ph-btn-danger" onClick={() => got(false)}>I could not get out</button>
          <button className="ph-btn ph-btn-secondary" onClick={() => setAgain(true)}>Try it again</button></div>
        <ErrorText>{error}</ErrorText>
      </div>
    )
  }
  if (t && t.state === 'ended' && t.got_out === null && t.opened_after_s !== null && !t.cut_short && !again) {
    return (
      <div className="ph-banner ph-banner-info" role="status">
        <p><strong>The test is over.</strong> The door opened {t.opened_after_s} seconds after it was locked down.</p>
        <div className="ph-actions" role="group" aria-label="Did you get out?"><span>Did you get out?</span>
          <button className="ph-btn" onClick={() => got(true)}>Yes, I got out</button><button className="ph-btn ph-btn-danger" onClick={() => got(false)}>No</button></div>
        <ErrorText>{error}</ErrorText>
      </div>
    )
  }
  const fits = t !== null && t.here && shows(t, exitPath)
  const said = !t ? null : t.got_out === true && fits ? (
    <p><StatusBadge tone="ok">Somebody got out during a lockdown</StatusBadge> <span className="ph-hint">{siteTime(t.started_at, undefined)}, tried by {t.by}
      {t.opened_after_s !== null && `; the door opened after ${t.opened_after_s} seconds`}</span></p>
  ) : t.got_out === false ? (
    <p className="ph-banner ph-banner-error" role="alert"><strong>Somebody did not get out during the last test.</strong> Put the door right and try it again. Until then it
      cannot be signed off, and no lockdown locks it.</p>
  ) : t.state === 'refused' ? (
    <p className="ph-error" role="alert">The test did not begin, and the door was not locked down: {t.error === 'unknown command' ? 'the app on this controller is too old for the test. Update it first' : t.error}.</p>
  ) : t.state === 'not_delivered' ? <p className="ph-error" role="alert">The controller did not get it in time, so nothing was locked down. Try again.</p>
    : t.cut_short ? <p className="ph-error" role="alert">The last test shows nothing: {t.cut_short}. Try it again.</p> : null
  const done = t !== null && t.got_out === true && fits && !again
  const asks = i.may_start && !done
  return (
    <div className="pe-test">
      {said}
      {done && i.may_start && <button className="ph-btn ph-btn-ghost ph-btn-sm" onClick={() => setAgain(true)}>Try it again</button>}
      {i.may_allow && (
        <p className="ph-hint">{i.allowed_until ? `Your installer may try a lockdown at this door until ${siteTime(i.allowed_until, undefined)}.` : 'People may be using this door, so your installer may try a lockdown here only if one of your own admins agrees.'}{' '}
          {!i.allowed_until && <button className="ph-btn ph-btn-ghost ph-btn-sm" onClick={() => void go('/allow', {})}>Allow it for an hour</button>}</p>
      )}
      {i.on === false && <AnotherWay />}
      {asks && (exitPath === '' ? <p className="ph-hint">To try a lockdown at this door, first say how people leave.</p>
        : exitPath === 'controller' ? <p className="ph-hint">No lockdown can be tried here: with a button or sensor through the controller it would lock people in.</p>
          : i.needs_consent ? <p className="ph-banner ph-banner-warning" role="status">People may be using this door. Ask one of the organization’s own admins to open this door here and allow a test; then try it within the hour.</p> : (
            <>
              <p className="ph-hint">The app locks {door} down for {i.seconds} seconds, like a real lockdown: no card, no app and no button on the controller opens it. Go out the way people
                leave. It ends as soon as the door opens, or by itself after {i.seconds} seconds, also if your phone or the internet stops working. The controller may report “forced open”: that is as it should be.</p>
              <label className="ph-check"><input type="checkbox" checked={ready.at_door} onChange={(e) => setReady({ ...ready, at_door: e.target.checked })} /> I am at the door, inside, with the door closed, and nobody else needs it for the next minute</label>
              <label className="ph-check"><input type="checkbox" checked={ready.way_out} onChange={(e) => setReady({ ...ready, way_out: e.target.checked })} /> There is another way out, or somebody outside has the key</label>
              <div className="ph-actions"><button className="ph-btn ph-btn-danger" disabled={!ready.at_door || !ready.way_out} onClick={() => void go('', { exit_path: exitPath, ...ready })}>Lock it down for {i.seconds} seconds</button></div>
              <AnotherWay />
            </>
          ))}
      <ErrorText>{error}</ErrorText>
    </div>
  )
}
