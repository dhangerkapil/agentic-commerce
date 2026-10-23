import type { Booking, PaymentRail, RestoredPayment, ToolCall } from './types'

/*
 * Manual follow-up for a payment that needs it, on a rail that keeps payment records.
 *
 * Three server routes exist for this, each authenticated and for the caller's own purchase
 * only: recording the booking a held payment paid for (`/api/payments/recover`), delivering an
 * outcome report owed to Visa that provably never left (`/api/payments/report`), and handing
 * over Visa's own authentication of a cancellation (`/api/payments/assurance`, intent
 * `cancel`). Nothing here runs on its own: every request is one click, one attempt, and its
 * answer is shown by name. None of them pays, approves or confirms anything, and nothing on
 * these controls offers to; an unresolved payment stays described as one that may hold money
 * until the server's own record says otherwise.
 *
 * Travel's words; the Shopping application has the same module with its own.
 */

export const WORDS = { purchase: 'booking', start: 'request a new booking', commit: 'confirm_booking' }

/**
 * What the money is known to be doing.
 *
 * `held`        authorized and held, with no booking recorded for it yet.
 * `unresolved`  not settled either way: funds may be held.
 * `not_held`    a booking is on file, but its payment's own record says nothing is held for it.
 */
export type FollowUpKind = 'held' | 'unresolved' | 'not_held'

export interface FollowUp {
  kind: FollowUpKind
  /** Where this was learned: the turn's own refusal, a restored payment, or a receipt. */
  source: string
}

/** The confirm step's refusals that leave a payment needing follow-up, and what each says of the money. */
const REFUSALS: Record<string, FollowUpKind> = {
  booking_record_unknown: 'held',
  payment_previous_attempt_authorized: 'held',
  // Raised by the rail's own check before an approval is used: an earlier payment for this
  // purchase is authorized and held, or has no known outcome.
  payment_already_authorized: 'held',
  payment_outcome_unknown: 'unresolved',
  payment_previous_attempt_unresolved: 'unresolved',
  payment_unknown: 'unresolved',
  payment_lifecycle_unresolved: 'unresolved',
  payment_record_unavailable: 'unresolved',
}

/**
 * Whether the server's own record of this purchase's payment settles a follow-up learned
 * from an earlier turn: it holds nothing. An absent record settles nothing — absence is
 * not proof that nothing was paid.
 */
export function settlesFollowUp(payment?: RestoredPayment | null): boolean {
  return !!payment && ['declined', 'failed_safe', 'not_sent', 'reversed'].includes(payment.state)
}

/**
 * Whether this conversation's purchase needs payment follow-up, and of what kind.
 *
 * Read from, in order: a receipt whose payment's own record says it is not the authorized
 * hold it recorded; the turn's own refusal, on a rail that is not simulated; a payment the
 * server holds a record of with no purchase written for it. `null` when none applies — and
 * always on the simulated rail, which takes no money.
 */
export function followUpFor(input: {
  rail?: PaymentRail | null
  calls?: ToolCall[] | null
  booking?: Booking | null
  payment?: RestoredPayment | null
}): FollowUp | null {
  const paid = input.booking?.confirmed ? input.booking.payment : undefined
  if (paid && paid.simulated === false && paid.status !== 'authorized') {
    return { kind: paid.status === 'reversed' ? 'not_held' : 'unresolved', source: `receipt:${paid.status}` }
  }
  if (input.booking?.confirmed) return null
  const realRail = !!input.rail && input.rail.simulated === false
  const refusal = [...(input.calls ?? [])].reverse().find((c) => c.name === WORDS.commit && !!c.error_code)
  if (realRail && refusal && REFUSALS[refusal.error_code]) {
    return { kind: REFUSALS[refusal.error_code], source: refusal.error_code }
  }
  const state = input.payment?.state
  if (state === 'authorized') return { kind: 'held', source: 'payment:authorized' }
  if (state === 'unknown' || state === 'dispatching') return { kind: 'unresolved', source: `payment:${state}` }
  return null
}

export type Action = 'recover' | 'report'

/** Which manual requests each kind offers. A payment that holds nothing is told, not acted on. */
export function actionsFor(kind: FollowUpKind): Action[] {
  if (kind === 'held') return ['recover', 'report']
  if (kind === 'unresolved') return ['recover']
  return []
}

export const ACTION_LABEL: Record<Action, string> = {
  recover: `Record the ${WORDS.purchase} from the payment record`,
  report: 'Send the owed outcome report to Visa',
}

/** What the server said, in a sentence, and whether asking again could change it. */
export interface Answer {
  text: string
  /** True when another click could not help: the action is then no longer offered. */
  done: boolean
}

type Body = Record<string, unknown>

