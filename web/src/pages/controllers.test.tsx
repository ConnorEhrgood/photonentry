import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route, Routes } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import type { Controller, DoorCommissioning, SiteCommissioning } from '../api/types'
import { App } from '../App'
import { blockers } from '../lib/signoff'
import { meWith, OPERATOR, OWNER, renderApp } from '../test/helpers'

/** The buttons and the sign-off question that the controller side of the December 2026 audit needs (branch audit/entry-door): ENT-1, ENT-5, ENT-7. */
const T = '/tenants/t1'
const S = `${T}/sites/s1`
const SITES = [{ id: 's1', slug: 'a', name: 'Main office', address: '', timezone: 'UTC' }]
const door = (id: string, name: string, controller = 'c1', at = 'door1') => ({ id, name, controller_id: controller, controller_door: at, access_time_s: 7, open_too_long_s: 30, pre_alarm_s: 5, unlock_schedule_id: null })
const ctl = (o: Partial<Controller> = {}): Controller => ({ id: 'c1', site_id: 's1', name: 'Front desk', state: 'claimed', device: { model: 'A1610' }, warning: null,
  inventory: { doors: [{ token: 'door1', name: 'Door 1', access_points: [] }, { token: 'door2', name: 'Door 2', access_points: [] }] },
  settings: { latest: 1, applied: 1, error: '', current: true }, last_seen: new Date().toISOString(), health: {}, ...o })
const app = (route: string, routes: Record<string, unknown>, me = meWith(OWNER)) => renderApp(<Routes><Route path="*" element={<App />} /></Routes>, { route, me,
  routes: { [`GET ${T}/sites`]: SITES, [`GET ${S}/schedules`]: [], [`GET ${S}/lockdowns`]: [], [`GET ${S}/intercoms`]: [], [`GET ${T}/licenses`]: { kinds: {}, licenses: [] }, ...routes } })

describe('a controller that leaves service (ENT-5)', () => {
  it('is taken out, and is said to be wiped only after a plain warning', async () => {
    const user = userEvent.setup()
    let now = ctl()
    const { calls } = app('/overview', { [`GET ${T}/controllers`]: () => [now], [`GET ${S}/doors`]: [door('d1', 'Lobby')],
      [`PATCH ${T}/controllers/c1`]: (b: unknown) => { now = (b as { wiped?: boolean }).wiped ? ctl({ state: 'disabled' }) : ctl({ state: 'retiring', warning: 'This controller cannot be reached, so it still opens its doors.' }); return now } })
    await user.click(await screen.findByRole('button', { name: 'Front desk' }))
    const dialog = screen.getByRole('dialog', { name: 'Front desk' })
    expect(within(dialog).getByRole('button', { name: 'Replace it' })).toBeDisabled()                 // no other one here
    await user.click(within(dialog).getByRole('button', { name: 'Take out of service' }))
    expect(calls.some((c) => c.method === 'PATCH')).toBe(false)                                        // it asks first
    await user.click(within(screen.getByRole('group', { name: /Nobody’s card opens its doors after that/ })).getByRole('button', { name: 'Yes' }))
    expect(await within(dialog).findByText('This controller cannot be reached, so it still opens its doors.')).toBeInTheDocument()
    expect(within(dialog).getByText(/its doors go on opening for every card it has, and nobody is told/)).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'It is wiped' }))
    await user.click(within(screen.getByRole('group', { name: /reset to factory settings or destroyed/ })).getByRole('button', { name: 'Yes' }))
    expect(await within(dialog).findByRole('button', { name: 'Back in service' })).toBeInTheDocument()
    expect(calls.filter((c) => c.method === 'PATCH').map((c) => c.body)).toEqual([{ in_service: false }, { in_service: false, wiped: true }])
    await user.click(within(dialog).getByRole('button', { name: 'Back in service' }))
    await user.click(within(screen.getByRole('group', { name: /back in service\?/ })).getByRole('button', { name: 'Yes' }))
    expect(calls.pop()?.method).toBe('GET')
    expect(calls.filter((c) => c.method === 'PATCH').pop()?.body).toEqual({ in_service: true })
  })

  it('is replaced: every door says where it is wired now', async () => {
    const user = userEvent.setup()
    let refuse = true
    const { calls } = app('/overview', { [`GET ${T}/controllers`]: [ctl(), ctl({ id: 'c2', name: 'New one' }), ctl({ id: 'c3', name: 'Gone', state: 'disabled' })],
      [`GET ${S}/doors`]: [door('d1', 'Lobby'), door('d2', 'Side', 'c1', 'door2')],
      [`POST ${T}/controllers/c1/replace`]: () => { if (refuse) { refuse = false; return new Response(JSON.stringify({ detail: { code: 'locked_down', detail: 'A door of this controller is locked down' } }), { status: 409 }) } return {} } })
    await user.click(await screen.findByRole('button', { name: 'Front desk' }))
    const dialog = screen.getByRole('dialog', { name: 'Front desk' })
    await user.click(within(dialog).getByRole('button', { name: 'Replace it' }))
    expect(within(within(dialog).getByLabelText('The new controller')).getAllByRole('option').map((o) => o.textContent)).toEqual(['New one'])
    await user.selectOptions(await within(dialog).findByLabelText('Lobby is now wired to'), 'door2')
    await user.selectOptions(within(dialog).getByLabelText('Side is now wired to'), 'door2')
    expect(within(dialog).getByRole('button', { name: 'Replace it now' })).toBeDisabled()              // two doors on one
    await user.selectOptions(within(dialog).getByLabelText('Side is now wired to'), 'door1')
    await user.click(within(dialog).getByLabelText(/reset to factory settings or destroyed/))
    for (const wait of [true, false]) {
      await user.click(within(dialog).getByRole('button', { name: 'Replace it now' }))
      await user.click(within(screen.getByRole('group', { name: /Each one needs a new sign-off/ })).getByRole('button', { name: 'Yes' }))
      if (wait) expect(await within(dialog).findByText('A door of this controller is locked down')).toBeInTheDocument()
    }
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(calls.filter((c) => c.method === 'POST').pop()?.body).toEqual({ by: 'c2', doors: { d1: 'door2', d2: 'door1' }, wiped: true })
  })

  it('says when the new one has too few doors, and nothing of it to people who may not', async () => {
    const user = userEvent.setup()
    const first = app('/overview', { [`GET ${T}/controllers`]: [ctl(), ctl({ id: 'c2', name: 'Small', inventory: null })], [`GET ${S}/doors`]: [door('d1', 'Lobby')] })
    await user.click(await screen.findByRole('button', { name: 'Front desk' }))
    await user.click(screen.getByRole('button', { name: 'Replace it' }))
    expect(await screen.findByText('The new controller has 0 free door(s) for 1.')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    first.unmount()
    app('/overview', { [`GET ${T}/controllers`]: [ctl()], [`GET ${S}/doors`]: [] }, meWith(OPERATOR))
    expect(await screen.findByText('Front desk')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Front desk' })).not.toBeInTheDocument()
  })
})

