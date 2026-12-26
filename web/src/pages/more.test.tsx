import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route, Routes } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { App } from '../App'
import { ago, siteTime } from '../lib/format'
import { CredentialBadge } from './People'
import { meWith, OWNER, renderApp, TECH_A, TECH_B } from '../test/helpers'

const T = '/tenants/t1'
const SITES = [{ id: 's1', slug: 'a', name: 'Main office', address: '', timezone: 'UTC' }, { id: 's2', slug: 'b', name: 'Annex', address: '', timezone: 'UTC' }]
const app = (route: string, routes: Record<string, unknown>, me = meWith(OWNER)) =>
  renderApp(<Routes><Route path="*" element={<App />} /></Routes>, { route, me, routes: { [`GET ${T}/sites`]: SITES, ...routes } })

describe('the frame', () => {
  it('switches customer, shows banners, signs out and opens the directory', async () => {
    const user = userEvent.setup()
    const open = vi.spyOn(window, 'open').mockImplementation(() => null)
    const { source } = app('/doors', { [`GET ${T}/sites/s1/doors`]: [], [`GET ${T}/sites/s1/schedules`]: [], 'GET /tenants/t2/sites': SITES,
      'GET /tenants/t2/sites/s1/doors': [], 'GET /tenants/t2/sites/s1/schedules': [] },
    meWith({ ...TECH_A, status: 'suspended' }, { ...TECH_B, expires_at: '2030-01-01T00:00:00Z' }))
    expect(await screen.findByText(/plan needs attention/)).toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText('Customer'), 't2')
    expect(await screen.findByText(/Your access to Birch Co ends/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /Ada Owner/ }))
    await user.click(screen.getByRole('menuitem', { name: 'Manage organization' }))
    expect(open).toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: /Ada Owner/ }))
    await user.click(screen.getByRole('menuitem', { name: 'Sign out' }))
    await waitFor(() => expect(source.signOut).toHaveBeenCalled())
  })

  it('someone with no organization is told so', async () => {
    app('/', {}, meWith())
    expect(await screen.findByText('No access to PhotonEntry yet')).toBeInTheDocument()
  })

  it('pages work on the site picked', async () => {
    const user = userEvent.setup()
    const { calls } = app('/events', { [`GET ${T}/sites/s1/events?limit=200`]: [], [`GET ${T}/sites/s2/events?limit=200`]: [] })
    await user.selectOptions(await screen.findByLabelText('Site'), 's2')
    expect(await screen.findByText(/Nothing has happened at Annex/)).toBeInTheDocument()
    expect(calls.some((c) => c.path.includes('/sites/s2/events'))).toBe(true)
  })
})

