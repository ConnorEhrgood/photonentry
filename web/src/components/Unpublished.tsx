import { createContext, useContext, useEffect } from 'react'
import { Link } from 'react-router-dom'
import { SAVED_EVENT } from '../api/client'
import type { Changes } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import { useTenant } from '../auth/TenantContext'
import { useLoad } from '../lib/useLoad'

/** What GET /tenants/{id}/changes says, for the pages under the layout. Null: not known (yet), or the person may not publish. */
export const ChangesContext = createContext<Changes | null>(null)

/** Whether taking access away reaches the doors without a publish (the API's CUTS_AT_ONCE; on unless it says otherwise). */
export const useCutsAtOnce = (): boolean => useContext(ChangesContext)?.cuts_at_once ?? true

/** The sites with changes nobody has published, asked again after everything the app saves. */
export function useChanges(): Changes | null {
  const { api } = useAuth()
  const { current, can } = useTenant()
  const allowed = !!current && can('entry.config.manage')
  const found = useLoad(() => (allowed ? api.get<Changes>(`/tenants/${current!.id}/changes`) : Promise.resolve(null)), [api, current?.id, allowed])
  const { reload } = found
  useEffect(() => {
    if (!allowed) return
    const again = () => void reload()
    window.addEventListener(SAVED_EVENT, again)
    return () => window.removeEventListener(SAVED_EVENT, again)
  }, [allowed, reload])
  return found.data
}

const PARTS: Record<string, string> = {
  access: 'access groups and hours', holidays: 'holidays', doors: 'doors', people: 'people and their cards', intercoms: 'intercoms',
  time_zone: 'the time zone', settings: 'something that cannot be published as it is',
}

/** How many sites the banner names before the rest fold away. */
export const FEW = 2

/** On every page, until it is published: which sites have changes that are not at the doors, and what they are about (audit ENT-6). */
export function UnpublishedBanner({ changes }: { changes: Changes }) {
  const { path } = useTenant()
  const waiting = changes.sites.filter((s) => s.unpublished.length > 0)
  if (waiting.length === 0) return null
  const say = (s: Changes['sites'][number]) => (
        <p key={s.site_id}>
          {s.published_at === null ? <><strong>{s.site} has not been published yet</strong>: its doors have no settings from here.</>
            : <><strong>Unpublished changes at {s.site}</strong>: {s.unpublished.map((p) => PARTS[p] ?? p).join(', ')}. The doors don’t have them until someone publishes.</>}
          {' '}<Link to={path(`/access?site=${s.site_id}`)}>Publish from Access</Link>
        </p>
  )
  // An organization with many sites would otherwise find its pages under a screenful of these.
  const more = waiting.slice(FEW)
  return (
    <div className="ph-banner ph-banner-warning pe-unpublished" role="status">
      {waiting.slice(0, FEW).map(say)}
      {more.length > 0 && <details><summary>And {more.length} more {more.length === 1 ? 'site' : 'sites'} with changes to publish</summary>{more.map(say)}</details>}
    </div>
  )
}
