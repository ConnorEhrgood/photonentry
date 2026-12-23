import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Lockdown, LockdownDoor, Me } from '../api/types'
import { App } from '../App'
import { meWith, OPERATOR, renderApp, VIEWER } from '../test/helpers'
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
    const now = lk({ doors: [at(1, 'Lobby', 'done', gone), at(3, 'Dock', 'sent', gone), at(4, 'Gym', 'left')], released: [out(at(2, 'Side', 'expired', gone)), out(at(5, 'Hall', 'expired', gone), false)] })
    app('/doors', { [`GET ${S}/lockdowns`]: [now], [`GET ${T}/lockdowns/active`]: [now],
      [`POST ${S}/lockdown/release`]: new Response(JSON.stringify({ detail: { code: 'already_released', detail: 'Released already' } }), { status: 409 }) })
    expect(await screen.findByText('Confirmed, but its controller went offline 10 minutes ago: nobody knows how it is now')).toBeInTheDocument()
    expect(screen.getByText('Not locked down: its controller went offline 10 minutes ago. It is sent when it is back')).toBeInTheDocument()
    expect(screen.getByText('STILL LOCKED DOWN: its controller went offline 10 minutes ago. The release is sent when it is back')).toBeInTheDocument()
    expect(screen.getByText('Release not confirmed: its controller went offline 10 minutes ago. The release is sent when it is back')).toBeInTheDocument()
    expect(screen.getByText('Not locked down any more')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Lock down Gym again' })).toBeInTheDocument()
    const banner = screen.getByText(/is locked down/, { selector: 'strong' }).closest('p')!
    expect(banner).toHaveTextContent('Main office is locked down, 1 door NOT locked down, 1 door not confirmed yet, 1 door confirmed by a controller that is offline now, Side, Hall: release not confirmed yet: Threat.')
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