describe('people, changed', () => {
  it('edits a person, suspends them, turns a card off and removes it', async () => {
    const user = userEvent.setup()
    const ann = { id: 'h1', name: 'Ann', ref: 'E-1', email: '', person_id: null, suspended: false, valid_from: null, valid_to: null, groups: ['g1'] }
    let creds = [{ id: 'k1', kind: 'card', card_format: 'h10301', card_facility: 7, hint: '…213', enabled: true, valid_from: null, valid_to: null }]
    const { calls } = app('/people', {
      [`GET ${T}/cardholders`]: [ann, ...Array.from({ length: 5 }, (_, i) => ({ ...ann, id: `x${i}`, name: `Other ${i}`, ref: null }))],
      [`GET ${T}/sites/s1/groups`]: [{ id: 'g1', name: 'Staff', rules: [] }], [`GET ${T}/sites/s2/groups`]: [],
      [`PATCH ${T}/cardholders/h1`]: (b: unknown) => ({ ...ann, ...(b as object) }), [`PUT ${T}/cardholders/h1/groups`]: { ...ann, suspended: true },
      [`GET ${T}/cardholders/h1/credentials`]: () => creds,
      [`GET ${T}/cardholders/h1`]: () => ({ ...ann, doors: creds.length ? 'updating' : 'waiting',
        behind: [{ door: 'Back door', site_id: 's1', offline_since: '2026-12-22T19:02:00Z' }, { door: 'Side door', site_id: 's1', offline_since: null }] }),
      [`PATCH ${T}/cardholders/h1/credentials/k1`]: () => { creds = [{ ...creds[0], enabled: false }]; return creds[0] },
      [`DELETE ${T}/cardholders/h1/credentials/k1`]: () => { creds = []; return null },
    })
    expect((await screen.findAllByText('Staff (Main office)')).length).toBe(6)
    await user.type(screen.getByLabelText('Find'), 'other 1')
    expect(screen.queryByRole('button', { name: 'Ann' })).not.toBeInTheDocument()
    await user.clear(screen.getByLabelText('Find'))
    await user.click(screen.getByRole('button', { name: 'Ann' }))
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByText(/facility 7 …213/)).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Turn off' }))
    expect(await within(dialog).findByText('Turned off')).toBeInTheDocument()
    expect(await within(dialog).findByText('Reaching the doors')).toBeInTheDocument()          // turned off, not yet applied at the doors
    const behind = within(dialog).getByRole('list', { name: 'Doors without the change' })              // which doors, and why (audit ENT-9)
    expect(within(behind).getByText(/Back door \(Main office\): not applied, offline since Dec 22, .*:02/)).toBeInTheDocument()
    expect(within(behind).getByText('Side door (Main office): not applied yet')).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Remove' }))
    await user.click(within(dialog).getByRole('button', { name: 'Yes' }))
    expect(await within(dialog).findByText('None yet.')).toBeInTheDocument()
    expect(await within(dialog).findByText('Not at the doors yet')).toBeInTheDocument()
    expect(within(dialog).getByText(/old settings still work there/)).toBeInTheDocument()
    await user.selectOptions(within(dialog).getByLabelText('Format'), 'w34')
    expect(within(dialog).queryByLabelText('Facility code')).not.toBeInTheDocument()
    await user.click(within(dialog).getByLabelText(/Suspended/))
    await user.click(within(dialog).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(calls.find((c) => c.method === 'PATCH' && c.path === `${T}/cardholders/h1`)?.body).toEqual({ name: 'Ann', ref: 'E-1', email: '', suspended: true, person_id: null })
  })

  it('a card number already held is refused with the reason', async () => {
    const user = userEvent.setup()
    const ann = { id: 'h1', name: 'Ann', ref: null, email: '', person_id: null, suspended: false, valid_from: null, valid_to: null, groups: [] }
    app('/people', {
      [`GET ${T}/cardholders`]: [ann], [`GET ${T}/sites/s1/groups`]: [], [`GET ${T}/sites/s2/groups`]: [], [`GET ${T}/cardholders/h1/credentials`]: [],
      [`POST ${T}/cardholders/h1/credentials`]: new Response(JSON.stringify({ detail: { code: 'credential_exists', detail: 'That card or PIN already belongs to someone in this organization' } }), { status: 409 }),
    })
    await user.click(await screen.findByRole('button', { name: 'Ann' }))
    await user.type(screen.getByLabelText('Facility code'), '7')
    await user.type(screen.getByLabelText('Card number'), '10213')
    await user.click(screen.getByRole('button', { name: 'Add the card' }))
    expect(await screen.findByText(/already belongs to someone/)).toBeInTheDocument()
    expect(screen.getByText('No access groups yet: set up a site first.')).toBeInTheDocument()
  })
})

describe('publishing problems', () => {
  it('lists why a site cannot be published', async () => {
    const user = userEvent.setup()
    app('/access', {
      [`GET ${T}/sites/s1/groups`]: [], [`GET ${T}/sites/s1/schedules`]: [], [`GET ${T}/sites/s1/doors`]: [], [`GET ${T}/sites/s1/holidays`]: { days: [] },
      [`GET ${T}/controllers`]: [],
      [`POST ${T}/sites/s1/publish`]: new Response(JSON.stringify({ detail: { code: 'invalid', problems: ['door d: the controller has no door door9'] } }), { status: 422 }),
    })
    await user.click(await screen.findByRole('button', { name: 'Publish to the doors' }))
    expect(await screen.findByText('door d: the controller has no door door9')).toBeInTheDocument()
    expect(screen.getAllByText(/^None yet\./).length).toBe(2)
  })
})

describe('time words', () => {
  it('ago', () => {
    const n = Date.parse('2026-11-13T12:00:00Z')
    expect(ago('2026-11-13T11:59:30Z', n)).toBe('just now')
    expect(ago('2026-11-13T11:30:00Z', n)).toBe('30 minutes ago')
    expect(ago('2026-11-13T06:00:00Z', n)).toBe('6 hours ago')
    expect(ago('2026-11-10T12:00:00Z', n)).toBe('3 days ago')
  })
})