describe('during a lockdown of some doors (ENT-7)', () => {
  const lk = { id: 'l1', site_id: 's1', site: 'Main office', whole_site: false, reason: 'Threat', source: 'app', started_by: 'A Op', started_at: new Date().toISOString(), active: true,
    ended_at: null, ended_by: null, end_reason: null, doors: [{ door_id: 'd1', door: 'Lobby', state: 'done', error: '' }], skipped: [] as unknown[] }
  const doors = [door('d1', 'Lobby'), door('d2', 'Side', 'c1', 'door2')]

  it('locks down more doors, with a reason', async () => {
    const user = userEvent.setup()
    const { calls } = app('/doors', { [`GET ${S}/doors`]: doors, [`GET ${S}/lockdowns`]: [lk], [`GET ${S}/commissioning`]: null, [`POST ${S}/lockdown`]: { lockdown: lk, commands: [] } }, meWith(OPERATOR))
    await user.click(await screen.findByRole('button', { name: 'Lock down more doors' }))
    const dialog = screen.getByRole('dialog', { name: 'Lock down more doors at Main office' })
    expect(within(dialog).queryByLabelText('Lobby')).not.toBeInTheDocument()                           // it is in the lockdown already
    await user.click(within(dialog).getByLabelText('Side'))
    expect(within(dialog).getByRole('button', { name: 'Lock down now' })).toBeDisabled()
    await user.type(within(dialog).getByLabelText('Why'), 'It moved to the side door')
    await user.click(within(dialog).getByRole('button', { name: 'Lock down now' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(calls.find((c) => c.method === 'POST')?.body).toEqual({ on: true, reason: 'It moved to the side door', door_ids: ['d2'] })
    expect(screen.queryByRole('button', { name: 'Emergency open' })).not.toBeInTheDocument()            // owners only
  })

  it('an owner opens a locked-down door once, told what that means', async () => {
    const user = userEvent.setup()
    const { calls } = app('/doors', { [`GET ${S}/doors`]: doors, [`GET ${S}/lockdowns`]: [lk], [`GET ${S}/commissioning`]: null, [`POST ${T}/doors/d1/action`]: { id: 'x1' },
      [`GET ${T}/commands/x1`]: { done: true, ok: true, error: '', expires_at: new Date(Date.now() + 9000).toISOString() } })
    await user.click(await screen.findByRole('button', { name: 'Emergency open' }))
    const ask = screen.getByRole('group', { name: /Open Lobby once, during the lockdown\? It is out of the lockdown for 7 seconds/ })
    expect(ask).toHaveTextContent('a valid card works too. Then it locks down again. Recorded with your name.')
    expect(calls.some((c) => c.method === 'POST')).toBe(false)
    await user.click(within(ask).getByRole('button', { name: 'Yes' }))
    expect(await screen.findByText('Lobby: open for 7 seconds.')).toBeInTheDocument()
    expect(calls.find((c) => c.method === 'POST')?.body).toEqual({ action: 'access', override_lockdown: true })
  })
})

describe('how people leave, on the sign-off (ENT-1, ENT-8)', () => {
  const PATHS = { mechanical: 'The door’s own hardware opens it', power_cut: 'A button cuts the lock’s power directly', controller: 'A button works through the controller' }
  const d: DoorCommissioning = { door_id: 'd1', door: 'Lobby', in_service: false, why: 'never', record: null }
  const choices: SiteCommissioning = { jurisdiction: 'PA', state_from_address: 'PA', required_license: {}, fire_test_days: 90, exit_paths: PATHS,
    lock_types: { strike_fail_secure: 'Strike', maglock: 'Magnetic lock' }, special_locking: { none: 'None', sensor_release: 'Sensor release' }, doors: [d] }

  it('must be answered, blocks a door that must not pass, and is sent', async () => {
    const user = userEvent.setup()
    const { calls } = app('/doors', { [`GET ${S}/doors`]: [door('d1', 'Lobby')], [`GET ${S}/commissioning`]: choices, [`POST ${S}/doors/d1/commissioning`]: { ...d, settings: 'updated' } })
    await user.click(await screen.findByRole('button', { name: 'Lobby: commission' }))
    const dialog = screen.getByRole('dialog', { name: 'Commission Lobby' })
    const sign = within(dialog).getByRole('button', { name: 'Sign and put in service' })
    await user.click(sign)
    expect(within(dialog).getByText(/Say how people leave through this door/)).toBeInTheDocument()
    expect(calls.some((c) => c.method === 'POST')).toBe(false)
    await user.click(within(dialog).getByLabelText(PATHS.controller))
    expect(within(dialog).getByText('This door may not go into service:')).toBeInTheDocument()
    expect(within(dialog).getByText(/lets nobody out when the controller is off or locked down/)).toBeInTheDocument()
    expect(sign).toBeDisabled()
    await user.click(within(dialog).getByLabelText(PATHS.mechanical))
    expect(sign).toBeEnabled()
    await user.selectOptions(within(dialog).getByLabelText('Lock type'), 'maglock')
    expect(sign).toBeDisabled()                                                                        // a magnet holds against the lever
    await user.selectOptions(within(dialog).getByLabelText('Lock type'), 'strike_fail_secure')
    await user.click(sign)
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true))
    expect(calls.find((c) => c.method === 'POST')?.body).toMatchObject({ exit_path: 'mechanical', lock_type: 'strike_fail_secure', exit_lockdown: false })
  })

  it('lets a vehicle gate say that nobody leaves through it', async () => {
    const user = userEvent.setup()
    const { calls } = app('/doors', { [`GET ${S}/doors`]: [door('d1', 'Lobby')], [`GET ${S}/commissioning`]: { ...choices, lock_types: { ...choices.lock_types, gate_operator: 'Gate operator' } },
      [`GET ${S}/doors/d1/lockdown-test`]: { test: null, seconds: 60, in_use: false, may_start: true, needs_consent: false, may_allow: false, allowed_until: null },
      [`POST ${S}/doors/d1/commissioning`]: { ...d, settings: 'updated' } })
    await user.click(await screen.findByRole('button', { name: 'Lobby: commission' }))
    const dialog = screen.getByRole('dialog', { name: 'Commission Lobby' })
    expect(within(dialog).queryByLabelText(/Nobody leaves through it/)).not.toBeInTheDocument()          // only for a gate
    await user.selectOptions(within(dialog).getByLabelText('Lock type'), 'gate_operator')
    expect(within(dialog).getAllByLabelText(/People can leave/)).toHaveLength(3)
    expect(await within(dialog).findByText(/To try a lockdown at this door/)).toBeInTheDocument()
    await user.click(within(dialog).getByLabelText(/Nobody leaves through it/))
    expect(within(dialog).queryByText(/To try a lockdown at this door/)).not.toBeInTheDocument()
    expect(within(dialog).queryByLabelText(/People can leave/)).not.toBeInTheDocument()                  // nothing to have tried
    await user.selectOptions(within(dialog).getByLabelText('Lock type'), 'strike_fail_secure')
    expect(within(dialog).getAllByLabelText(/People can leave/)).toHaveLength(3)
    await user.click(within(dialog).getByRole('button', { name: 'Sign and put in service' }))
    expect(within(dialog).getByText(/Say how people leave through this door/)).toBeInTheDocument()        // it is no gate after all
    await user.selectOptions(within(dialog).getByLabelText('Lock type'), 'gate_operator')
    await user.click(within(dialog).getByRole('button', { name: 'Sign and put in service' }))
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true))
    expect(calls.find((c) => c.method === 'POST')?.body).toMatchObject({ exit_path: '', lock_type: 'gate_operator' })
  })

  it('knows every door that must not pass', () => {
    const ok = { lock_type: 'strike_fail_secure', failure_state: 'fail_secure', special_locking: 'none', fire_release: 'none_present', fire_tested_on: '', exit_path: 'mechanical' }
    const now = Date.parse('2026-12-23T12:00:00Z')
    const said = (o: Partial<typeof ok>) => blockers({ ...ok, ...o }, choices, now)
    expect(said({})).toEqual([])
    expect(said({ lock_type: 'maglock', failure_state: 'fail_safe', special_locking: 'sensor_release', fire_release: 'tested', fire_tested_on: '2026-12-01', exit_path: 'power_cut' })).toEqual([])
    expect(said({ failure_state: 'fail_safe' })[0]).toMatch(/contradict/)
    expect(said({ lock_type: 'maglock', exit_path: 'power_cut' }).join()).toMatch(/A magnetic lock is fail-safe.*needs a fire release.*does not open a fail-secure lock/)
    expect(said({ special_locking: 'delayed_egress', exit_path: '' })).toEqual(['A magnetic lock or special locking needs a fire release at this door, tested.'])
    expect(said({ special_locking: 'delayed_egress', fire_release: 'tested', fire_tested_on: '2026-12-01' })[0]).toMatch(/holds the door against its own hardware/)
    expect(said({ fire_release: 'tested', fire_tested_on: '2026-09-24' })).toEqual([])                 // 90 days ago
    expect(said({ fire_release: 'tested', fire_tested_on: '2026-09-22' })[0]).toMatch(/more than 90 days ago/)
    expect(said({ lock_type: 'gate_operator', failure_state: 'fail_safe', exit_path: 'controller' })).toHaveLength(1)
  })

  it('shows on the record, also when nobody recorded it', async () => {
    const user = userEvent.setup()
    const record = { id: 'r1', door_id: 'd1', jurisdiction: 'PA', lock_type: 'strike_fail_secure', lock_type_label: 'Strike', failure_state: 'fail_secure', egress: 'Lever', exit_path: '', exit_path_label: '',
      special_locking: 'none', fire_release: 'none_present', fire_tested_on: null, fire_tested_by: '', rex_checked: true, contact_checked: true, reader_ul_verified: false, ahj_reference: 'P', installer: 'Ann',
      license: null, notes: '', signed_by: 'Ann', signed_at: '2026-11-14T15:00:00Z', voided_at: null, voided_by: null, void_reason: null }
    const shown = { ...choices, doors: [{ ...d, in_service: true, why: '', record }] }
    const first = app('/doors', { [`GET ${S}/doors`]: [door('d1', 'Lobby')], [`GET ${S}/commissioning`]: shown, [`GET ${S}/doors/d1/commissioning`]: [record] })
    await user.click(await screen.findByRole('button', { name: 'Lobby: commissioning record' }))
    expect(within(screen.getByRole('dialog')).getByText(/Not recorded: a lockdown leaves this door alone/)).toBeInTheDocument()
    first.unmount()
    const gate = { ...record, lock_type: 'gate_operator', lock_type_label: 'Gate operator' }
    app('/doors', { [`GET ${S}/doors`]: [door('d1', 'Lobby')], [`GET ${S}/commissioning`]: { ...choices, doors: [{ ...d, in_service: true, why: '', record: gate }] }, [`GET ${S}/doors/d1/commissioning`]: [gate] })
    await user.click(await screen.findByRole('button', { name: 'Lobby: commissioning record' }))
    expect(within(screen.getByRole('dialog')).getByText(/Nobody leaves through it: a vehicle gate/)).toBeInTheDocument()
    expect(within(screen.getByRole('dialog')).queryByText(/signed before this was asked/)).not.toBeInTheDocument()
  })
})
