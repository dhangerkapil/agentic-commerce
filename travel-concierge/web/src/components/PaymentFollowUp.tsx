/**
 * Manual payment follow-up: the controls for the three server routes that act on a payment
 * after the fact. See `followup.ts` for what each route does and what its answers mean.
 *
 * Shown for a payment held or possibly held with nothing written for it — beside whatever
 * else says the outcome is unresolved, never instead of it — and for an outcome report the
 * purchase still owes Visa, whatever the money did. Each action is one click and one
 * request, disabled while any request is out. Recording is withdrawn once its answer
 * settles it; sending a report is offered only while the server's own record, read after
 * the last attempt, says a report is owed and provably never sent. Reading the record again
 * is always available and sends nothing. Nothing here confirms, approves or pays, and no
 * answer lifts the paused conversation: only the server's record of the purchase does that.
 */

import { useRef, useState } from 'react'
import * as api from '../api'
import {
  ACTION_LABEL, CHECK_LABEL, NO_CEREMONY, WORDS, cancelAnswer, offersReport, pauses, recoverAnswer,
  recoverUnanswered, reportAnswer, reportUnanswered,
  type Action, type Ceremony, type FollowUp, type ReportView,
} from '../followup'

const TITLE: Record<FollowUp['kind'], string> = {
  held: 'Payment held — booking not recorded yet',
  unresolved: 'Payment outcome unresolved',
  not_held: 'Booking on file — payment not held',
}

const TEXT: Record<FollowUp['kind'], string> = {
  held: `The payment was authorized and is held, not captured, and its ${WORDS.purchase} is not recorded yet. `
    + `Don't confirm or approve again: the ${WORDS.purchase} is written from the payment's own record, without paying again.`,
  unresolved: "The payment's outcome is not settled, so funds may be held. Don't confirm, approve again or "
    + `${WORDS.start}: it is settled from the processor's own records, never by paying again.`,
  not_held: `The ${WORDS.purchase} is on file, but its payment's own record says no money is held for it. `
    + 'It needs follow-up; nothing here sends anything.',
}

/** The title of a follow-up about an outcome report alone, with no money to follow up. */
function reportTitle(report: ReportView | null): string {
  if (report?.status === 'uncertain' || (report?.uncertain ?? 0) > 0) return 'Outcome report — delivery uncertain'
  if (report?.status === 'in_progress' || (report?.inProgress ?? 0) > 0) return 'Outcome report being delivered'
  if (report?.reversal && !['pending', 'blocked'].includes(report.status)) return 'Reversal not reported to Visa'
  return 'Outcome report owed to Visa'
}

/**
 * What the server's record says of this purchase's outcome reports, in sentences: one for
 * each state any attempt's report is in, counted over every attempt, so a report that may
 * already have reached Visa is said beside a different one that can be sent.
 */
