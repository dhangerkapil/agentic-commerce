/**
 * Manual payment follow-up: the controls for the three server routes that act on a payment
 * after the fact. See `followup.ts` for what each route does and what its answers mean.
 *
 * Shown only alongside the account of what is unresolved, never instead of it. Each action
 * is one click and one request; a control is disabled while its request is out and removed
 * once its answer settles the question. Nothing here confirms, approves or pays, and no
 * answer lifts the paused conversation: only the stored booking does that.
 */

import { useRef, useState } from 'react'
import * as api from '../api'
import {
  ACTION_LABEL, NO_CEREMONY, WORDS, actionsFor, cancelAnswer, recoverAnswer, reportAnswer,
  type Action, type Ceremony, type FollowUp,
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

/** The manual requests, injectable so the checks can see exactly what would be sent. */
export interface FollowUpRoutes {
  maintenance: typeof api.paymentMaintenance
  cancel: typeof api.cancelInstruction
}

const ROUTES: FollowUpRoutes = { maintenance: api.paymentMaintenance, cancel: api.cancelInstruction }

export function PaymentFollowUp({
  followUp, sessionId, reference, routes = ROUTES, onAnswered,
}: {
  followUp: FollowUp
  sessionId: string
  /** The itinerary this conversation's purchase is for. */
  reference: string
  routes?: FollowUpRoutes
  /** Called after each answer, so the page can read the server's record again. */
  onAnswered?: () => void
}) {
  const [busy, setBusy] = useState<Action | ''>('')
  const [settled, setSettled] = useState<Action[]>([])
  const [said, setSaid] = useState<Array<{ action: Action; text: string }>>([])
  // The guard against a second request is a ref, not the state above: two clicks in one
  // tick both read the state as it was before either set it.
  const inFlight = useRef(false)
  const offered = actionsFor(followUp.kind).filter((a) => !settled.includes(a))

  async function run(action: Action): Promise<void> {
    if (inFlight.current || settled.includes(action)) return
    inFlight.current = true
    setBusy(action)
    try {
      const reply = await routes.maintenance(action, sessionId, reference)
      const answer = action === 'recover' ? recoverAnswer(reply.status, reply.body) : reportAnswer(reply.status, reply.body)
      setSaid((s) => [...s, { action, text: answer.text }])
      if (answer.done) setSettled((s) => [...s, action])
      onAnswered?.()
    } catch (err) {
      const f = api.failureOf(err)
      setSaid((s) => [...s, { action, text: `The request did not get an answer (${f.code || f.status}). Nothing new was sent by this page.` }])
    } finally {
      inFlight.current = false
      setBusy('')
    }
  }

  return (
    <section className="gate gate-card" aria-labelledby="payment-follow-up-title" data-follow-up={followUp.kind}>
      <h3 id="payment-follow-up-title"><span aria-hidden="true">⛨</span> {TITLE[followUp.kind]}</h3>
      <p>{TEXT[followUp.kind]}</p>
      {offered.length > 0 && (
        <div className="gate-actions">
          {offered.map((action) => (
            <button key={action} className="btn" disabled={!!busy} onClick={() => { void run(action) }}>
              {busy === action ? 'Asking…' : ACTION_LABEL[action]}
            </button>
          ))}
        </div>
      )}
      {said.length > 0 && (
        <ul className="auth-gate-meta" role="status" aria-live="polite">
          {said.map((s, i) => <li key={i}>{s.text}</li>)}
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
