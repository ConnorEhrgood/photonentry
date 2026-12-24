import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route, Routes } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import type { Door, Intercom } from '../api/types'
import { App } from '../App'
import { meWith, OPERATOR, OWNER, renderApp } from '../test/helpers'

const T = '/tenants/t1'
const S = `${T}/sites/s1`
const SITES = [{ id: 's1', slug: 'cw-main', name: 'Main office', address: '', timezone: 'America/New_York' }]
const DOORS: Door[] = [
  { id: 'd1', name: 'Main entrance', controller_id: 'c1', controller_door: 'door1', access_time_s: 7, open_too_long_s: 30, pre_alarm_s: 5, unlock_schedule_id: null },
  { id: 'd2', name: 'Side door', controller_id: 'c1', controller_door: 'door2', access_time_s: 7, open_too_long_s: 30, pre_alarm_s: 5, unlock_schedule_id: null },
]
const ic = (o: Partial<Intercom> = {}): Intercom => ({ id: 'i1', name: 'Front intercom', door_id: 'd1', door: 'Main entrance', model: 'S532', mac: '0C:11:05:AA:BB:CC',
  relay_address: '', relay_target: '10.152.0.20:8742', sip_server: 'vox.example', sip_port: 5061, sip_transport: 'tls', sip_user: 'door-101',
  sip_password_set: true, vox_station_id: '', sip_synced_at: null, last_fetch_at: null, last_fetch_ip: '', ...o })
const SETUP = { provision_url: 'https://link.entry.photonind.com/provision/v1/tok/', unlock_code: '#', admin_user: 'admin', admin_password: 'pw-admin' }
const app = (routes: Record<string, unknown>, me = meWith(OWNER)) => renderApp(<Routes><Route path="*" element={<App />} /></Routes>, {
  route: '/doors', me, routes: { [`GET ${T}/sites`]: SITES, [`GET ${S}/doors`]: DOORS, [`GET ${S}/schedules`]: [],
    [`GET ${T}/integrations/vox/stations`]: () => new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 }), ...routes },
})

