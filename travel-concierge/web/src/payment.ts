import type { PaymentRail, PurchasePayment } from './types'

/*
 * What the page says about money. Two sources, and each wins where it is the authority:
 *
 * - The payment record stored with a placed purchase says how *that* purchase was paid.
 *   A receipt reads it and nothing else, so it can never describe a simulated purchase as
 *   paid, or a paid one as simulated, because of how this build happens to be configured.
 * - `/api/config` says which rail this build runs and, for the Visa sandbox rail, which
 *   prerequisites are still missing. The approval card and the trust panel read that,
 *   because nothing has been paid yet when they are on screen.
 *
 * Identical in the Shopping and Travel applications.
 */

function words(value: string): string {
  return value.replace(/_/g, ' ')
}

const OWNERS: Record<string, string> = {
  engineering: 'engineering', deployment: 'deployment', visa: 'Visa', customer: 'the customer',
}

/*
 * A prerequisite's state, in a word or two. "unverified" is not "missing": it means not
 * established either way from the evidence here, and it is what a Visa setting this build
 * cannot observe always reads as. Kept apart so the panel never turns one into the other.
 */
const STATES: Record<string, string> = {
  missing: 'missing here', unverified: 'unverified', not_checked: 'not checked',
  invalid: 'invalid', unreachable: 'unreachable',
}

/** What the Visa rail still needs, grouped by who can provide it and how it stands. Engineering included. */
function stillNeeded(rail?: PaymentRail): string {
  const groups = new Map<string, string[]>()
  for (const p of rail?.visa_sandbox?.prerequisites ?? []) {
    if (p.state === 'ok') continue
    const group = `${OWNERS[p.owner] ?? p.owner} (${STATES[p.state] ?? words(p.state)})`
    groups.set(group, [...(groups.get(group) ?? []), words(p.name)])
  }
  return [...groups].map(([group, names]) => `${group}: ${names.join(', ')}`).join('; ')
}

/** The short form, for a banner line or a timeline row. */
export function paymentNote(payment?: PurchasePayment | null): string {
  if (!payment || payment.simulated) return 'sandbox — no payment taken'
  if (payment.status === 'authorized') return 'Visa sandbox — authorized, not captured'
  return `payment ${words(payment.status)}`
}

/** The rail in one sentence: from the purchase's own record when there is one. */
export function railSentence(rail?: PaymentRail, payment?: PurchasePayment | null): string {
  if (payment && !payment.simulated) {
    return payment.status === 'authorized'
      ? 'Payment rail · Visa Intelligent Commerce sandbox — authorized at the Cybersource sandbox, not captured.'
      : `Payment rail · Visa Intelligent Commerce sandbox — ${words(payment.status)}.`
  }
  if (payment || !rail || rail.simulated) {
    const visa = rail?.visa_sandbox
    if (!visa?.implemented) return 'Payment rail · simulated — no payment is taken.'
    const waiting = visa.blocked_by.length
    return 'Payment rail · simulated — no payment is taken. The Visa sandbox rail is in this build and switched off'
      + (waiting ? `; ${waiting} item${waiting === 1 ? ' remains' : 's remain'} before it can be used.` : '.')
  }
  if (rail.provider === 'visa_sandbox') {
    return rail.visa_sandbox?.ready
      ? 'Payment rail · Visa Intelligent Commerce sandbox — needs your sign-in and your own Visa authentication; authorized at the Cybersource sandbox, never captured.'
      : 'Payment rail · Visa sandbox selected and not ready — every purchase is refused before your approval is used.'
  }
  return 'Payment rail · misconfigured — every purchase is refused before your approval is used.'
}

/** The trust-panel row for the rail. `on` only when a real rail is selected and ready. */
export function railControl(rail?: PaymentRail): { state: string; on: boolean; text: string } {
  const visa = rail?.visa_sandbox
  const needed = stillNeeded(rail)
  if (!rail || rail.simulated) {
    return {
      state: 'Simulated',
      on: false,
      text: visa?.implemented
        ? `No payment is taken. The Visa Intelligent Commerce sandbox rail is in this build and switched off${needed ? `. Still needed — ${needed}.` : '.'}`
        : 'No payment is taken.',
    }
  }
  if (rail.provider === 'visa_sandbox') {
    return visa?.ready
      ? {
          state: 'Visa sandbox', on: true,
          text: 'Pays through Visa Intelligent Commerce (sandbox) and authorizes at the Cybersource sandbox, never captured. Needs your sign-in and your own Visa authentication.',
        }
      : {
          state: 'Blocked', on: false,
          text: `Visa sandbox selected, so every purchase is refused before your approval is used. Still needed — ${needed || 'corrected settings'}.`,
        }
  }
  return { state: 'Misconfigured', on: false, text: 'Every purchase is refused before your approval is used.' }
}
