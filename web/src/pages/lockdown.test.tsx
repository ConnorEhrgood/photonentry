import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { DoorCommissioning, Lockdown, LockdownDoor, LockdownTest, LockdownTestInfo, Me, SiteCommissioning } from '../api/types'
import { App } from '../App'
import { TEST_POLL_MS } from '../components/LockdownTest'
import { meWith, OPERATOR, OWNER, renderApp, TECH_A, VIEWER } from '../test/helpers'
import { LOCKDOWN_PAGE_POLL_MS } from './Doors'

const T = '/tenants/t1'
const S = `${T}/sites/s1`
const SITES = [{ id: 's1', slug: 'cw-main', name: 'Main office', address: '5 Capitol St, Charleston, WV', timezone: 'America/New_York' }]
const door = (id: string, name: string) => ({ id, name, controller_id: 'c1', controller_door: id, access_time_s: 7, open_too_long_s: 30, pre_alarm_s: 5, unlock_schedule_id: null })
const minutes = (n: number) => new Date(Date.now() - n * 60_000).toISOString()
const at = (n: number, name: string, state: LockdownDoor['state'], offline_since: string | null = null): LockdownDoor => ({ door_id: `d${n}`, door: name, state, error: '', offline_since })
const out = (d: LockdownDoor, was_locked_down = true) => ({ ...d, was_locked_down, reason: 'Somebody is stuck', by: 'A Op', at: minutes(5) })
const lk = (o: Partial<Lockdown> = {}): Lockdown => ({ id: 'l1', site_id: 's1', site: 'Main office', whole_site: true, reason: 'Threat', source: 'app', started_by: 'A Op',
  started_at: minutes(20), active: true, releasing: false, ended_at: null, ended_by: null, end_reason: null, doors: [at(1, 'Lobby', 'done'), at(2, 'Side', 'done')], released: [], skipped: [], ...o })

const app = (route: string, routes: Parameters<typeof renderApp>[1]['routes'], me: Me = meWith(OPERATOR)) => renderApp(<Routes><Route path="*" element={<App />} /></Routes>, {
  route, me, routes: { [`GET ${T}/sites`]: SITES, [`GET ${S}/doors`]: [door('d1', 'Lobby'), door('d2', 'Side')], [`GET ${S}/schedules`]: [], [`GET ${S}/commissioning`]: null,
    [`GET ${S}/events?limit=200`]: [], ...routes } })