function reportLines(report: ReportView | null): string[] {
  if (!report) return []
  const lines: string[] = []
  // Another attempt's report is offered beside these; theirs are not the one it sends.
  const beside = report.status === 'pending'
  if (report.status === 'pending') {
    lines.push(report.owed > 1
      ? `${report.owed} outcome reports are owed to Visa and have provably never been sent; each request sends the oldest.`
      : 'An outcome report is owed to Visa and has provably never been sent.')
  }
  const delivering = Math.max(report.inProgress, report.status === 'in_progress' ? 1 : 0)
  if (delivering > 1) {
    lines.push(`${delivering} deliveries of this purchase's outcome reports have not recorded their answers yet. Nothing is sent twice; check again shortly.`)
  } else if (delivering) {
    lines.push("A delivery of this purchase's outcome report has not recorded its answer yet. Nothing is sent twice; check again shortly.")
  }
  const stuck = Math.max(report.blocked, report.status === 'blocked' ? 1 : 0)
  // The server names the reason of the oldest blocked report, and only when that is its summary.
  const why = report.status === 'blocked' ? (report.reason || 'not deliverable').replace(/_/g, ' ') : ''
  if (stuck > 1) {
    lines.push(`${stuck} outcome reports are owed but cannot be sent from here now${why ? ` (the oldest: ${why})` : ''}.`)
  } else if (stuck) {
    lines.push(`An outcome report is owed but cannot be sent from here now${why ? ` (${why})` : ''}.`)
  }
  const unsure = Math.max(report.uncertain, report.status === 'uncertain' ? 1 : 0)
  if (unsure && beside) {
    lines.push(unsure > 1
      ? `${unsure} other attempts' reports may already have reached Visa. They are never sent again, and sending the owed report does not settle them: whether Visa has them stays unknown.`
      : "Another attempt's report may already have reached Visa. It is never sent again, and sending the owed report does not settle it: whether Visa has it stays unknown.")
  } else if (unsure > 1) {
    lines.push(`${unsure} reports of this payment's outcomes may already have reached Visa. None is sent again, so whether Visa has them stays unknown.`)
  } else if (unsure) {
    lines.push("A report of this payment's outcome may already have reached Visa. It is never sent again, so whether Visa has it stays unknown.")
  }
  if (report.reversal) {
    lines.push("The authorization was reversed, and reporting a reversal to Visa isn't built in this deployment, so Visa has not been told.")
  }
  return lines
}

/** The manual requests, injectable so the checks can see exactly what would be sent. */
export interface FollowUpRoutes {
  maintenance: typeof api.paymentMaintenance
  cancel: typeof api.cancelInstruction
}

const ROUTES: FollowUpRoutes = { maintenance: api.paymentMaintenance, cancel: api.cancelInstruction }

export function PaymentFollowUp({
  followUp, report, sessionId, reference, reportAskedAt = 0, routes = ROUTES, onReportAsked, onAnswered, onCheck,
}: {
  /** The money: held or possibly held with nothing written, or a receipt whose payment is not held. */
  followUp: FollowUp | null
  /** The outcome reports this purchase owes Visa, as the server's record last said. */
  report: ReportView | null
  sessionId: string
  /** The purchase — this conversation's itinerary — every request here is about, exactly. */
  reference: string
  /** When this page last asked to send this purchase's report (`nextSeq`); 0 for never. */
  reportAskedAt?: number
  routes?: FollowUpRoutes
  /** Called once a report request has its answer, or has failed to get one, before `onAnswered`. */
  onReportAsked?: () => void
  /** Called after each request, so the page can read the server's record again. */
  onAnswered?: () => void
  /** Read the server's record again. Read-only. */
  onCheck?: () => Promise<void> | void
}) {
  const [busy, setBusy] = useState<Action | 'check' | ''>('')
  const [recorded, setRecorded] = useState(false)
  const [said, setSaid] = useState<string[]>([])
  // The guard against a second request is a ref, not the state above: two clicks in one
  // tick both read the state as it was before either set it.
  const inFlight = useRef(false)
  const offered: Action[] = [
    ...(pauses(followUp) && !recorded ? ['recover' as const] : []),
    ...(offersReport(followUp, report, reportAskedAt) ? ['report' as const] : []),
  ]

  async function run(action: Action): Promise<void> {
    if (inFlight.current || (action === 'recover' && recorded)) return
    inFlight.current = true
    setBusy(action)
    try {
      const reply = await routes.maintenance(action, sessionId, reference)
      if (action === 'recover') {
        const answer = recoverAnswer(reply.status, reply.body)
        setSaid((s) => [...s, answer.text])
        if (answer.done) setRecorded(true)
      } else {
        setSaid((s) => [...s, reportAnswer(reply.status, reply.body).text])
      }
    } catch (err) {
      const f = api.failureOf(err)
      setSaid((s) => [...s, action === 'report' ? reportUnanswered(f) : recoverUnanswered(f)])
    } finally {
      // Before the read that follows, so only a read asked for after this answer can offer
      // the report again.
      if (action === 'report') onReportAsked?.()
      inFlight.current = false
      setBusy('')
      onAnswered?.()
    }
  }

  async function check(): Promise<void> {
    if (inFlight.current || !onCheck) return
    inFlight.current = true
    setBusy('check')
    try {
      await onCheck()
    } finally {
      inFlight.current = false
      setBusy('')
    }
  }

  const lines = reportLines(report)
  return (
    <section
      className="gate gate-card"
      aria-labelledby="payment-follow-up-title"
      data-follow-up={followUp?.kind ?? 'report'}
    >
      <h3 id="payment-follow-up-title">
        <span aria-hidden="true">⛨</span> {followUp ? TITLE[followUp.kind] : reportTitle(report)}
      </h3>
      {followUp && <p>{TEXT[followUp.kind]}</p>}
      {lines.map((line) => <p key={line} className="auth-gate-meta">{line}</p>)}
      <div className="gate-actions">
        {offered.map((action) => (
          <button key={action} className="btn" disabled={!!busy} onClick={() => { void run(action) }}>
            {busy === action ? 'Asking…' : ACTION_LABEL[action]}
          </button>
        ))}
        {onCheck && (
          <button className="btn btn-quiet" disabled={!!busy} onClick={() => { void check() }}>
            {busy === 'check' ? 'Reading…' : CHECK_LABEL}
          </button>
        )}
      </div>
      {said.length > 0 && (
        <ul className="auth-gate-meta" role="status" aria-live="polite">
          {said.map((text, i) => <li key={i}>{text}</li>)}
        </ul>
      )}
      <p className="auth-gate-meta">
        Each button sends one request about your own purchase and nothing else. None of them pays,
        approves or confirms anything.
      </p>
    </section>
  )
}

