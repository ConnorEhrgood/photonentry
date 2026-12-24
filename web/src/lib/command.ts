import { ApiError, type Api } from '../api/client'

/** How often a command to a controller is checked on while it is carried out (it usually takes a second or two). */
export const COMMAND_POLL_MS = 1000
/** How many times in a row the app may fail to reach the server before it says that it does not know what the door did. */
export const LOST_AFTER = 5

interface CommandState { done: boolean; ok: boolean | null; error: string; expires_at: string }

/** What became of a command to a door: the controller did it or refused it (`known`), or nobody knows, because it did not answer in time or the app lost
 * the connection. Never "done" before the controller says so (audit ENT-15), and never "it did not open" when nobody knows. */
export async function outcome(api: Api, path: string, wait = () => new Promise((r) => setTimeout(r, COMMAND_POLL_MS))): Promise<{ ok: boolean; known: boolean; why: string }> {
  for (let lost = 0; ;) {
    try {
      const c = await api.get<CommandState>(path)
      lost = 0
      if (c.done) return { ok: c.ok === true, known: true, why: c.error }
      if (new Date(c.expires_at).getTime() <= Date.now()) return { ok: false, known: false, why: 'its controller did not answer in time' }
    } catch (e) {
      if (!(e instanceof ApiError) || e.status !== 0) throw e
      if (++lost >= LOST_AFTER) return { ok: false, known: false, why: 'the connection was lost before its controller answered' }
    }
    await wait()
  }
}
