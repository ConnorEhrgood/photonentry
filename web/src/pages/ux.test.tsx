import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { App } from '../App'
import type { Cardholder, Controller } from '../api/types'
import { FEW } from '../components/Unpublished'
import { Modal } from '../components/ui'
import { fromSiteInput, siteInput, siteVisit } from '../lib/format'
import { did, windows } from '../lib/words'
import { DOOR_USER, ME, meWith, OPERATOR, OWNER, renderApp, TECH_A, VIEWER } from '../test/helpers'
import { ApiError, NO_ANSWER_TO_CHANGE, type Api } from '../api/client'
import { LOCKDOWN_POLL_MS } from '../components/Lockdown'
import { LOST_AFTER, outcome } from '../lib/command'
import { MOST } from './People'

const SITES = [{ id: 's1', slug: 'cw-main', name: 'Main office', address: '', timezone: 'America/New_York' }]
const T = '/tenants/t1'
const app = (route: string, routes: Record<string, unknown> = {}, me = ME) => renderApp(<Routes><Route path="*" element={<App />} /></Routes>, { route, me, routes: { [`GET ${T}/sites`]: SITES, ...routes } })
const person = (i: number, o: Partial<Cardholder> = {}): Cardholder => ({ id: `h${i}`, name: `Person ${i}`, ref: `E-${i}`, email: '', person_id: null, suspended: false, valid_from: null, valid_to: null, groups: [], ...o }) as Cardholder
afterEach(() => vi.useRealTimers())

