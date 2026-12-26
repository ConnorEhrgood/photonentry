import { RenewalError } from '../ph-auth/signin'

/** PhotonID could not be reached to renew the session (`RenewalError`): the session is kept, so this is a request to retry, never "signed out". */
export const RENEWAL_FAILED = 'Can’t reach PhotonID to renew your session. Check your connection and try again.'

/** Sent on `window` after every change the API accepted: what the layout shows about unpublished changes is then asked again. */
export const SAVED_EVENT = 'photonentry:saved'

export class ApiError extends Error {
  status: number
  detail: string
  /** Structured detail for errors the UI reacts to (e.g. `{code: 'insufficient_funds', balance_cents, price_cents}`). */
  data: Record<string, unknown> | null
  constructor(status: number, detail: string, data: Record<string, unknown> | null = null) {
    super(detail)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
    this.data = data
  }
}

export interface Api {
  get<T>(path: string): Promise<T>
  post<T>(path: string, body?: unknown): Promise<T>
  put<T>(path: string, body?: unknown): Promise<T>
  patch<T>(path: string, body?: unknown): Promise<T>
  del(path: string): Promise<void>
  /** Fetches a protected file and returns an object URL for <img src>; the caller revokes it. */
  blobUrl(path: string): Promise<string>
}

export interface ApiOptions {
  baseUrl: string
  getToken: () => Promise<string | null>
  /** Called on 401 so the app can send the person back to sign in. */
  onUnauthorized: () => void
  fetchImpl?: typeof fetch
}

/** No answer: no network, or the server is restarting. */
export const NO_ANSWER = 'Can’t reach the server. Check your connection and try again.'
/** The same for a request that changes something. It may have arrived, with only the answer lost: a door that opens, a lockdown that ended, a person
 * added. "Can't reach the server" would say that nothing happened. */
export const NO_ANSWER_TO_CHANGE = 'No answer from the server, so this may or may not have happened. Check your connection, and look before you try again.'
/** How long the server may take to begin its answer; a browser would wait for minutes. */
export const ANSWER_MS = 60_000

/** FastAPI errors are either `{detail: "text"}` or `{detail: [{loc, msg}, ...]}`; show people one sentence. */
export function describeError(status: number, body: unknown): string {
  const detail = (body as { detail?: unknown } | null)?.detail
  // "Not found" and "Internal Server Error" are the server's own words, no sentence for a person: the status is worded below.
  if (typeof detail === 'string' && !(status === 404 && /^not found\.?$/i.test(detail)) && detail !== 'Internal Server Error') return detail
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const sentence = (detail as { detail?: unknown }).detail
    if (typeof sentence === 'string') return sentence    // {code, detail}: the API wrote a sentence for people
  }
  if (Array.isArray(detail) && detail.length > 0) {
    return detail
      .map((d: { loc?: unknown[]; msg?: string }) => {
        if (d.msg?.startsWith('Value error, ')) return d.msg.slice('Value error, '.length)      // the API's own sentence, as its check wrote it
        const field = Array.isArray(d.loc) ? d.loc.filter((p) => p !== 'body').join('.').replaceAll('_', ' ') : ''
        return field ? `${field}: ${d.msg ?? 'invalid'}` : (d.msg ?? 'invalid')
      })
      .join('; ')
  }
  if (status === 403) return 'You don’t have permission to do that.'
  if (status === 404) return 'This is not here any more: it may have been removed, or your access to it has changed. Reload the page.'
  if (status === 429) return 'Too many attempts. Try again in a minute.'
  if (status >= 500) return `Something went wrong on our side (error ${status}). Try again in a minute; if it keeps happening, contact Photon.`
  return `That didn’t work (error ${status}).`
}

const noAnswer = (method: string) => new ApiError(0, method === 'GET' ? NO_ANSWER : NO_ANSWER_TO_CHANGE)
const saved = () => window.dispatchEvent(new Event(SAVED_EVENT))

export function createApi(opts: ApiOptions): Api {
  const doFetch = opts.fetchImpl ?? ((...a: Parameters<typeof fetch>) => fetch(...a))

  async function raw(method: string, path: string, body?: BodyInit | null, json = false): Promise<Response> {
    let token: string | null
    try {
      token = await opts.getToken()
    } catch (e) {
      if (e instanceof RenewalError) throw new ApiError(0, RENEWAL_FAILED)
      throw e
    }
    const headers: Record<string, string> = {}
    if (token) headers.Authorization = `Bearer ${token}`
    if (json) headers['Content-Type'] = 'application/json'
    let res: Response
    const late = new AbortController()
    const timer = setTimeout(() => late.abort(), ANSWER_MS)
    try {
      res = await doFetch(`${opts.baseUrl}${path}`, { method, headers, body, signal: late.signal })
    } catch {
      if (method !== 'GET') saved()        // perhaps: what is not published yet is asked again either way
      throw noAnswer(method)
    } finally {
      clearTimeout(timer)
    }
    if (res.status === 401) {
      opts.onUnauthorized()
      throw new ApiError(401, 'Your session has ended. Please sign in again.')
    }
    if (!res.ok) {
      let parsed: unknown = null
      try { parsed = await res.json() } catch { /* not JSON */ }
      const d = (parsed as { detail?: unknown } | null)?.detail
      throw new ApiError(res.status, describeError(res.status, parsed), d && typeof d === 'object' && !Array.isArray(d) ? (d as Record<string, unknown>) : null)
    }
    if (method !== 'GET') saved()
    return res
  }

  /** The answer to `method`, read to its end: one that breaks off halfway is no answer. */
  async function ask<T>(method: string, path: string, b?: unknown): Promise<T> {
    const res = method === 'GET' ? await raw(method, path) : await raw(method, path, b === undefined ? null : JSON.stringify(b), true)
    if (res.status === 204) return undefined as T
    const text = await res.text().catch(() => { throw noAnswer(method) })
    return (text ? JSON.parse(text) : undefined) as T
  }

  return {
    get: (p) => ask('GET', p),
    post: (p, b) => ask('POST', p, b),
    put: (p, b) => ask('PUT', p, b),
    patch: (p, b) => ask('PATCH', p, b),
    del: async (p) => { await raw('DELETE', p) },
    blobUrl: async (p) => URL.createObjectURL(await (await raw('GET', p)).blob()),
  }
}