describe('one door out of a lockdown', () => {
  it('is released with a reason, by an operator, and put back', async () => {
    const user = userEvent.setup()
    let now = lk()
    const { calls } = app('/doors', { [`GET ${S}/lockdowns`]: () => [now],
      [`POST ${S}/lockdown/release`]: () => { now = lk({ doors: [at(1, 'Lobby', 'done')], released: [out(at(2, 'Side', 'sent'))] }); return { lockdown: now, commands: [] } },
      [`POST ${S}/lockdown`]: () => { now = lk(); return { lockdown: now, commands: [] } } })
    await user.click(await screen.findByRole('button', { name: 'Release Side' }))
    let dialog = screen.getByRole('dialog', { name: 'Release Side from the lockdown' })
    expect(within(dialog).getByText(/The other doors stay locked down/)).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Release now' })).toBeDisabled()                 // a reason first
    await user.type(within(dialog).getByLabelText('Why'), 'Somebody is stuck')
    await user.click(within(dialog).getByRole('button', { name: 'Release now' }))
    expect(await screen.findByRole('heading', { name: 'Released from this lockdown' })).toBeInTheDocument()
    expect(screen.getByText('by A Op, 5 minutes ago: Somebody is stuck')).toBeInTheDocument()
    expect(screen.getByText('Release on its way')).toBeInTheDocument()
    expect(screen.getByText(/no card and no app opens it/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Open now' })).not.toBeInTheDocument()                 // it would only seem to work
    expect(screen.getByText('Its release is not confirmed: it may still be locked down')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Lock down more doors' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Lock down Side again' }))
    dialog = screen.getByRole('dialog', { name: 'Lock down Side again' })
    await user.type(within(dialog).getByLabelText('Why'), 'They are out')
    await user.click(within(dialog).getByRole('button', { name: 'Lock down now' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(calls.filter((c) => c.method === 'POST').map((c) => [c.path, c.body])).toEqual([
      [`${S}/lockdown/release`, { door_ids: ['d2'], reason: 'Somebody is stuck' }], [`${S}/lockdown`, { on: true, door_ids: ['d2'], reason: 'They are out' }]])
  })

  it('says what is so while the controller is offline: on the page, in the dialog and on the banner', async () => {
    const user = userEvent.setup()
    const gone = minutes(10)
    const now = lk({ doors: [at(1, 'Lobby', 'done', gone), at(3, 'Dock', 'sent', gone), at(4, 'Gym', 'left'), at(6, 'Yard', 'left', gone)], released: [out(at(2, 'Side', 'expired', gone)), out(at(5, 'Hall', 'expired', gone), false)] })
    app('/doors', { [`GET ${S}/lockdowns`]: [now], [`GET ${T}/lockdowns/active`]: [now],
      [`POST ${S}/lockdown/release`]: new Response(JSON.stringify({ detail: { code: 'already_released', detail: 'Released already' } }), { status: 409 }) })
    const item = (name: string) => screen.getAllByRole('listitem').find((x) => x.textContent?.startsWith(name))
    await screen.findByText('Confirmed, then offline')
    expect(item('Lobby')).toHaveTextContent('Confirmed, then offline Its controller went offline 10 minutes ago: nobody knows how the door is now.')
    expect(item('Dock')).toHaveTextContent('Not confirmed: treat it as open Its controller went offline 10 minutes ago. The lockdown is sent when it is back.')
    expect(item('Side')).toHaveTextContent('STILL LOCKED DOWN Its controller went offline 10 minutes ago. The release is sent when it is back.')
    expect(item('Hall')).toHaveTextContent('Release not confirmed Its controller went offline 10 minutes ago. The release is sent when it is back.')
    expect(item('Yard')).toHaveTextContent('Not locked down any more Its controller went offline 10 minutes ago.')
    expect(item('Gym')).toHaveTextContent('Not locked down any more')
    expect(screen.getByRole('button', { name: 'Lock down Gym again' })).toBeInTheDocument()
    const banner = screen.getByText(/is locked down/, { selector: 'strong' }).closest('p')!
    expect(banner).toHaveTextContent('Main office is locked down, 2 doors NOT locked down, 1 door not confirmed yet, 1 door confirmed by a controller that is offline now, Side, Hall: release not confirmed yet: Threat.')
    await user.click(screen.getByRole('button', { name: 'Release Lobby' }))
    const dialog = screen.getByRole('dialog', { name: 'Release Lobby from the lockdown' })
    expect(within(dialog).getByRole('status')).toHaveTextContent('Its controller is offline, so the door stays locked down until it is back')
    await user.type(within(dialog).getByLabelText('Why'), 'Stuck')
    await user.click(within(dialog).getByRole('button', { name: 'Release now' }))
    expect(await within(dialog).findByText('Released already')).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('every door released, and nobody ended the lockdown', async () => {
    const now = lk({ doors: [], released: [out(at(1, 'Lobby', 'done')), out(at(2, 'Side', 'not_sent'))] })
    app('/doors', { [`GET ${S}/lockdowns`]: [now], [`GET ${T}/lockdowns/active`]: [now] }, meWith(VIEWER))
    expect(await screen.findByText('No door any more')).toBeInTheDocument()
    expect(screen.getByText('The lockdown at Main office is on, but no door is in it any more')).toBeInTheDocument()
    expect(screen.getByText('Controller out of service')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /again/ })).not.toBeInTheDocument()                    // viewers see it, and change nothing
  })

  it('an API that cannot release one door is not asked to', async () => {
    app('/doors', { [`GET ${S}/lockdowns`]: [lk({ released: undefined })] })
    expect(await screen.findByRole('button', { name: 'End the lockdown' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Release Lobby' })).not.toBeInTheDocument()
  })
})

describe('the Doors page during a lockdown', () => {
  afterEach(() => { vi.useRealTimers() })

  it('asks again every few seconds, also after the end until every door is released', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const states = [lk({ doors: [at(1, 'Lobby', 'sent')] }), lk({ doors: [at(1, 'Lobby', 'done')] }), lk({ active: false, releasing: true, doors: [at(1, 'Lobby', 'sent')] }),
      lk({ active: false, doors: [at(1, 'Lobby', 'done')] })]
    const { calls } = app('/doors', { [`GET ${S}/lockdowns`]: () => (states.length > 1 ? [states.shift()] : states) })
    const asked = () => calls.filter((c) => c.path === `${S}/lockdowns`).length
    const later = () => act(async () => { await vi.advanceTimersByTimeAsync(LOCKDOWN_PAGE_POLL_MS + 100) })
    expect(await screen.findByText('Waiting for the controller')).toBeInTheDocument()
    await later()
    expect(await screen.findByText('Confirmed')).toBeInTheDocument()
    await later()
    expect(await screen.findByText('Its release is not confirmed: it may still be locked down')).toBeInTheDocument()
    await later()
    await waitFor(() => expect(screen.queryByText(/release is not confirmed/)).not.toBeInTheDocument())
    const n = asked()
    await later()
    expect(asked()).toBe(n)                                                                             // nothing under way: no more questions
  })
})

describe('trying a lockdown before the sign-off', () => {
  afterEach(() => { vi.useRealTimers() })
  const X = `${S}/doors/d1/lockdown-test`
  const PATHS = { mechanical: 'The door’s own hardware opens it', power_cut: 'A button cuts the lock’s power directly', controller: 'A button works through the controller' }
  const unsigned: DoorCommissioning = { door_id: 'd1', door: 'Lobby', in_service: false, why: 'never', record: null }
  const choices = (d: DoorCommissioning): SiteCommissioning => ({ jurisdiction: 'PA', state_from_address: 'PA', required_license: {}, fire_test_days: 90, exit_paths: PATHS,
    lock_types: { strike_fail_secure: 'Strike' }, special_locking: { none: 'None' }, doors: [d] })
  const test = (o: Partial<LockdownTest> = {}): LockdownTest => ({ id: 't1', state: 'running', seconds: 60, error: '', why: '', opened_after_s: null, cut_short: '', got_out: null,
    started_at: new Date().toISOString(), by: 'Tech', here: true, ...o })
  const info = (t: LockdownTest | null, o: Partial<LockdownTestInfo> = {}): LockdownTestInfo => ({ test: t, seconds: 60, in_use: false, may_start: true, needs_consent: false,
    may_allow: false, allowed_until: null, ...o })
  const form = async (routes: Parameters<typeof renderApp>[1]['routes'], me = meWith(TECH_A), d = unsigned) => {
    const r = app('/doors', { [`GET ${S}/lockdowns`]: [], [`GET ${S}/intercoms`]: [], [`GET ${S}/commissioning`]: choices(d), [`GET ${T}/licenses`]: { kinds: {}, licenses: [] }, ...routes }, me)
    await screen.findByRole('button', { name: /^Lobby: commission/ }).then((b) => b.click())
    return { ...r, dialog: await screen.findByRole('dialog', { name: /Commission Lobby|Lobby: commissioning/ }) }
  }
  const TICK = /^People can leave during a lockdown/

  it('guides the installer through it, and writes the result into the form', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    let now = info(null)
    const { calls, dialog } = await form({ [`GET ${X}`]: () => now, [`POST ${X}`]: () => { now = info(test({ state: 'waiting' })); return now },
      [`POST ${X}/result`]: () => { now = info(test({ state: 'ended', why: 'opened', opened_after_s: 12, got_out: true })); return now },
      [`POST ${S}/doors/d1/commissioning`]: { ...unsigned, in_service: true, settings: 'updated' } })
    const inside = within(dialog)
    const poll = () => act(async () => { await vi.advanceTimersByTimeAsync(TEST_POLL_MS + 50) })
    expect(await inside.findByText('To try a lockdown at this door, first say how people leave.')).toBeInTheDocument()
    await user.click(inside.getByLabelText(PATHS.controller))
    expect(inside.getByText(/it would lock people in/)).toBeInTheDocument()
    expect(inside.queryByRole('button', { name: /Lock it down/ })).not.toBeInTheDocument()
    await user.click(inside.getByLabelText(PATHS.mechanical))
    const go = inside.getByRole('button', { name: 'Lock it down for 60 seconds' })
    expect(go).toBeDisabled()                                                                        // nobody at the door yet
    await user.click(inside.getByLabelText(/I am at the door, inside/))
    expect(go).toBeDisabled()
    await user.click(inside.getByLabelText(/There is another way out/))
    await user.click(go)
    expect(await inside.findByText(/Asking the controller to lock Lobby down/)).toBeInTheDocument()
    expect(inside.queryByRole('button', { name: 'I cannot get out' })).not.toBeInTheDocument()
    now = info(test())
    await poll()
    expect(await inside.findByText(/Lobby is locked down. Go out now/)).toBeInTheDocument()
    expect(inside.getByRole('button', { name: 'I cannot get out' })).toBeInTheDocument()
    expect(inside.getByRole('alert')).toHaveTextContent(/by itself in (59|60) seconds/)
    now = info(test({ state: 'ended', why: 'opened', opened_after_s: 12 }))
    await poll()
    expect(await inside.findByText(/The door opened 12 seconds after it was locked down/)).toBeInTheDocument()
    expect(inside.getByLabelText(TICK)).not.toBeChecked()                                             // the installer says it, not the controller
    await user.click(inside.getByRole('button', { name: 'Yes, I got out' }))
    expect(await inside.findByText('Somebody got out during a lockdown')).toBeInTheDocument()
    await waitFor(() => expect(inside.getByLabelText(TICK)).toBeChecked())
    expect(inside.getByText('(from the test below)')).toBeInTheDocument()
    await user.click(inside.getByRole('button', { name: 'Sign and put in service' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    const posts = calls.filter((c) => c.method === 'POST')
    expect(posts.map((c) => c.path)).toEqual([X, `${X}/result`, `${S}/doors/d1/commissioning`])
    expect(posts[0].body).toEqual({ exit_path: 'mechanical', at_door: true, way_out: true })
    expect(posts[1].body).toEqual({ test_id: 't1', got_out: true })
    expect(posts[2].body).toMatchObject({ exit_lockdown: true, lockdown_test_id: 't1' })
  })

  it('somebody cannot get out: ended at once, and the tick stays empty', async () => {
    const user = userEvent.setup()
    let now = info(test())
    const { calls, dialog } = await form({ [`GET ${X}`]: () => now, [`POST ${X}/result`]: () => { now = info(test({ state: 'ended', why: 'stopped', got_out: false })); return now } })
    await user.click(await within(dialog).findByRole('button', { name: 'I cannot get out' }))
    expect(await within(dialog).findByText('Somebody did not get out during the last test.')).toBeInTheDocument()
    expect(calls.find((c) => c.method === 'POST')?.body).toEqual({ test_id: 't1', got_out: false })
    await waitFor(() => expect(within(dialog).getByLabelText(TICK)).toBeDisabled())
    await user.click(within(dialog).getByLabelText(PATHS.mechanical))
    expect(within(dialog).getByRole('button', { name: 'Lock it down for 60 seconds' })).toBeInTheDocument()       // put right, and again
  })

  it('a phone that loses its connection says that the controller ends it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    let up = true
    const { dialog } = await form({ [`GET ${X}`]: () => (up ? info(test()) : new Response('{}', { status: 502 })), [`POST ${X}/end`]: () => new Response('{}', { status: 502 }) })
    expect(await within(dialog).findByText(/Go out now/)).toBeInTheDocument()
    up = false
    await act(async () => { await vi.advanceTimersByTimeAsync(TEST_POLL_MS + 50) })
    expect(await within(dialog).findByText(/the controller ends the test by itself/)).toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(61_000) })
    expect(within(dialog).getByText(/Its time is up: the controller is releasing it/)).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'End it now' }))
    expect(within(dialog).getByText(/Go out now/)).toBeInTheDocument()                                  // never "over" before the controller says so
  })

  it.each([
    [{ state: 'refused', error: 'unknown command' }, /The test did not begin, and the door was not locked down: the app on this controller is too old for the test/],
    [{ state: 'refused', error: 'the door is open: close it first' }, /and the door was not locked down: the door is open: close it first/],
    [{ state: 'not_delivered' }, /did not get it in time, so nothing was locked down/],
    [{ state: 'ended', why: 'restart', cut_short: 'the controller’s app was started again' }, /The last test shows nothing: the controller’s app was started again/],
    [{ state: 'not_confirmed' }, /has not said that the test is over/],
    [{ state: 'ended', got_out: true, here: false }, /To try a lockdown at this door, first say how/],
  ] as [Partial<LockdownTest>, RegExp][])('says what became of the last one: %o', async (o, words) => {
    const { dialog } = await form({ [`GET ${X}`]: info(test(o)) })
    expect((await within(dialog).findAllByText(words)).length).toBeGreaterThan(0)
    expect(within(dialog).getByLabelText(TICK)).not.toBeChecked()
  })

  it('no door open was seen: it shows nothing, and nobody can say that they got out', async () => {
    const user = userEvent.setup()
    const { calls, dialog } = await form({ [`GET ${X}`]: info(test({ state: 'ended', why: 'time' })) })
    expect(await within(dialog).findByText(/the controller did not see the door open while it was locked down/)).toBeInTheDocument()
    expect(within(dialog).queryByRole('button', { name: 'Yes, I got out' })).not.toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Try it again' }))
    expect(within(dialog).getByText('To try a lockdown at this door, first say how people leave.')).toBeInTheDocument()
    expect(calls.filter((c) => c.method === 'POST')).toHaveLength(0)
  })

  it('a real lockdown took the door over: whoever is stuck can say so, and it does not promise an end', async () => {
    const user = userEvent.setup()
    let now = info(test({ state: 'ended', why: 'lockdown', cut_short: 'a real lockdown began, which took the door over' }))
    const { calls, dialog } = await form({ [`GET ${X}`]: () => now, [`POST ${X}/result`]: () => { now = info(test({ state: 'ended', why: 'lockdown', cut_short: 'x', got_out: false })); return now } })
    expect(await within(dialog).findByText(/it does not end after a minute/)).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'I could not get out' }))
    expect(await within(dialog).findByText('Somebody did not get out during the last test.')).toBeInTheDocument()
    expect(calls.find((c) => c.method === 'POST')?.body).toEqual({ test_id: 't1', got_out: false })
  })

  it('a test counts for the way out that was tried', async () => {
    const user = userEvent.setup()
    const { dialog } = await form({ [`GET ${X}`]: info(test({ state: 'ended', why: 'opened', opened_after_s: 12, got_out: true, exit_path: 'power_cut' })) })
    await waitFor(() => expect(within(dialog).getByLabelText(TICK)).toBeChecked())
    await user.click(within(dialog).getByLabelText(PATHS.mechanical))
    expect(within(dialog).getByLabelText(TICK)).not.toBeChecked()
    expect(within(dialog).getByRole('button', { name: 'Lock it down for 60 seconds' })).toBeInTheDocument()
    await user.click(within(dialog).getByLabelText(PATHS.power_cut))
    expect(within(dialog).getByLabelText(TICK)).toBeChecked()
    expect(within(dialog).getByText('(from the test below)')).toBeInTheDocument()
  })

  it('a door somebody did not get out of stays so at a new controller', async () => {
    const { dialog } = await form({ [`GET ${X}`]: info(test({ state: 'ended', got_out: false, here: false })) })
    expect(await within(dialog).findByText('Somebody did not get out during the last test.')).toBeInTheDocument()
    await waitFor(() => expect(within(dialog).getByLabelText(TICK)).toBeDisabled())                      // the form hears of it one render later
  })

  it('an API without it still says how to try it', async () => {
    const { dialog } = await form({ [`GET ${X}`]: new Response(JSON.stringify({ detail: 'Not Found' }), { status: 404 }) })
    expect(await within(dialog).findByText(/unplug them from the controller, and leave/)).toBeInTheDocument()
  })

  it('is not offered before it was tried on a real controller: only the way by hand', async () => {
    const { dialog } = await form({ [`GET ${X}`]: info(null, { on: false, may_start: false }) })
    expect(await within(dialog).findByText('A lockdown cannot be tried from this app yet.')).toBeInTheDocument()
    expect(within(dialog).getByText(/unplug them from the controller, and leave/)).toBeInTheDocument()
    expect(within(dialog).queryByRole('button', { name: /Lock it down/ })).not.toBeInTheDocument()
    expect(within(dialog).getByLabelText(TICK)).toBeEnabled()
  })

  it('at a door in use: their own admin allows it, the installer asks for that', async () => {
    const user = userEvent.setup()
    const record = { id: 'r1', door_id: 'd1', jurisdiction: 'PA', lock_type: 'strike_fail_secure', lock_type_label: 'Strike', failure_state: 'fail_secure', egress: 'Lever', exit_path: 'mechanical',
      exit_path_label: 'By its own hardware', special_locking: 'none', fire_release: 'none_present', rex_checked: true, contact_checked: true, exit_power_off: true, exit_controller_off: true, exit_lockdown: true,
      exit_lockdown_how: 'Tried Dec 23, 3:42 PM EST with a lockdown test of 60 s: Ann got out; the door opened 12 s into it', reader_ul_verified: false, ahj_reference: 'P', installer: 'Ann', license: null,
      notes: '', signed_by: 'Ann', signed_at: '2026-12-23T15:00:00Z', voided_at: null } as unknown as DoorCommissioning['record']
    const served: DoorCommissioning = { door_id: 'd1', door: 'Lobby', in_service: true, why: '', record }
    const partner = await form({ [`GET ${X}`]: info(null, { in_use: true, needs_consent: true }), [`GET ${S}/doors/d1/commissioning`]: [record] }, meWith(TECH_A), served)
    expect(within(partner.dialog).getByText(/the door opened 12 s into it/)).toBeInTheDocument()
    await user.click(within(partner.dialog).getByText('Try a lockdown at this door'))
    expect(await within(partner.dialog).findByText(/Ask one of the organization’s own admins/)).toBeInTheDocument()
    expect(within(partner.dialog).queryByRole('button', { name: /Lock it down/ })).not.toBeInTheDocument()
    partner.unmount()
    let now = info(null, { in_use: true, may_allow: true })
    const own = await form({ [`GET ${X}`]: () => now, [`POST ${X}/allow`]: () => { now = { ...now, allowed_until: new Date(Date.now() + 3_600_000).toISOString() }; return now },
      [`GET ${S}/doors/d1/commissioning`]: [record] }, meWith(OWNER), served)
    await user.click(await within(own.dialog).findByRole('button', { name: 'Allow it for an hour' }))
    expect(await within(own.dialog).findByText(/Your installer may try a lockdown at this door until/)).toBeInTheDocument()
    expect(within(own.dialog).getByRole('button', { name: 'Lock it down for 60 seconds' })).toBeInTheDocument()   // or they do it themselves
  })
})

describe('PINs that a door does not take (ENT-10)', () => {
  it('are named at the door', async () => {
    app('/doors', { [`GET ${S}/lockdowns`]: [], [`GET ${S}/doors`]: [{ ...door('d1', 'Lobby'), pin_problem: 'Its reader takes PINs of at most 4 digits' }, { ...door('d2', 'Side'), pin_problem: null }] })
    expect(await screen.findAllByText('Some PINs do not work here')).toHaveLength(1)
    expect(screen.getByText('Its reader takes PINs of at most 4 digits.')).toBeInTheDocument()
  })
})