function str(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function referenceOf(body: Body): string {
  const purchase = (body[WORDS.purchase] ?? {}) as Body
  return str(purchase.order_reference) || str(purchase.booking_reference) || str(body.order_reference)
    || str(body.booking_reference)
}

/** The recovery route's answer. It never pays, approves or sends anything to Visa. */
export function recoverAnswer(status: number, body: Body): Answer {
  const state = str(body.state)
  const reference = referenceOf(body)
  const what = WORDS.purchase
  if (state === 'committed') {
    return {
      text: body.recovered === true
        ? `Recorded from the payment's own record: ${what} ${reference}. Nothing was charged again.`
        : `The ${what} was already recorded: ${reference}. Nothing was charged again.`,
      done: true,
    }
  }
  if (state === 'payment_reversed') {
    return { text: `The ${what} is on file, but its authorization was reversed, so no money is held for it. It needs follow-up; nothing was sent.`, done: true }
  }
  if (state === 'payment_unresolved') {
    return { text: `The ${what} is on file, but its payment is not settled and funds may be held. It needs follow-up; nothing was sent.`, done: true }
  }
  if (state === 'unrecoverable') {
    return { text: `The ${what} cannot be rebuilt from the payment's own record, so it needs follow-up. The payment is still held; nothing was sent.`, done: true }
  }
  if (state === 'not_committed') {
    return { text: `The payment's own record shows no money held, so there is no ${what} to record.`, done: true }
  }
  if (state === 'conflict') {
    return { text: `Another ${what} is already on file for this purchase${reference ? ` (${reference})` : ''}. Nothing was written.`, done: true }
  }
  if (state === 'unknown') {
    return {
      text: str(body.reason).endsWith('store_unavailable')
        ? `The ${what} still could not be recorded. The payment stays held; nothing new was sent. Try again later.`
        : `The payment's outcome is still not settled, so nothing was written. Funds may be held — don't approve again.`,
      done: false,
    }
  }
  if (state === 'refused') {
    const why = str(body.reason) || str(body.code) || 'refused'
    return { text: `Refused (${why.replace(/_/g, ' ')}). Nothing was written or sent.`, done: why !== 'contended' }
  }
  return { text: `The server answered ${state || `HTTP ${status}`}. Nothing new was sent.`, done: false }
}

const REPORT_REASONS: Record<string, Answer> = {
  payment_rail_not_visa: { text: 'This deployment does not use the Visa rail, so there is nothing to report.', done: true },
  not_found: { text: 'No payment record of yours was found for this purchase.', done: true },
  attempt_in_progress: { text: 'A payment attempt is in flight on this record. Nothing was sent; try again once it settles.', done: false },
  report_in_progress: { text: 'Another delivery holds this report right now. Nothing was sent.', done: false },
  report_not_deliverable: { text: 'No report is owed for this payment.', done: true },
  report_may_have_been_sent: { text: 'A report for this payment may already have reached Visa, so it is never sent again.', done: true },
  outcome_not_reportable: { text: 'This payment has no outcome that is reported.', done: true },
  report_inputs_missing: { text: "The report's stored inputs are incomplete, so it cannot be sent.", done: true },
  payment_contract_not_pinned: { text: "Visa's report schema has not been observed and reviewed yet, so nothing was sent. The report stays owed.", done: true },
}

/** The owed-report route's answer: one report per click, at most once. */
export function reportAnswer(status: number, body: Body): Answer {
  if (body.delivered === true) {
    const remaining = Number(body.remaining ?? 0)
    return {
      text: `Outcome report sent to Visa for attempt ${String(body.attempt ?? '')}.`
        + (remaining > 0 ? ` ${remaining} more ${remaining === 1 ? 'is' : 'are'} owed.` : ''),
      done: !(remaining > 0),
    }
  }
  const reason = str(body.reason)
  return REPORT_REASONS[reason]
    ?? { text: `Not sent (${(reason || `HTTP ${status}`).replace(/_/g, ' ')}). Nothing new was sent.`, done: false }
}

/**
 * Visa's own authentication of the customer, for one intent on one hold.
 *
 * The result is Visa's, produced in this browser by Visa's ceremony, and the server verifies
 * it. This build has no ceremony to run, so it answers that it is unavailable and nothing is
 * sent. It is a parameter rather than a constant so the request it would make can be checked.
 */
export type Ceremony = (intent: 'cancel', holdId: string) => Promise<
  { result: Record<string, unknown> } | { unavailable: string }>

export const NO_CEREMONY: Ceremony = async () => ({
  unavailable: "Visa's authentication of you for this cancellation is not available in this deployment",
})

const CANCEL_REFUSALS: Record<string, string> = {
  assurance_ceremony_not_configured: "Visa's authentication cannot be verified in this deployment yet, so the instruction was not cancelled",
  payment_rail_not_visa: 'This deployment does not use the Visa rail',
  hold_not_found: 'There is no approval waiting in this conversation with that id',
  hold_expired: 'That approval has expired',
  instruction_not_found: 'There is no instruction for that approval',
  instruction_not_active: 'The instruction is no longer active',
  instruction_changed: 'The instruction changed while the cancellation was prepared',
}

/** The cancellation intake's answer. */
export function cancelAnswer(status: number, body: Body): Answer {
  if (body.accepted === true) {
    const state = str(((body.instruction ?? {}) as Body).state)
    return {
      text: state === 'cancelled'
        ? 'The Visa purchase instruction was cancelled.'
        : `The cancellation was sent; the instruction now reads ${state.replace(/_/g, ' ') || 'unknown'} and cannot be used for a purchase.`,
      done: true,
    }
  }
  const code = str(body.code)
  return { text: `${CANCEL_REFUSALS[code] ?? `Refused (${(code || `HTTP ${status}`).replace(/_/g, ' ')})`}. Nothing was cancelled.`, done: true }
}
