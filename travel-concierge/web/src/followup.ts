import type { Booking, PaymentRail, PurchasePayment, ReportEntry, RestoredPayment, ToolCall } from './types'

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
 * What the page knows is ordered by when it learned it (`nextSeq`): a record read after a
 * turn is newer evidence than that turn's refusal, a read that carries no record settles
 * nothing, and a record about another purchase never takes the place of one still open.
 *
 * Travel's words; the Shopping application has the same module with its own.
 */

export const WORDS = { purchase: 'booking', start: 'request a new booking', commit: 'confirm_booking' }

let seq = 0
/** A number that only grows: the order in which this page received turns, asked and read. */
export function nextSeq(): number {
  seq += 1
  return seq
}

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
  /** The purchase it is about — this conversation's itinerary — when the evidence named one. */
  purchase?: string
}

/**
 * Whether a follow-up pauses the conversation: a payment held, or possibly held, with no
 * booking written for it. Nothing may then be sent, started over or booked on this page —
 * however the page learned of it, a browser record or none — until the server's own record
 * settles it; reading that record and the follow-up's own requests stay available.
 */
export function pauses(followUp?: FollowUp | null): boolean {
  return !!followUp && (followUp.kind === 'held' || followUp.kind === 'unresolved')
}

/** Why the conversation is paused, for the composer and the shop's buttons. */
export const PAUSE: Record<'held' | 'unresolved', string> = {
  held: `a payment for this ${WORDS.purchase} is held and the ${WORDS.purchase} is not recorded yet. `
    + `Record it from the payment's own record, above; nothing here pays again.`,
  unresolved: `a payment for this ${WORDS.purchase} may be holding money and its outcome is not known. `
    + "It is settled from the processor's own records, never by paying again.",
}

/** Why *New conversation* is refused over such a payment. */
export const PAUSE_RESET = `A payment for this conversation's ${WORDS.purchase} is held or unresolved. `
  + 'A new conversation would not settle it, and would take its follow-up off this page.'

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

/** What a payment record says of the money, for a purchase with nothing written for it. */
function kindOf(payment?: RestoredPayment | null): FollowUpKind | null {
  if (payment?.state === 'authorized') return 'held'
  if (payment?.state === 'unknown' || payment?.state === 'dispatching') return 'unresolved'
  return null
}

/** The purchase a session read or a turn is about: its itinerary. */
export function purchaseOf(read: { itinerary?: { itinerary_id?: string } | null }): string {
  return read.itinerary?.itinerary_id ?? ''
}

/**
 * The page's record of this conversation's payment after one more read of the server, asked
 * for at `seenAt`.
 *
 * A record the read carries takes the place of the one known: the newer read is the
 * authority, whatever it says, a decline included. Not when it is older than the one known —
 * an answer that arrives late is not newer evidence — and not when the one known is still
 * held or possibly held for another purchase: a record about a different itinerary neither
 * settles it nor takes its place. A read that carries no record settles nothing, because
 * absence is not proof that nothing was paid; only a receipt for the same purchase ends it,
 * and that receipt then speaks for its own payment.
 */
export function mergePayment(
  known: RestoredPayment | null,
  read: { itinerary?: { itinerary_id?: string } | null; booking?: Booking | null; payment?: RestoredPayment | null },
  seenAt: number,
): RestoredPayment | null {
  if (known && (known.seenAt ?? 0) > seenAt) return known
  const purchase = purchaseOf(read)
  if (read.payment) {
    const reference = read.payment.reference || purchase
    if (known && kindOf(known) && known.reference && reference && reference !== known.reference) return known
    return { ...read.payment, reference, seenAt }
  }
  if (read.booking?.confirmed && known && purchase && (!known.reference || known.reference === purchase)) return null
  return known
}

/**
 * Whether this conversation's purchase needs payment follow-up, and of what kind.
 *
 * Read from, in order: a payment still held or possibly held for another purchase, which
 * nothing about this one displaces; a record of this purchase held or possibly held, read
 * after its receipt was learned (`receiptAt`) — newer evidence of the same money, which a
 * receipt learned earlier never outranks, because a read that found the payment record and
 * not the purchase written for it has not reconciled anything; a receipt whose payment's own
 * record says it is not the authorized hold it recorded; the turn's own refusal, on a rail
 * that is not simulated — unless a record of the same purchase was read after that turn
 * (`callsAt`), which is newer evidence and decides instead, settling it when it holds
 * nothing; and otherwise a payment the server holds a record of with no purchase written
 * for it. `null` when none applies.
 */