describe('every template in the wizard', () => {
  it('offers the four kinds of site from the API catalog, with each one’s note and options', async () => {
    const { readFileSync } = await import('node:fs')
    const catalog = JSON.parse(readFileSync(`${process.cwd()}/../contract/templates/catalog.json`, 'utf8')) as { key: string; name: string; note: string; options: { label: string }[] }[]
    const user = userEvent.setup()
    renderApp(<Routes><Route path="*" element={<App />} /></Routes>, { route: '/setup', me: meWith(OWNER), routes: {
      [`GET ${T}/sites`]: SITES, [`GET ${T}/controllers`]: [{ id: 'c1', site_id: 's1', name: 'Gate box', state: 'claimed', device: {}, inventory: { doors: [{ token: 'door1', name: 'Door 1', access_points: [] }] },
        settings: { latest: 0, applied: 0, error: '', current: true }, last_seen: null, health: {} }],
      'GET /templates': catalog, [`GET ${T}/sites/s1/doors`]: [],
    } })
    await user.click(await screen.findByRole('button', { name: 'Next: choose a template' }))
    expect((await screen.findAllByRole('radio')).length).toBe(4)
    for (const t of catalog.filter((x) => x.note)) {
      await user.click(screen.getByRole('radio', { name: new RegExp(t.name) }))
      expect(screen.getByText(t.note)).toBeInTheDocument()
      for (const o of t.options) expect(screen.getByLabelText(o.label)).toBeInTheDocument()
    }
    await user.click(screen.getByRole('radio', { name: /Gate/ }))
    await user.click(screen.getByRole('button', { name: 'Next: which door is which' }))
    expect(await screen.findByLabelText('Vehicle gate')).toHaveValue('c1|door1')
    expect(screen.getByLabelText('Pedestrian gate (if there is one)')).toHaveValue('')
  })
})

describe('what needs someone (audit ENT-9)', () => {
  it('lists the site’s open alerts on the overview, in the site’s time', async () => {
    const alert = { id: 'a1', site_id: 's1', kind: 'offline', severity: 'critical', title: 'Front desk is offline', detail: 'Not heard from since then.', since: '2026-12-22T19:02:00Z' }
    app('/overview', { [`GET ${T}/controllers`]: [], [`GET ${T}/sites/s1/doors`]: [],
      [`GET ${T}/alerts`]: [alert, { ...alert, id: 'a2', kind: 'held_open', severity: 'warning', title: 'Gate is held open' }, { ...alert, id: 'a3', site_id: 's2', title: 'Elsewhere' }] })
    expect(await screen.findByText('Front desk is offline')).toBeInTheDocument()
    const list = screen.getByText('Front desk is offline').closest('ul')!
    expect(within(list).getByText('Critical')).toBeInTheDocument()
    expect(within(list).getByText('Warning')).toBeInTheDocument()
    expect(within(list).getAllByText(/since Dec 22/)).toHaveLength(2)
    expect(screen.queryByText('Elsewhere')).not.toBeInTheDocument()
  })
  it('gives times where the doors are', () => {
    expect(siteTime('2026-12-22T19:05:09Z', 'America/New_York', true)).toBe('Dec 22, 2:05:09 PM EST')
    expect(siteTime('2026-12-22T19:05:09Z', 'Mars/Olympus')).toMatch(/^Dec 2/)
  })
})

describe('somebody whose app access ended (audit PID-12)', () => {
  const ann = { id: 'h1', name: 'Ann', ref: null, email: '', person_id: null, suspended: false, valid_from: null, valid_to: null, groups: [], doors: 'current' as const }
  const page = (person: Record<string, unknown>, more: Record<string, unknown> = {}) => app('/people', {
    [`GET ${T}/cardholders`]: [person], [`GET ${T}/sites/s1/groups`]: [], [`GET ${T}/sites/s2/groups`]: [], [`GET ${T}/cardholders/h1/credentials`]: [], ...more })
  const lost = { ...ann, access_lost_at: '2026-12-22T10:00:00Z', access_lost_why: 'app_only' }

  it('asks whether their card goes on, and keeps it', async () => {
    const user = userEvent.setup()
    const { calls } = page(lost, { [`POST ${T}/cardholders/h1/keep`]: ann })
    expect(await screen.findByText('Lost app access: keep their card?')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Ann' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText(/still in this organization in PhotonID/)).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Keep them working' }))
    await waitFor(() => expect(within(dialog).queryByText(/their cards and PINs still work/)).not.toBeInTheDocument())
    expect(calls.some((c) => c.path.endsWith('/keep'))).toBe(true)
  })

  it('or suspends it, and says why PhotonEntry suspended someone itself', async () => {
    const user = userEvent.setup()
    const { calls, unmount } = page({ ...lost, access_lost_why: 'unknown' }, { [`PATCH ${T}/cardholders/h1`]: { ...ann, suspended: true } })
    await user.click(await screen.findByRole('button', { name: 'Ann' }))
    expect(screen.getByText(/not known yet: PhotonID is asked/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Suspend their cards' }))
    await waitFor(() => expect(screen.getByRole('checkbox', { name: /Suspended/ })).toBeChecked())
    expect(calls.find((c) => c.method === 'PATCH')?.body).toEqual({ suspended: true })
    unmount()
    page({ ...ann, suspended: true, suspended_why: 'left' })
    await user.click(await screen.findByRole('button', { name: 'Ann' }))
    expect(screen.getByText('Suspended by PhotonEntry: they left this organization in PhotonID.')).toBeInTheDocument()
  })
})

