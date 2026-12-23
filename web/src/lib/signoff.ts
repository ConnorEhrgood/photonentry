import type { SiteCommissioning } from '../api/types'

export interface SignOff {
  lock_type: string
  failure_state: string
  special_locking: string
  fire_release: string
  fire_tested_on: string
  exit_path: string
}

/** Why a door as recorded may not go into service (audits ENT-1, ENT-8): said while the form is filled in, before anyone signs. The API decides
 *  (api/app/commissioning.py `problems`) and says the same; what is only missing it says when the form is sent. */
export function blockers(f: SignOff, choices: SiteCommissioning, now = Date.now()): string[] {
  const out: string[] = []
  const special = f.lock_type === 'maglock' || f.special_locking !== 'none'
  const wired = f.lock_type === 'maglock' || f.lock_type.endsWith('_fail_safe') ? 'fail_safe' : f.lock_type.endsWith('_fail_secure') ? 'fail_secure' : ''
  if (wired && f.failure_state && f.failure_state !== wired) out.push(wired === 'fail_safe' && f.lock_type === 'maglock' ? 'A magnetic lock is fail-safe: check the wiring.'
    : 'The lock type and what it does on power loss contradict each other: check the wiring.')
  if (special && f.fire_release === 'none_present') out.push('A magnetic lock or special locking needs a fire release at this door, tested.')
  const days = choices.fire_test_days
  if (days && f.fire_release === 'tested' && f.fire_tested_on && now - Date.parse(f.fire_tested_on) > (days + 1) * 86_400_000) {
    out.push(`The fire release was tested more than ${days} days ago: test it again.`)
  }
  if (f.exit_path === 'controller') out.push('A button or sensor that works through the controller lets nobody out when the controller is off or locked down. Wire it to cut the lock’s power directly, or fit hardware that opens the door by itself.')
  if (f.exit_path === 'mechanical' && special) out.push('A magnetic lock or special locking holds the door against its own hardware: say which button or sensor releases it.')
  if (f.exit_path === 'power_cut' && f.failure_state === 'fail_secure') out.push('Cutting the power does not open a fail-secure lock.')
  return out
}
