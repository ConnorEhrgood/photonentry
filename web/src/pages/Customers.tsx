import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { Controller } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import { orgKey, remember, useTenant } from '../auth/TenantContext'
import { ErrorText, Loading, PageHeader, StatusBadge } from '../components/ui'
import { useLoad } from '../lib/useLoad'
import { controllerState } from './Doors'

/** The integrator's first page: every customer of theirs, and whether any of its controllers needs someone. */
export function CustomersPage() {
  const { api } = useAuth()
  const { tenants } = useTenant()
  const [find, setFind] = useState('')
  const all = useLoad(async () => Promise.all(tenants.map(async (t) => {
    try { return { t, controllers: await api.get<Controller[]>(`/tenants/${t.id}/controllers`) } } catch { return { t, controllers: null } }
  })), [api, tenants])
  if (all.error) return <ErrorText>{all.error}</ErrorText>
  if (!all.data) return <Loading what="customers" />
  const trouble = (cs: Controller[] | null) => (cs ?? []).filter((c) => controllerState(c).tone === 'error').length
  // The ones that need someone first, then by name; Find for a long list.
  const shown = all.data.filter(({ t }) => t.name.toLowerCase().includes(find.trim().toLowerCase()))
    .sort((a, b) => Number(trouble(b.controllers) > 0) - Number(trouble(a.controllers) > 0) || a.t.name.localeCompare(b.t.name))
  return (
    <>
      <PageHeader title="Customers" />
      {all.data.length > 10 && (
        <div className="ph-field pe-filter"><label htmlFor="customer-filter">Find</label>
          <input id="customer-filter" className="ph-input" value={find} onChange={(e) => setFind(e.target.value)} placeholder="Customer name" /></div>
      )}
      {shown.length === 0 && <p className="ph-hint">No customer matches “{find}”.</p>}
      <div className="ph-table-wrap">
        <table className="ph-table pe-table">
          <thead><tr><th>Customer</th><th>Controllers</th><th>Need attention</th><th><span className="ph-sr-only">Open</span></th></tr></thead>
          <tbody>
            {shown.map(({ t, controllers }) => {
              const bad = trouble(controllers)
              return (
                <tr key={t.id} className={`ph-edge ph-edge-${controllers === null ? 'warning' : bad ? 'error' : 'ok'}`}>
                  <td className="pe-who" data-label="Customer"><strong>{t.name}</strong>{t.status === 'suspended' && <> <StatusBadge tone="warning">Plan needs attention</StatusBadge></>}</td>
                  <td data-label="Controllers">{controllers === null ? 'Not available' : controllers.length}</td>
                  <td data-label="Attention">{bad ? <StatusBadge tone="error">{bad}</StatusBadge> : <StatusBadge tone="ok">None</StatusBadge>}</td>
                  <td data-label=""><Link className="ph-btn ph-btn-secondary ph-btn-sm" to={`/org/${orgKey(t)}/overview`} onClick={() => remember(t.id)}>Open</Link></td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </>
  )
}
