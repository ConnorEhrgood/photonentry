import type { Api } from '../api/client'

/** How often a command to a controller is checked on while it is carried out (it usually takes a second or two). */
export const COMMAND_POLL_MS = 1000

interface CommandState { done: boolean; ok: boolean | null; error: string; expires_at: string }

/** What became of a command to a door: the controller did it, refused it, or did not answer in time. Never "done" before it says so (audit ENT-15). */
export async function outcome(api: Api, path: string, wait = () => new Promise((r) => setTimeout(r, COMMAND_POLL_MS))): Promise<{ ok: boolean; why: string }> {
  for (;;) {
    const c = await api.get<CommandState>(path)
    if (c.done) return { ok: c.ok === true, why: c.error }
    if (new Date(c.expires_at).getTime() <= Date.now()) return { ok: false, why: 'its controller did not answer in time' }
    await wait()
  }
}