describe('what a card does at the doors now (audit ENT-15)', () => {
  const holder = { id: 'h1', name: 'Ann', ref: null, email: '', person_id: null, suspended: false, valid_from: null, valid_to: null, groups: ['g1'] }
  const card = { id: 'k1', kind: 'card' as const, card_format: 'w34' as const, card_facility: null, hint: '…1', enabled: true, published: true, valid_from: null, valid_to: null }
  const NOW = Date.parse('2026-12-22T12:00:00Z')
  it.each([
    [{}, {}, 'Works'], [{ published: false }, {}, 'Not published yet'], [{ enabled: false }, {}, 'Turned off'], [{}, { suspended: true }, 'Suspended'],
    [{ valid_to: '2026-12-01T00:00:00Z' }, {}, 'Expired'], [{}, { valid_to: '2026-12-01T00:00:00Z' }, 'Expired'], [{}, { groups: [] }, 'No access group yet'],
    [{ valid_from: '2027-01-01T00:00:00Z' }, {}, 'Not valid yet'],
  ])('%o %o: %s', (c, h, text) => {
    render(<CredentialBadge c={{ ...card, ...c }} holder={{ ...holder, ...h }} now={NOW} />)
    expect(screen.getByText(text)).toBeInTheDocument()
  })
})

describe('the event log as evidence (audit ENT-16)', () => {
  const DOOR = { id: 'd1', name: 'Back door', controller_id: 'c1', controller_door: 'door1', access_time_s: 7, open_too_long_s: 30, pre_alarm_s: 5, unlock_schedule_id: null }
  it('exports a period, for one door if asked, and says why it cannot', async () => {
    const user = userEvent.setup()
    const made = vi.fn(() => 'blob:x')
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: made, revokeObjectURL: vi.fn() }))
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    let refuse = true
    const { calls } = app('/events', { [`GET ${T}/sites/s1/events?limit=200`]: [], [`GET ${T}/sites/s1/doors`]: [DOOR],
      [`GET ${T}/sites/s1/events.csv`]: () => { if (refuse) { refuse = false; return new Response(JSON.stringify({ detail: { code: 'too_many', detail: '60,000 events: choose a shorter period' } }), { status: 422 }) } return new Response('a,b') } })
    await user.click(await screen.findByRole('button', { name: 'Export' }))
    const dialog = screen.getByRole('dialog', { name: 'Export events of Main office' })
    for (const [label, value] of [['From', '2026-12-01'], ['To', '2026-12-21']]) { await user.clear(within(dialog).getByLabelText(label)); await user.type(within(dialog).getByLabelText(label), value) }
    await within(dialog).findByRole('option', { name: 'Back door' })
    await user.click(within(dialog).getByRole('button', { name: 'Export' }))
    expect(await within(dialog).findByText('60,000 events: choose a shorter period')).toBeInTheDocument()
    await user.selectOptions(within(dialog).getByLabelText('Door'), 'd1')
    await user.click(within(dialog).getByRole('button', { name: 'Export' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(calls.pop()?.path).toBe(`${T}/sites/s1/events.csv?from=2026-12-01&to=2026-12-21&door_id=d1`)
    expect(made).toHaveBeenCalled()
    expect(click).toHaveBeenCalled()
    click.mockRestore()
  })

  it('says who can open a door now, and when that is not the whole story', async () => {
    const user = userEvent.setup()
    const who = { door: 'Back door', at: '2026-12-22T19:05:00Z', unlocked: true, locked_down: true, behind: true,
      people: [{ id: 'h1', name: 'Ann', groups: ['Staff', 'Guards'], cards: 2, pins: 1 }, { id: 'h2', name: 'Bob', groups: ['Staff'], cards: 1, pins: 0 }] }
    app('/doors', { [`GET ${T}/sites/s1/doors`]: [DOOR], [`GET ${T}/sites/s1/schedules`]: [], [`GET ${T}/sites/s1/lockdowns`]: [], [`GET ${T}/sites/s1/intercoms`]: [],
      [`GET ${T}/sites/s1/commissioning`]: { jurisdiction: 'ZZ', required_license: {}, lock_types: {}, special_locking: {}, doors: [] }, [`GET ${T}/sites/s1/doors/d1/who`]: who })
    await user.click(await screen.findByRole('button', { name: 'Who can open it' }))
    const dialog = screen.getByRole('dialog', { name: 'Who can open Back door now' })
    expect(await within(dialog).findByText('Staff, Guards')).toBeInTheDocument()
    expect(within(dialog).getByText('2 cards, PIN')).toBeInTheDocument()
    expect(within(dialog).getByText('1 card')).toBeInTheDocument()
    expect(within(dialog).getByText(/2 people/)).toBeInTheDocument()
    for (const t of [/anybody can open it/, /locked down: no card/, /may still get in/]) expect(within(dialog).getByText(t)).toBeInTheDocument()
  })
})