describe('an organization with no sites yet', () => {
  for (const [page, routes] of [['overview', { [`GET ${T}/controllers`]: [], [`GET ${T}/alerts`]: [] }], ['doors', {}], ['access', {}], ['events', {}], ['visitors', {}], ['setup', {}]] as const) {
    it(`${page}: says what a site is, and where to add one`, async () => {
      app(`/${page}`, { ...routes, [`GET ${T}/sites`]: [] })
      expect(await screen.findByText(/no sites yet\. A site is a building or an address with doors/)).toBeInTheDocument()
      expect(screen.getByRole('link', { name: 'Add a site in Manage organization' })).toHaveAttribute('href', expect.stringMatching(/^https?:\/\//))
      expect(screen.getByRole('heading', { level: 1 })).toBeInTheDocument()
    })
  }
})

describe('times are the site’s, wherever the reader is', () => {
  it('turns the site’s clock into the moment, on both sides of a clock change', () => {
    expect(fromSiteInput('2026-12-28T09:00', 'America/New_York').toISOString()).toBe('2026-12-28T14:00:00.000Z')
    expect(fromSiteInput('2026-12-28T09:00', 'America/Los_Angeles').toISOString()).toBe('2026-12-28T17:00:00.000Z')
    expect(fromSiteInput('2026-07-01T09:00', 'America/New_York').toISOString()).toBe('2026-07-01T13:00:00.000Z')
    expect(fromSiteInput('2026-11-01T08:00', 'America/New_York').toISOString()).toBe('2026-11-01T13:00:00.000Z')
    for (const zone of ['America/New_York', 'Asia/Kolkata', 'UTC']) expect(fromSiteInput(siteInput(Date.UTC(2026, 11, 24, 2, 5), zone), zone).toISOString()).toBe('2026-12-24T02:05:00.000Z')
    expect(siteVisit('2026-12-24T14:00:00Z', 'America/New_York')).toBe('Thu, Dec 24, 9:00 AM EST')
  })
  it('a pass is sent, and listed, in the site’s time', async () => {
    // A site no test machine's own clock agrees with.
    const far = [{ ...SITES[0], timezone: 'Pacific/Honolulu' }]
    const user = userEvent.setup()
    const { calls } = app('/visitors', { [`GET ${T}/sites`]: far, [`GET ${T}/sites/s1/passes`]: [{ id: 'p1', visitor_name: 'Vera', visitor_email: null, group_id: 'g', group: 'Lobby', valid_from: '2026-12-24T19:00:00Z',
      valid_to: '2026-12-25T03:00:00Z', state: 'upcoming', host: 'Fay', created_at: '', emailed: false, link: '', revoked_by: null }],
      [`GET ${T}/sites/s1/visitor-groups`]: [{ id: 'g', name: 'Lobby' }], [`POST ${T}/sites/s1/passes`]: (b: unknown) => ({ id: 'p2', visitor_name: 'Zoe', state: 'upcoming', pin: '123456', link: 'https://x/pass/1', group: 'Lobby', host: 'Fay', ...(b as object) }) })
    expect(await screen.findByText(/Thu, Dec 24, 9:00 AM HST to Thu, Dec 24, 5:00 PM HST/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Make a pass' }))
    await user.type(await screen.findByLabelText('Visitor’s name'), 'Zoe')
    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-12-28T09:00' } })
    fireEvent.change(screen.getByLabelText('Until'), { target: { value: '2026-12-28T17:00' } })
    expect(screen.getByText(/These are the times at Main office/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Make the pass' }))
    await waitFor(() => expect(calls.find((c) => c.method === 'POST')?.body).toMatchObject({ valid_from: '2026-12-28T19:00:00.000Z', valid_to: '2026-12-29T03:00:00.000Z' }))
  })
  it('the export starts on the site’s day, not on the UTC one', async () => {
    vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-12-24T01:30:00Z') })      // 8:30 PM on the 23rd in New York
    const user = userEvent.setup()
    app('/events', { [`GET ${T}/sites/s1/events`]: [], [`GET ${T}/sites/s1/doors`]: [] })
    await user.click(await screen.findByRole('button', { name: 'Export' }))
    expect(await screen.findByLabelText('From')).toHaveValue('2026-12-23')
    expect(screen.getByLabelText('To')).toHaveValue('2026-12-23')
  })
})

describe('no group is open to visitors', () => {
  const none = { [`GET ${T}/sites/s1/passes`]: [], [`GET ${T}/sites/s1/visitor-groups`]: [] }
  it('tells an admin what to tick, with the way there', async () => {
    const user = userEvent.setup()
    app('/visitors', none)
    await user.click(await screen.findByRole('button', { name: 'Make a pass' }))
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByRole('link', { name: 'Access' })).toHaveAttribute('href', expect.stringContaining('/access?site=s1'))
    expect(screen.getByText(/Visitors’ passes may use this group/)).toBeInTheDocument()
  })
  it('tells the front desk whom to ask', async () => {
    const user = userEvent.setup()
    app('/visitors', none, meWith(OPERATOR))
    await user.click(await screen.findByRole('button', { name: 'Make a pass' }))
    expect(await screen.findByText(/Ask an admin of your organization/)).toBeInTheDocument()
  })
})

describe('people', () => {
  const base = { [`GET ${T}/sites/s1/groups`]: [], [`GET ${T}/members`]: [], [`GET ${T}/cardholders/h1/credentials`]: [] }
  it('trying again after a half-done Add changes the same person: never a second one', async () => {
    const user = userEvent.setup()
    let fail = true
    const { calls } = app('/people', { ...base, [`GET ${T}/cardholders`]: [], [`POST ${T}/cardholders`]: person(1, { name: 'Zed' }), [`PATCH ${T}/cardholders/h1`]: person(1, { name: 'Zed' }),
      [`PUT ${T}/cardholders/h1/groups`]: () => (fail ? new Response('{"detail":"The groups could not be saved."}', { status: 500 }) : person(1, { name: 'Zed' })) })
    await user.click(await screen.findByRole('button', { name: 'Add a person' }))
    await user.type(screen.getByLabelText('Name'), 'Zed')
    await user.click(screen.getByRole('button', { name: 'Add' }))
    expect(await screen.findByText('The groups could not be saved.')).toBeInTheDocument()
    fail = false
    await user.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(2))
    expect(calls.filter((c) => c.method === 'POST')).toHaveLength(1)
  })
  it('a double click adds one person, and the page says so', async () => {
    const user = userEvent.setup()
    const { calls } = app('/people', { ...base, [`GET ${T}/cardholders`]: [], [`POST ${T}/cardholders`]: person(1, { name: 'Dee' }), [`PUT ${T}/cardholders/h1/groups`]: person(1, { name: 'Dee' }) })
    await user.click(await screen.findByRole('button', { name: 'Add a person' }))
    await user.type(screen.getByLabelText('Name'), 'Dee')
    await user.dblClick(screen.getByRole('button', { name: 'Add' }))
    expect(await screen.findByText(/Dee was added\. Give them a card or a PIN below/)).toBeInTheDocument()
    expect(calls.filter((c) => c.method === 'POST')).toHaveLength(1)
  })
  it('never says there are no access groups while they are still loading', async () => {
    const user = userEvent.setup()
    let give = (_: unknown) => {}
    app('/people', { ...base, [`GET ${T}/cardholders`]: [], [`GET ${T}/sites/s1/groups`]: () => new Promise((r) => { give = r }) })
    await user.click(await screen.findByRole('button', { name: 'Add a person' }))
    expect(screen.getByText('Loading the access groups…')).toBeInTheDocument()
    expect(screen.queryByText(/No access groups yet/)).not.toBeInTheDocument()
    await act(async () => give([{ id: 'g1', name: 'Staff', rules: [] }]))
    expect(await screen.findByLabelText('Staff')).toBeInTheDocument()
  })
  it('thousands of people: the first ones, how many more there are, and Find reaches all of them', async () => {
    const user = userEvent.setup()
    app('/people', { ...base, [`GET ${T}/cardholders`]: Array.from({ length: MOST + 50 }, (_, i) => person(i)) })
    expect(await screen.findByText(`Showing ${MOST} of ${MOST + 50} people. Type a name, reference or email in Find to see the rest.`)).toBeInTheDocument()
    expect(screen.getAllByRole('row')).toHaveLength(MOST + 1)
    await user.type(screen.getByLabelText('Find'), `E-${MOST + 49}`)
    expect(await screen.findByText(`Person ${MOST + 49}`)).toBeInTheDocument()
    expect(screen.queryByText(/^Showing/)).not.toBeInTheDocument()
    await user.type(screen.getByLabelText('Find'), 'zzz')
    expect(screen.getByText(/Nobody matches/)).toBeInTheDocument()
  })
  it('somebody whose card still works although it should not is never below the cut', async () => {
    app('/people', { ...base, [`GET ${T}/cardholders`]: Array.from({ length: MOST + 50 }, (_, i) => person(i, i === MOST + 20 ? { doors: 'waiting' } : i === MOST + 30 ? { access_lost_at: '2026-12-20T00:00:00Z' } : {})) })
    expect(await screen.findByText(/^Showing 200 of 250 people, first the 2 that need someone\./)).toBeInTheDocument()
    expect(screen.getAllByRole('row').slice(1, 4).map((r) => within(r).getAllByRole('cell')[0].textContent)).toEqual([`Person ${MOST + 20}`, `Person ${MOST + 30}`, 'Person 0'])
  })
  it('a card that could not be turned off is said to be on, not left without a word', async () => {
    const user = userEvent.setup()
    const card = { id: 'k1', kind: 'card', card_format: 'h10301', card_facility: 7, hint: '…213', enabled: true, valid_from: null, valid_to: null }
    app('/people', { ...base, [`GET ${T}/cardholders`]: [person(1)], [`GET ${T}/cardholders/h1`]: person(1), [`GET ${T}/cardholders/h1/credentials`]: [card],
      [`PATCH ${T}/cardholders/h1/credentials/k1`]: () => { throw new TypeError('Failed to fetch') }, [`DELETE ${T}/cardholders/h1/credentials/k1`]: () => new Response('{"detail":"Not now."}', { status: 503 }) }, meWith(OWNER))
    await user.click(await screen.findByRole('button', { name: 'Person 1' }))
    await user.click(await screen.findByRole('button', { name: 'Turn off' }))
    expect(await screen.findByText(`This card may still open doors. ${NO_ANSWER_TO_CHANGE}`)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Remove' }))
    await user.click(screen.getByRole('button', { name: 'Yes' }))
    expect(await screen.findByText('This card may still open doors. Not now.')).toBeInTheDocument()
  })
})

describe('unpublished changes at many sites', () => {
  it('names the first ones and folds the rest away, so the page stays in reach', async () => {
    const sites = Array.from({ length: 30 }, (_, i) => ({ site_id: `s${i}`, site: `Site ${i}`, published_at: '2026-12-01T00:00:00Z', unpublished: ['people'] }))
    app('/people', { [`GET ${T}/changes`]: { cuts_at_once: true, sites }, [`GET ${T}/cardholders`]: [], [`GET ${T}/sites/s1/groups`]: [] })
    const more = await screen.findByText(`And ${30 - FEW} more sites with changes to publish`)
    const folded = more.closest('details')!
    expect(folded.open).toBe(false)
    expect(within(folded).getAllByRole('link', { hidden: true })).toHaveLength(30 - FEW)
  })
})

describe('the overview left open', () => {
  it('asks again by itself, and says so when it cannot', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const seen = new Date().toISOString()
    const c = { id: 'c1', site_id: 's1', name: 'Front desk', state: 'claimed', device: { model: 'A1610', serial: 'X' }, inventory: { doors: [] }, settings: { latest: 1, applied: 1, error: '', current: true }, last_seen: seen, health: {} } as unknown as Controller
    let answer: () => unknown = () => [c]
    app('/overview', { [`GET ${T}/controllers`]: () => answer(), [`GET ${T}/alerts`]: [], [`GET ${T}/sites/s1/doors`]: [] })
    expect(await screen.findByText('Online')).toBeInTheDocument()
    answer = () => [{ ...c, last_seen: new Date(Date.now() - 600_000).toISOString() }]
    await act(async () => { await vi.advanceTimersByTimeAsync(31_000) })
    expect(await screen.findByText(/Offline, last seen/)).toBeInTheDocument()
    // Back from another tab: at once.
    answer = () => [c]
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); await vi.advanceTimersByTimeAsync(100) })
    expect(await screen.findByText('Online')).toBeInTheDocument()
    answer = () => new Response('{"detail":"Down."}', { status: 503 })
    await act(async () => { await vi.advanceTimersByTimeAsync(31_000) })
    expect(await screen.findByText(/could not be refreshed: what you see may be out of date/)).toBeInTheDocument()
    expect(screen.getByText('Front desk')).toBeInTheDocument()
  })
})

describe('the connection is lost', () => {
  const away = () => { throw new TypeError('Failed to fetch') }
  const lk = { id: 'l1', site_id: 's1', site: 'Main office', whole_site: true, reason: 'Threat', source: 'app', started_by: 'A Op', started_at: new Date().toISOString(), active: true, ended_at: null, ended_by: null, end_reason: null, doors: [] }
  it('after a door was asked to open: a blink changes nothing, and otherwise nobody says that it stayed shut', async () => {
    const lost = () => { throw new ApiError(0, 'x') }
    const get = (...answers: (() => unknown)[]) => ({ get: async () => (answers.length > 1 ? answers.shift()! : answers[0])() }) as unknown as Api
    const no = async () => {}
    const open = () => ({ done: true, ok: true, error: '', expires_at: '' })
    expect(await outcome(get(lost, lost, open), '/x', no)).toMatchObject({ ok: true, known: true })
    let asked = 0
    expect(await outcome(get(() => { asked++; return lost() }), '/x', no)).toEqual({ ok: false, known: false, why: 'the connection was lost before its controller answered' })
    expect(asked).toBe(LOST_AFTER)
    await expect(outcome(get(() => { throw new ApiError(403, 'No.') }), '/x', no)).rejects.toThrow('No.')
  })
  it('during a lockdown: the banner says that it may be old news', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let answer: () => unknown = () => [lk]
    app('/events', { [`GET ${T}/lockdowns/active`]: () => answer(), [`GET ${T}/sites/s1/events`]: [] })
    expect(await screen.findByRole('alert')).toHaveTextContent('Main office is locked down')
    expect(screen.getByRole('alert')).not.toHaveTextContent('out of date')
    answer = away
    await act(async () => { await vi.advanceTimersByTimeAsync(LOCKDOWN_POLL_MS + 1000) })
    expect(await screen.findByRole('alert')).toHaveTextContent(/This may be out of date.*Main office is locked down/)
  })
  it('the Doors page says when it cannot tell whether there is a lockdown', async () => {
    app('/doors', { [`GET ${T}/sites/s1/doors`]: [], [`GET ${T}/sites/s1/schedules`]: [], [`GET ${T}/sites/s1/lockdowns`]: away, [`GET ${T}/sites/s1/commissioning`]: null })
    expect(await screen.findByText(/We can’t check for a lockdown right now/)).toBeInTheDocument()
  })
})