export function followUpFor(input: {
  rail?: PaymentRail | null
  calls?: ToolCall[] | null
  /** When the turn that carried `calls` reached this page (`nextSeq`); 0 when not known. */
  callsAt?: number
  /** The purchase the turn and its receipt are about: this conversation's itinerary. */
  purchase?: string
  booking?: Booking | null
  /** When the page learned the receipt in `booking` (`nextSeq`); 0 when not known. */
  receiptAt?: number
  payment?: RestoredPayment | null
}): FollowUp | null {
  const known = input.payment ?? null
  const open = kindOf(known)
  const samePurchase = !known?.reference || !input.purchase || known.reference === input.purchase
  const recorded = (): FollowUp | null => (known && open
    ? { kind: open, source: `payment:${known.state}`, purchase: known.reference || input.purchase || undefined }
    : null)
  if (open && !samePurchase) return recorded()
  if (open && input.booking?.confirmed && (known?.seenAt ?? 0) > (input.receiptAt ?? 0)) return recorded()
  const paid = input.booking?.confirmed ? input.booking.payment : undefined
  if (paid && paid.simulated === false && paid.status !== 'authorized') {
    return {
      kind: paid.status === 'reversed' ? 'not_held' : 'unresolved', source: `receipt:${paid.status}`,
      purchase: input.purchase || undefined,
    }
  }
  if (input.booking?.confirmed) return null
  const realRail = !!input.rail && input.rail.simulated === false
  const refusal = [...(input.calls ?? [])].reverse().find((c) => c.name === WORDS.commit && !!c.error_code)
  const refused = realRail && refusal ? REFUSALS[refusal.error_code] : undefined
  const newer = !!known && samePurchase && (known.seenAt ?? 0) > (input.callsAt ?? 0)
  if (refused && !newer) return { kind: refused, source: refusal!.error_code, purchase: input.purchase || undefined }
  return recorded()
}

export type Action = 'recover' | 'report'

export const ACTION_LABEL: Record<Action, string> = {
  recover: `Record the ${WORDS.purchase} from the payment record`,
  report: 'Send the owed outcome report to Visa',
}

/** The read-only control: the payment's record and its reports, read again. Sends nothing. */
export const CHECK_LABEL = 'Check the status again'

/** What the page shows of the outcome reports one purchase owes Visa. Never their contents. */
export interface ReportView {
  /** The server's summary: `pending`, `in_progress`, `uncertain`, `blocked`, `reported`, `none`; `''` unsaid. */
  status: string
  /** Owed, provably never sent, and deliverable by hand now. */
  owed: number
  /** Reports that may already have reached Visa, whatever the summary leads with: never sent again. */
  uncertain: number
  /** Reports a delivery has taken and not recorded an answer for yet. */
  inProgress: number
  /** Reports owed and never sent that cannot be sent by hand now. */
  blocked: number
  /** Why an owed report cannot be sent by hand now, when one cannot. */
  reason: string
  /** A reversal's report is owed, which this build cannot make. */
  reversal: boolean
  /** When the read that brought it was asked for (`nextSeq`); 0 when not known. */
  seenAt: number
}

/**
 * How many of a purchase's reports stand at `status`: the server's count over every attempt
 * when it gives one, never fewer than its bounded list shows; the list's own count otherwise.
 */
function counted(stated: unknown, entries: ReportEntry[], status: string): number {
  const listed = entries.filter((e) => e.status === status).length
  return typeof stated === 'number' && Number.isFinite(stated) && stated >= 0 ? Math.max(stated, listed) : listed
}

/**
 * The report status a payment record carries, or `null` with no record to read it from. The
 * counts cover every attempt, including those a bounded list leaves out, so a report that may
 * have reached Visa is shown beside a different one that can be sent, and nothing the list
 * omits is taken to be settled.
 */
export function reportOf(payment?: (PurchasePayment | RestoredPayment) | null): ReportView | null {
  if (!payment) return null
  const entries = Array.isArray(payment.reports) ? payment.reports : []
  return {
    status: typeof payment.report === 'string' ? payment.report : '',
    owed: counted(payment.reports_owed, entries, 'pending'),
    uncertain: counted(payment.reports_uncertain, entries, 'uncertain'),
    inProgress: counted(payment.reports_in_progress, entries, 'in_progress'),
    blocked: counted(payment.reports_blocked, entries, 'blocked'),
    reason: typeof payment.report_reason === 'string' ? payment.report_reason : '',
    reversal: payment.reversal_report === 'not_implemented',
    seenAt: payment.seenAt ?? 0,
  }
}

