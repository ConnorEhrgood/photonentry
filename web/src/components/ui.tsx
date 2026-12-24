import { useEffect, useRef, useState, type KeyboardEvent as KeyboardEventOf, type MouseEvent as MouseEventOf, type ReactNode } from 'react'

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), summary, iframe, [tabindex]:not([tabindex="-1"])'

/** The behavior every dialog has: it takes the focus when it opens and gives it back when it closes, Tab stays inside it, Escape closes it (only the one on
 * top, if two are open), and a click beside it closes it too, unless something in it was typed or changed: that click would throw it away. */
function useDialog(onClose: () => void) {
  const dialog = useRef<HTMLDivElement>(null)
  const touched = useRef(false)
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null
    dialog.current?.focus()
    return () => before?.focus?.()
  }, [])
  useEffect(() => {
    const onTop = () => [...document.querySelectorAll('[role="dialog"][aria-modal="true"]')].at(-1) === dialog.current
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && onTop()) onClose() }
    // A button that had the focus and is gone ("Delete" became "Yes, delete") leaves the browser to go on from its place, which can be out of the dialog
    // when it was the last thing in it: then the focus comes back in.
    const onFocus = (e: FocusEvent) => {
      if (!dialog.current || !onTop() || dialog.current.contains(e.target as Node)) return
      (dialog.current.querySelector<HTMLElement>(FOCUSABLE) ?? dialog.current).focus()
    }
    document.addEventListener('keydown', onKey)
    document.addEventListener('focusin', onFocus)
    return () => { document.removeEventListener('keydown', onKey); document.removeEventListener('focusin', onFocus) }
  }, [onClose])
  const onKeyDown = (e: KeyboardEventOf<HTMLDivElement>) => {
    if (e.key !== 'Tab' || !dialog.current) return
    const all = [...dialog.current.querySelectorAll<HTMLElement>(FOCUSABLE)]
    const first = all[0], last = all[all.length - 1]
    const at = document.activeElement
    if (e.shiftKey ? at === first || at === dialog.current : at === last) { e.preventDefault(); (e.shiftKey ? last : first).focus() }
  }
  return {
    backdrop: { onMouseDown: (e: MouseEventOf<HTMLDivElement>) => { if (e.target === e.currentTarget && !touched.current) onClose() } },
    box: { ref: dialog, tabIndex: -1, role: 'dialog', 'aria-modal': true, onKeyDown, onInput: () => { touched.current = true } },
  }
}

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  const dialog = useDialog(onClose)
  return (
    <div className="ph-modal-backdrop" {...dialog.backdrop}>
      <div {...dialog.box} className={`ph-modal${wide ? ' ph-modal-wide' : ''}`} aria-label={title}>
        <div className="ph-modal-header">
          <h2>{title}</h2>
          <button className="ph-btn ph-btn-ghost ph-btn-sm" onClick={onClose} aria-label="Close">✕</button>
        </div>
        {children}
      </div>
    </div>
  )
}

export const ErrorText = ({ children }: { children: ReactNode }) => (children ? <p className="ph-error" role="alert">{children}</p> : null)

/** A page whose data did not load: what it was, why, and a way to ask again without losing the page. */
export function LoadFailed({ title, error, retry }: { title: string; error: string; retry: () => void }) {
  return (
    <>
      <PageHeader title={title} />
      <ErrorText>{error}</ErrorText>
      <button className="ph-btn ph-btn-secondary" onClick={retry}>Try again</button>
    </>
  )
}

/** "1 door", "3 doors". */
export const count = (n: number, one: string, many = `${one}s`): string => `${n} ${n === 1 ? one : many}`

/** `as="h2"` for a page that sits under a tabbed hub (Settings, Platform), whose own title is the h1. */
export function PageHeader({ title, children, as: Heading = 'h1' }: { title: string; children?: ReactNode; as?: 'h1' | 'h2' }) {
  // Under a tab the tab already says it; keep the heading for screen readers, show it only when there are actions to put beside it.
  if (Heading === 'h2' && !children) return <h2 className="ph-sr-only">{title}</h2>
  return (
    <div className="ph-page-header">
      <Heading>{title}</Heading>
      <div className="ph-actions">{children}</div>
    </div>
  )
}

export function Loading({ what }: { what: string }) {
  return <p className="ph-hint">Loading {what}…</p>
}

/** The state of a person's access or an organization, as a word plus color (never color alone). */
export function StatusBadge({ tone, children }: { tone: 'ok' | 'info' | 'warning' | 'error'; children: ReactNode }) {
  return <span className={`ph-badge ph-badge-${tone}`}>{children}</span>
}

/** A page whose feature is not built yet says so plainly, and says when it arrives and what it will show. */
export function NotYet({ title, arrives, children, as }: { title: string; arrives: string; children: ReactNode; as?: 'h1' | 'h2' }) {
  return (
    <>
      <PageHeader title={title} as={as} />
      <div className="ph-empty pe-notyet">
        <p><StatusBadge tone="info">Not built yet</StatusBadge> <span className="ph-hint">Planned for {arrives}</span></p>
        {children}
      </div>
    </>
  )
}

/** A button that asks before it acts (destructive or far-reaching actions: lockdown, removing a door). */
export function ConfirmButton({ label, confirm, onConfirm, danger, small, disabled }: {
  label: string; confirm: string; onConfirm: () => void | Promise<void>; danger?: boolean; small?: boolean; disabled?: boolean
}) {
  const [asking, setAsking] = useState(false)
  // In a list, the first step is quiet (a list of red buttons shouts); the red is kept for the step that acts. A page-level action stays red.
  const cls = small ? 'ph-btn ph-btn-ghost ph-btn-sm' : `ph-btn${danger ? ' ph-btn-danger' : ' ph-btn-secondary'}`
  if (!asking) return <button className={cls} disabled={disabled} onClick={() => setAsking(true)}>{label}</button>
  return (
    <span className="pe-confirm" role="group" aria-label={confirm}>
      <span>{confirm}</span>
      <button className={`ph-btn${danger ? ' ph-btn-danger' : ''} ph-btn-sm`} onClick={() => { setAsking(false); void onConfirm() }}>Yes</button>
      <button className="ph-btn ph-btn-ghost ph-btn-sm" onClick={() => setAsking(false)}>No</button>
    </span>
  )
}