describe('Intercoms', () => {
  it('adds one, then shows what to type into it', async () => {
    const user = userEvent.setup()
    let list: Intercom[] = []
    let setupNow = SETUP
    const { calls } = app({
      [`GET ${S}/intercoms`]: () => list,
      [`POST ${S}/intercoms`]: () => { list = [ic({ door_id: 'd2', door: 'Side door' })]; return list[0] },
      [`GET ${S}/intercoms/i1/setup`]: () => setupNow,
      [`POST ${S}/intercoms/i1/rotate`]: () => { setupNow = { ...SETUP, provision_url: 'https://prov.example/provision/v1/new/' }; return ic({ awaiting_new_settings: true }) },
    })
    expect(await screen.findByText('No intercoms at this site.')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Add an intercom' }))
    const dialog = screen.getByRole('dialog', { name: 'Add an intercom' })
    expect(within(dialog).getByRole('button', { name: 'Save' })).toBeDisabled()
    await user.type(within(dialog).getByLabelText('Name'), 'Front intercom')
    await user.selectOptions(within(dialog).getByLabelText('Door'), 'd2')
    await user.selectOptions(within(dialog).getByLabelText('Akuvox model'), 'X915V2')
    await user.type(within(dialog).getByLabelText(/MAC address/), '0c:11:05:aa:bb:cc')
    await user.type(within(dialog).getByLabelText('Server'), 'vox.example')
    await user.type(within(dialog).getByLabelText('User'), 'door-101')
    await user.type(within(dialog).getByLabelText('Password'), 'sip-secret')
    await user.click(within(dialog).getByRole('button', { name: 'Save' }))
    // A new intercom opens its setup values straight away.
    const setup = await screen.findByRole('dialog', { name: 'Set up Front intercom' })
    expect(await within(setup).findByText(SETUP.provision_url)).toBeInTheDocument()
    expect(within(setup).getByText('#')).toBeInTheDocument()
    expect(within(setup).getByText('pw-admin')).toBeInTheDocument()
    // New secrets (audit ENT-B-2): the dialog shows the new address.
    await user.click(within(setup).getByRole('button', { name: 'Make new secrets' }))
    await user.click(within(setup).getByRole('button', { name: 'Yes' }))
    expect(await within(setup).findByText('https://prov.example/provision/v1/new/')).toBeInTheDocument()
    expect(calls.find((c) => c.path.endsWith('/rotate'))?.body).toEqual({ leaked: false })
    expect(calls.find((c) => c.method === 'POST')?.body).toEqual({ name: 'Front intercom', door_id: 'd2', model: 'X915V2', mac: '0c:11:05:aa:bb:cc',
      sip_server: 'vox.example', sip_port: 5061, sip_transport: 'tls', sip_user: 'door-101', sip_password: 'sip-secret', relay_address: '', own_network: false })
    await user.click(within(setup).getByRole('button', { name: 'Done' }))
    expect(screen.getByText('Waiting for the intercom')).toBeInTheDocument()
  })

  it('changes one without resending its SIP password, and removes one', async () => {
    const user = userEvent.setup()
    let list = [ic({ last_fetch_at: new Date().toISOString() })]
    const { calls } = app({
      [`GET ${S}/intercoms`]: () => list,
      [`PATCH ${S}/intercoms/i1`]: () => { list = [ic({ name: 'Lobby intercom' })]; return list[0] },
      [`DELETE ${S}/intercoms/i1`]: () => { list = []; return null },
    })
    expect(await screen.findByText('Front intercom')).toBeInTheDocument()
    expect(screen.getByText(/^Set up /)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Change' }))
    const dialog = screen.getByRole('dialog', { name: 'Change Front intercom' })
    expect(within(dialog).getByLabelText('Password')).toHaveAttribute('placeholder', 'Unchanged')
    await user.clear(within(dialog).getByLabelText('Name'))
    await user.type(within(dialog).getByLabelText('Name'), 'Lobby intercom')
    await user.click(within(dialog).getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Lobby intercom')).toBeInTheDocument()
    const patch = calls.find((c) => c.method === 'PATCH')?.body as Record<string, unknown>
    expect(patch.name).toBe('Lobby intercom')
    expect(patch).not.toHaveProperty('sip_password')
    await user.click(screen.getByRole('button', { name: 'Remove' }))
    await user.click(within(screen.getByRole('group', { name: /Remove\?/ })).getByRole('button', { name: 'Yes' }))
    expect(await screen.findByText('No intercoms at this site.')).toBeInTheDocument()
  })

  it('says when the controller has not reported its address, and when a request fails', async () => {
    const user = userEvent.setup()
    app({
      [`GET ${S}/intercoms`]: [ic({ relay_target: '' })],
      [`GET ${S}/intercoms/i1/setup`]: () => new Response(JSON.stringify({ detail: 'Not allowed' }), { status: 403 }),
    })
    expect(await screen.findByText(/has not said where the intercom reaches it/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Setup values' }))
    expect(await within(screen.getByRole('dialog')).findByText(/Not allowed/)).toBeInTheDocument()
  })

  it('with PhotonVox connected, a door station gives the intercom its phone account', async () => {
    const user = userEvent.setup()
    let list: Intercom[] = [ic()]
    const { calls } = app({
      [`GET ${S}/intercoms`]: () => list,
      [`GET ${T}/integrations/vox/stations`]: [{ id: 'ds-1', name: 'Front door', site_id: null, extension: '901' }],
      [`PATCH ${S}/intercoms/i1`]: () => { list = [ic({ vox_station_id: 'ds-1' })]; return list[0] },
    })
    await user.click(await screen.findByRole('button', { name: 'Change' }))
    const dialog = screen.getByRole('dialog', { name: 'Change Front intercom' })
    expect(within(dialog).getByLabelText('Server')).toBeInTheDocument()
    await user.selectOptions(await within(dialog).findByLabelText('Door station in PhotonVox'), 'ds-1')
    expect(within(dialog).queryByLabelText('Server')).not.toBeInTheDocument()
    expect(within(dialog).getByText(/comes from PhotonVox/)).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Save' }))
    await screen.findByText('Front intercom')
    const patch = calls.find((c) => c.method === 'PATCH')?.body as Record<string, unknown>
    expect(patch.vox_station_id).toBe('ds-1')
    for (const k of ['sip_server', 'sip_user', 'sip_password', 'sip_port']) expect(patch).not.toHaveProperty(k)
  })

  it('says when PhotonVox cannot list its door stations, and still lets the account be typed', async () => {
    const user = userEvent.setup()
    app({ [`GET ${S}/intercoms`]: [ic()],
      [`GET ${T}/integrations/vox/stations`]: () => new Response(JSON.stringify({ detail: { code: 'vox_refused', detail: 'PhotonVox could not be reached' } }), { status: 502 }) })
    await user.click(await screen.findByRole('button', { name: 'Change' }))
    expect(await screen.findByText(/can’t be listed right now/)).toBeInTheDocument()
    expect(screen.getByLabelText('Server')).toBeInTheDocument()
  })

  it('a simulated intercom (the demo\'s) says so to Photon staff', async () => {
    app({ [`GET ${S}/intercoms`]: [ic({ simulated: true })] })
    expect(await screen.findByText('Simulated')).toBeInTheDocument()
  })

  it('stops an address someone saw at once, and says what is still to do by hand (audit ENT-12)', async () => {
    const user = userEvent.setup()
    let now = ic({ last_fetch_at: new Date().toISOString(), own_network: false })
    let setupNow: Record<string, unknown> = SETUP
    let refuse = true
    const { calls } = app({
      [`GET ${S}/intercoms`]: () => [now], [`GET ${S}/intercoms/i1/setup`]: () => setupNow,
      [`POST ${S}/intercoms/i1/rotate`]: () => {
        if (refuse) { refuse = false; return new Response(JSON.stringify({ detail: { code: 'not_fetched_yet', detail: 'The intercom has not fetched its last new secrets yet.' } }), { status: 409 }) }
        now = { ...now, awaiting_new_settings: true, address_to_type: true, sip_seen_at: '2026-12-22T10:00:00Z' }
        setupNow = { ...SETUP, provision_url: 'https://prov.example/provision/v1/new/', admin_password: 'pw-after', admin_password_before: 'pw-admin' }
        return now
      },
    })
    expect(await screen.findByText('Network not confirmed')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Setup values' }))
    const setup = screen.getByRole('dialog', { name: 'Set up Front intercom' })
    await user.click(await within(setup).findByRole('button', { name: 'Make new secrets' }))
    await user.click(within(setup).getByRole('button', { name: 'Yes' }))
    expect(await within(setup).findByText('The intercom has not fetched its last new secrets yet.')).toBeInTheDocument()
    await user.click(within(setup).getByRole('button', { name: 'Someone may have seen it' }))
    await user.click(within(setup).getByRole('button', { name: 'Cancel' }))
    await user.click(within(setup).getByRole('button', { name: 'Someone may have seen it' }))
    await user.type(within(setup).getByLabelText(/Its new phone password/), 'sip-new')
    await user.click(within(setup).getByRole('button', { name: 'Stop the old address now' }))
    expect(await within(setup).findByText(/Its old address no longer works/)).toBeInTheDocument()
    expect(within(setup).getByText(/change it at the phone system/)).toBeInTheDocument()
    expect(await within(setup).findByText('https://prov.example/provision/v1/new/')).toBeInTheDocument()
    expect(within(setup).getByText('pw-admin')).toBeInTheDocument()                    // what its web page takes until then
    expect(within(setup).getByText('pw-after')).toBeInTheDocument()
    expect(calls.filter((c) => c.path.endsWith('/rotate')).pop()?.body).toEqual({ leaked: true, sip_password: 'sip-new' })
    await user.click(within(setup).getByRole('button', { name: 'Done' }))
    expect(await screen.findByText('Type its new address in')).toBeInTheDocument()
    expect(screen.getByText('Change its phone password')).toBeInTheDocument()
  })

  it('sends a door station’s password change to PhotonVox', async () => {
    const user = userEvent.setup()
    app({ [`GET ${S}/intercoms`]: [ic({ vox_station_id: 'ds-1', sip_seen_at: '2026-12-22T10:00:00Z', own_network: true })], [`GET ${S}/intercoms/i1/setup`]: SETUP })
    await user.click(await screen.findByRole('button', { name: 'Setup values' }))
    const setup = screen.getByRole('dialog')
    expect(await within(setup).findByText(/make a new one for this door station in PhotonVox/)).toBeInTheDocument()
    await user.click(within(setup).getByRole('button', { name: 'Someone may have seen it' }))
    expect(within(setup).queryByLabelText(/Its new phone password/)).not.toBeInTheDocument()
    expect(screen.queryByText('Network not confirmed')).not.toBeInTheDocument()
  })

  it('is switched to HTTPS step by step, and says where it is (audit ENT-B-2)', async () => {
    const user = userEvent.setup()
    let list = [ic({ relay_tls: 'off', relay_tls_state: 'off' }), ic({ id: 'i2', name: 'Second', relay_tls: 'on', relay_tls_state: 'intercom' }),
      ic({ id: 'i3', name: 'Third', relay_tls: 'pinned', relay_tls_state: 'used', relay_key_was_readable: true })]
    const { calls } = app({ [`GET ${S}/intercoms`]: () => list,
      [`PATCH ${S}/intercoms/i1`]: () => { list = [ic({ relay_tls: 'pinned', relay_tls_state: 'controller' }), ...list.slice(1)]; return list[0] } })
    expect(await screen.findByText('HTTPS: waiting for the intercom')).toBeInTheDocument()
    expect(screen.getByText('HTTPS')).toBeInTheDocument()
    expect(screen.getByText('Make new secrets: its key was readable before HTTPS')).toBeInTheDocument()
    await user.click(screen.getAllByRole('button', { name: 'Change' })[0])
    const dialog = screen.getByRole('dialog', { name: 'Change Front intercom' })
    await user.click(within(dialog).getByText('Advanced'))
    const how = within(dialog).getByLabelText('Connection to the door’s controller')
    expect(within(dialog).getByText(/can read the key that opens the door/)).toBeInTheDocument()
    await user.selectOptions(how, 'on')
    expect(within(dialog).getByText(/Not tried on a real intercom yet/)).not.toHaveTextContent(/cannot fetch its settings/)
    await user.selectOptions(how, 'pinned')
    expect(within(dialog).getByText(/Not tried on a real intercom yet/)).toHaveTextContent(/if its list is wrong, it cannot fetch its settings any more/)
    await user.click(within(dialog).getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('HTTPS: waiting for the controller')).toBeInTheDocument()
    expect(calls.find((c) => c.method === 'PATCH')?.body).toMatchObject({ relay_tls: 'pinned' })
  })

  it('operators do not see intercoms', async () => {
    app({}, meWith(OPERATOR))
    expect(await screen.findByText('Main entrance')).toBeInTheDocument()
    expect(screen.queryByText('Intercoms')).not.toBeInTheDocument()
  })
})