/**
 * Cancel the Visa purchase instruction made for a hold. Visa must authenticate the customer
 * for the cancellation first, in this browser, and the server verifies that before anything
 * is cancelled. With no ceremony available — as in every deployment of this build — nothing
 * is sent, and the control says why.
 */
export function InstructionCancel({
  sessionId, holdId, ceremony = NO_CEREMONY, routes = ROUTES,
}: {
  sessionId: string
  holdId?: string | null
  ceremony?: Ceremony
  routes?: FollowUpRoutes
}) {
  const [busy, setBusy] = useState(false)
  const [said, setSaid] = useState('')
  const [done, setDone] = useState(false)
  const inFlight = useRef(false)

  async function cancel(): Promise<void> {
    if (inFlight.current || done) return
    inFlight.current = true
    setBusy(true)
    try {
      if (!holdId) {
        setSaid("This page does not know which approval the instruction belongs to, so nothing was sent.")
        return
      }
      const proof = await ceremony('cancel', holdId)
      if ('unavailable' in proof) {
        setSaid(`${proof.unavailable}, so nothing was sent and nothing was cancelled.`)
        return
      }
      const reply = await routes.cancel(sessionId, holdId, proof.result)
      const answer = cancelAnswer(reply.status, reply.body)
      setSaid(answer.text)
      setDone(answer.done)
    } catch (err) {
      const f = api.failureOf(err)
      setSaid(`The request did not get an answer (${f.code || f.status}); the instruction's state is not known from here.`)
      setDone(true)
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  return (
    <section className="gate gate-card" aria-label="Visa purchase instruction">
      <h3><span aria-hidden="true">⛨</span> Visa purchase instruction</h3>
      <p>
        Cancelling the instruction Visa holds for this approval needs Visa to authenticate you for
        the cancellation first. It is sent once, and only after that.
      </p>
      {!done && (
        <div className="gate-actions">
          <button className="btn btn-quiet" disabled={busy} onClick={() => { void cancel() }}>
            {busy ? 'Asking…' : 'Cancel the Visa purchase instruction'}
          </button>
        </div>
      )}
      {said && <p className="auth-gate-meta" role="status">{said}</p>}
    </section>
  )
}