describe('trouble somewhere else', () => {
  const c = (id: string, site_id: string, seen: string) => ({ id, site_id, name: id, state: 'claimed', device: { model: 'A1610', serial: id }, inventory: { doors: [] }, settings: { latest: 1, applied: 1, error: '', current: true }, last_seen: seen, health: {} })
  it('the overview of a quiet site names the other sites that need someone, and goes there', async () => {
    const user = userEvent.setup()
    app('/overview', { [`GET ${T}/sites`]: [...SITES, { ...SITES[0], id: 's2', slug: 'annex', name: 'Annex' }], [`GET ${T}/controllers`]: [c('one', 's1', new Date().toISOString()), c('two', 's2', '2026-01-01T00:00:00Z')],
      [`GET ${T}/alerts`]: [], [`GET ${T}/sites/s1/doors`]: [], [`GET ${T}/sites/s2/doors`]: [] })
    expect(await screen.findByText('1 other site needs someone:')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Annex' }))
    expect(await screen.findByRole('button', { name: 'two' })).toBeInTheDocument()
  })
  it('a partner sees the customers that need someone first, and can find one by name', async () => {
    const user = userEvent.setup()
    const tenants = Array.from({ length: 12 }, (_, i) => ({ ...TECH_A, id: `t${i + 1}`, name: `Customer ${String(i + 1).padStart(2, '0')}` }))
    const routes = Object.fromEntries(tenants.flatMap((t) => [[`GET /tenants/${t.id}/controllers`, t.id === 't9' ? [c('x', 's', '2026-01-01T00:00:00Z')] : []], [`GET /tenants/${t.id}/lockdowns/active`, []], [`GET /tenants/${t.id}/changes`, { cuts_at_once: true, sites: [] }]]))
    app('/customers', routes, meWith(...tenants))
    const names = () => screen.getAllByRole('row').slice(1).map((r) => within(r).getAllByRole('cell')[0].textContent)
    await screen.findByLabelText('Find')
    expect(names().slice(0, 2)).toEqual(['Customer 09', 'Customer 01'])
    await user.type(screen.getByLabelText('Find'), '12')
    expect(names()).toEqual(['Customer 12'])
  })
})

describe('a page that did not load', () => {
  it('keeps its name and offers to try again', async () => {
    const user = userEvent.setup()
    let down = true
    app('/doors', { [`GET ${T}/sites/s1/doors`]: () => (down ? new Response('oops', { status: 500 }) : []), [`GET ${T}/sites/s1/schedules`]: [], [`GET ${T}/sites/s1/lockdowns`]: [], [`GET ${T}/sites/s1/commissioning`]: null })
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 1, name: 'Doors' })).toBeInTheDocument()
    down = false
    await user.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('No doors at Main office yet.')).toBeInTheDocument()
  })
})