/**
 * Whether to offer sending an owed report now, given when this page last asked to send one
 * for this purchase (`askedAt`, 0 for never).
 *
 * On the server's word that a report is owed and provably never sent — read after this page
 * last asked, so an answer that may have sent it, or that never came back, is never followed
 * by another invitation until a later read says the report is still unsent. Or, on a held
 * payment whose record says nothing about its report and before this page has asked at all,
 * on the server's own check at the moment of sending, which refuses by name anything that is
 * not deliverable. Either way the server decides again, on the exact record it then writes.
 */
export function offersReport(followUp: FollowUp | null, report: ReportView | null, askedAt: number): boolean {
  if (report?.status === 'pending') return !askedAt || report.seenAt > askedAt
  return !askedAt && followUp?.kind === 'held' && !report?.status
}

/** Whether a purchase's report status is worth a follow-up of its own, with nothing else to follow up. */
export function showsReport(report: ReportView | null, askedAt: number): boolean {
  if (report && (['pending', 'in_progress', 'uncertain', 'blocked'].includes(report.status)
    || report.uncertain > 0 || report.inProgress > 0 || report.blocked > 0 || report.reversal)) return true
  return askedAt > 0 && !(report && ['reported', 'none'].includes(report.status))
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
  return {
    text: `The server answered ${state || `HTTP ${status}`}, which does not say whether the ${what} was recorded. `
      + 'Recording never pays or approves anything.',
    done: false,
  }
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

/**
 * The owed-report route's answer, read by what it says happened to the report — not by
 * whether it was delivered. `delivered: false` with a `reason` is the server stopping before
 * it sent anything; without one, `report` says how the attempt ended, and only
 * `not_reported` proves the report never left. Anything else may have reached Visa.
 */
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
  if (reason) {
    return REPORT_REASONS[reason]
      ?? { text: `Not sent (${reason.replace(/_/g, ' ')}): the server stopped before sending anything.`, done: false }
  }
  const report = str(body.report)
  if (report === 'not_reported') {
    return { text: 'It was not delivered: the report never left, so it is still owed and can be sent later.', done: false }
  }
  if (report === 'report_unknown') {
    return {
      text: 'The report may have reached Visa: no answer to it said whether it arrived. It is never sent again, '
        + 'so whether Visa has it stays unknown.',
      done: true,
    }
  }
  if (report === 'report_tool_error') {
    return {
      text: "Visa's tool answered the report with an error, so it may have recorded something. It is never sent "
        + 'again, so whether Visa has it stays unknown.',
      done: true,
    }
  }
  return {
    text: `The answer (${report ? report.replace(/_/g, ' ') : `HTTP ${status}`}) does not say whether the report `
      + 'left, so it may have reached Visa. It is not offered again unless its status shows it is still unsent.',
    done: true,
  }
}

/** Refused before the route ran: an identity the server would not act for, or a malformed request. */
const REFUSED_BEFORE_RUNNING = [401, 403, 422]

/**
 * A report request with no readable answer. Its request may have reached the server and the
 * report may have left, so this is never told as "nothing was sent".
 */
export function reportUnanswered(failure: { status: number; code: string }): string {
  const why = failure.code || `HTTP ${failure.status}`
  if (REFUSED_BEFORE_RUNNING.includes(failure.status)) return `Refused before it ran (${why}); nothing was sent.`
  return `No readable answer came back (${why}), so whether the report reached Visa is not known. `
    + 'It is not offered again unless its status shows it is still unsent.'
}

/** A recovery request with no readable answer. Recording never pays, approves or sends to Visa. */
export function recoverUnanswered(failure: { status: number; code: string }): string {
  const why = failure.code || `HTTP ${failure.status}`
  if (REFUSED_BEFORE_RUNNING.includes(failure.status)) return `Refused before it ran (${why}); nothing was written.`
  return `No readable answer came back (${why}), so whether the ${WORDS.purchase} was recorded is not known. `
    + 'Recording never pays or approves anything; check the status before doing anything else.'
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