describe('setting up more doors at a site that has some', () => {
  const ctl = { id: 'c1', site_id: 's1', name: 'Front desk', state: 'claimed', device: { model: 'A1610', serial: 'X' }, inventory: { doors: [{ token: 'door1', name: 'Door 1', access_points: [] }, { token: 'door2', name: 'Door 2', access_points: [] }] },
    settings: { latest: 1, applied: 1, error: '', current: true }, last_seen: null, health: {} }
  const template = { key: 'gate', name: 'Gate', description: 'A gate.', note: '', holidays: '', options: [], slots: [{ key: 'gate', name: 'Vehicle gate', hint: '', required: true }], schedules: [], groups: [] }
  const start = async (doors: object[]) => {
    const user = userEvent.setup()
    app('/setup', { [`GET ${T}/controllers`]: [ctl], 'GET /templates': [template], [`GET ${T}/sites/s1/doors`]: doors })
    await user.click(await screen.findByRole('button', { name: 'Next: choose a template' }))
    await user.click(await screen.findByRole('radio', { name: /Gate/ }))
    await user.click(screen.getByRole('button', { name: 'Next: which door is which' }))
  }
  it('suggests a door that is still free, never one that is set up already', async () => {
    await start([{ id: 'd1', name: 'Main', controller_id: 'c1', controller_door: 'door1' }])
    expect(await screen.findByLabelText('Vehicle gate')).toHaveValue('c1|door2')
  })
  it('with every door set up already, says what to do instead', async () => {
    await start([{ id: 'd1', name: 'Main', controller_id: 'c1', controller_door: 'door1' }, { id: 'd2', name: 'Side', controller_id: 'c1', controller_door: 'door2' }])
    expect(await screen.findByText(/go back to step 1 and add another controller/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create the doors, schedules and groups' })).toBeDisabled()
  })
})

describe('holidays', () => {
  const access = { [`GET ${T}/sites/s1/groups`]: [], [`GET ${T}/sites/s1/schedules`]: [], [`GET ${T}/sites/s1/doors`]: [], [`GET ${T}/controllers`]: [], [`GET ${T}/sites/s1/holidays`]: { days: [{ day: '2027-01-01', name: 'New Year’s Day' }] } }
  it('keep what was typed when the day could not be saved', async () => {
    const user = userEvent.setup()
    app('/access', { ...access, [`PUT ${T}/sites/s1/holidays`]: () => new Response('{"detail":"Not now."}', { status: 500 }) })
    fireEvent.change(await screen.findByLabelText('Day'), { target: { value: '2027-03-29' } })
    await user.type(screen.getByLabelText('Name'), 'Spring break')
    await user.click(screen.getByRole('button', { name: 'Add the day' }))
    expect(await screen.findByText('Not now.')).toBeInTheDocument()
    expect(screen.getByLabelText('Name')).toHaveValue('Spring break')
  })
  it('say so when a year is already there', async () => {
    const user = userEvent.setup()
    const { calls } = app('/access', { ...access, 'GET /holidays/us-business/2027': [{ day: '2027-01-01', name: 'New Year’s Day' }] })
    const year = await screen.findByLabelText('Year')
    await user.clear(year)
    await user.type(year, '2027')
    await user.click(screen.getByRole('button', { name: 'Add that year’s holidays' }))
    expect(await screen.findByText('All of the 2027 holidays are already in the list.')).toBeInTheDocument()
    expect(calls.some((c) => c.method === 'PUT')).toBe(false)
  })
})

describe('words', () => {
  it('says hours the American way', () => {
    expect(windows([{ days: ['mo', 'tu', 'we'], start: '08:00', end: '18:30' }, { days: ['sa'], start: '12:00', end: '24:00' }])).toBe('Mon–Wed 8:00 AM – 6:30 PM; Sat noon – midnight')
    expect(windows([{ days: ['mo', 'tu', 'we', 'th', 'fr', 'sa', 'su'], start: '00:00', end: '24:00' }])).toBe('Every day, all day')
  })
  it('says what was done, never the action’s own name', () => {
    expect(['cardholder.add', 'site.publish', 'schedule.change', 'intercom.remove', 'holidays.change', 'console_token.revoke', 'door.access'].map(did)).toEqual(
      ['Added a person', 'Published a site’s settings', 'Changed a schedule', 'Removed an intercom', 'Changed the holidays', 'Revoked a PhotonConsole key', 'Asked a door to open, from the app'])
    expect(did('controller.disable')).toBe('Took a controller out of service')
    expect(['door.access_refused', 'site.lockdown_refused'].map(did)).toEqual(['Refused: asked a door to open, from the app', 'Refused: started a lockdown'])
    expect(did('something_new.happened_here')).toBe('Something new: happened here')
  })
  it('names the door user’s role, and what to do without a role or a card', async () => {
    app('/settings/team', { [`GET ${T}/members`]: [{ person_id: 'm', name: 'Dana', email: '', role: 'door_user', scope: { sites: ['s1'] }, source: 'direct', pending: false }] })
    expect(await screen.findByText('Door user (opens doors with the app)')).toBeInTheDocument()
    expect(screen.getByText('1 site')).toBeInTheDocument()
  })
  it('a page outside the role has a heading and says whom to ask', async () => {
    app('/people', {}, meWith(VIEWER))
    expect(await screen.findByRole('heading', { level: 1, name: 'Not in your role' })).toBeInTheDocument()
    expect(screen.getByText(/ask an owner or admin/)).toBeInTheDocument()
  })
  it('a door user nobody connected yet reads what to ask for', async () => {
    app('/', { [`GET ${T}/my/doors`]: { linked: false, doors: [] } }, meWith(DOOR_USER))
    expect(await screen.findByText(/Nobody at Cedar Works has connected your account to your card or PIN yet/)).toBeInTheDocument()
  })
})

describe('a dialog', () => {
  const show = (onClose = vi.fn()) => { renderApp(<Modal title="Test" onClose={onClose}><input aria-label="First" /><button>Last</button></Modal>, { bare: true, routes: {} }); return onClose }
  it('keeps Tab inside it, both ways', async () => {
    const user = userEvent.setup()
    show()
    await user.click(screen.getByRole('button', { name: 'Last' }))
    await user.tab()
    expect(screen.getByRole('button', { name: 'Close' })).toHaveFocus()
    await user.tab({ shift: true })
    expect(screen.getByRole('button', { name: 'Last' })).toHaveFocus()
  })
  it('fetches back a focus that landed on the page behind, and Escape closes only the dialog on top', async () => {
    const user = userEvent.setup()
    const lower = vi.fn(), upper = vi.fn()
    renderApp(<><button>Behind</button><Modal title="Lower" onClose={lower}><input aria-label="One" /></Modal><Modal title="Upper" onClose={upper}><input aria-label="Two" /></Modal></>, { bare: true, routes: {} })
    act(() => screen.getByRole('button', { name: 'Behind' }).focus())
    expect(screen.getByRole('dialog', { name: 'Upper' })).toContainElement(document.activeElement as HTMLElement)
    await user.keyboard('{Escape}')
    expect(upper).toHaveBeenCalledTimes(1)
    expect(lower).not.toHaveBeenCalled()
  })
  it('a click beside it closes it, but not once something was typed', async () => {
    const user = userEvent.setup()
    const onClose = show()
    const beside = document.querySelector('.ph-modal-backdrop')!
    await user.type(screen.getByLabelText('First'), 'x')
    fireEvent.mouseDown(beside)
    expect(onClose).not.toHaveBeenCalled()
    await user.keyboard('{Escape}')
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})
