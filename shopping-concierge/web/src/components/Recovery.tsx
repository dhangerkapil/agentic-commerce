/**
 * The three things the app has to say when identity or the network interrupts it.
 *
 * Each of these replaces a sentence that was confidently wrong. The gate used to be the
 * app's only record that a credential had lapsed, so dismissing it un-locked the header;
 * a dropped connection used to be reported as "nothing was ordered", which is a claim
 * about the server made from the one side that cannot see it; and the sign-in round trip
 * used to promise the cart would come back "exactly as you left it" while silently
 * dropping the confirmation that was waiting for an answer.
 *
 * They are small and they are not decorative. Each is the visible half of a state the
 * application now keeps separately from the dialog that reports it.
 */

import type { AuthFailure, Interrupted } from '../auth'
import { useRevealOnMount } from '../hooks'

/* ------------------------------------------------------------------ locked bar ---- */

const LOCKED: Record<AuthFailure, string> = {
  anonymous: 'You are not signed in, so the concierge cannot change this cart.',
  expired: 'Your sign-in has expired, so the concierge cannot change this cart.',
  denied: 'This cart belongs to a different account.',
  unavailable: 'The concierge is not answering.',
  misconfigured: 'This deployment cannot identify callers, so every request is refused.',
  'no-browser-sign-in': 'This deployment expects an access token rather than a sign-in.',
}

/**
 * The standing reminder that the app is read-only, shown once the dialog is dismissed.
 *
 * *Keep reading* used to clear the only state that recorded the refusal, which took the
 * sign-in button out of the header and put the account chip back — over a credential
 * that had already stopped working. Dismissing now closes the dialog and nothing else,
 * and this is what is left behind: the same fact, out of the way, with the way back.
 */
export function LockedBar({ kind, onExplain }: { kind: AuthFailure; onExplain: () => void }) {
  return (
    <div className="error-bar error-bar-warn" role="status">
      <span aria-hidden="true">⚠</span>
      <span>{LOCKED[kind]}</span>
      <button className="btn btn-quiet error-bar-action" onClick={onExplain}>
        What can I do?
      </button>
    </div>
  )
}

/* -------------------------------------------------------------- unknown outcome ---- */

/**
 * What this browser knows about a confirmation whose answer never arrived.
 *
 * `unknown`
 *     The stream stopped mid-turn. The server may have ordered and failed to say so.
 * `checking`
 *     Re-reading the authoritative cart.
 * `ordered`
 *     The cart is recorded as ordered. This is the only terminal answer available here,
 *     and it is terminal because it is a positive record of the thing having happened.
 * `undetermined`
 *     The cart is *not* recorded as ordered. This is **not** the opposite of `ordered`,
 *     and the distinction is the whole of this finding: a confirmation still being
 *     processed looks exactly like one that never arrived, because in both cases the
 *     stored cart is still open. The absence of a record is not a record of absence.
 *     There is no endpoint that reports "this turn finished and committed nothing", so
 *     a terminal *no* cannot currently be established from this browser at all — and
 *     guessing it is what produced "Nothing was ordered. You can confirm again" over a
 *     request that was still in flight.
 * `unreadable`
 *     The check failed too. Still unknown, and now known to be unknown twice.
 * `unconfirmed`
 *     The server itself reported that it could not confirm whether the order went
 *     through: a turn ended with a durable outcome of `unknown`. The same read answers it.
 * `record_unreadable`
 *     This tab's own record of an unresolved approval cannot be read, so the page cannot
 *     tell whether one exists or which conversation it belongs to. Nothing is checked
 *     against the server, because there is nothing to correlate an answer with; the check
 *     reads the record again.
 */
export type OutcomeState =
  | 'unknown' | 'checking' | 'ordered' | 'undetermined' | 'unreadable' | 'unconfirmed' | 'record_unreadable'

/** The server's own words for an outcome it could not confirm. */
const UNCONFIRMED = "We couldn't confirm whether the order went through. Don't confirm again — check its status first."

function checkLabel(state: OutcomeState): string {
  if (state === 'record_unreadable') return 'Read the record again'
  return state === 'unknown' ? 'Check what happened' : state === 'unconfirmed' ? 'Check status' : 'Check again'
}

/**
 * A confirmation that lost its reply.
 *
 * The honest default is *unknown*, and it is a different thing from "no". Checkout
 * writes the order and then answers; a connection that drops between those two leaves a
 * shopper who has definitely bought something being told they have not — and, worse,
 * looking at a Place order button that would ask for the same cart a second time. So
 * the confirmation gate stays hidden until this block has been resolved against the
 * server.
 *
 * The server is built for exactly this question — the order's document id is derived
 * from the cart's and written insert-if-absent, so a second redemption reads back the
 * order that already exists instead of charging again. This block is the client finally
 * asking it rather than answering on its own.
 *
 * There is deliberately no way to dismiss the `unknown` state. The one action is the
 * one that answers the question, and it is a single read of the shopper's own cart.
 */
export function OutcomeUnknown({
  state, detail, onCheck, onDismiss,
}: {
  state: OutcomeState
  detail: string
  onCheck: () => void
  onDismiss: () => void
}) {
  if (state === 'ordered') {
    return (
      <div className="booked" role="status" aria-live="polite">
        <h3><span aria-hidden="true">✓</span> It did go through</h3>
        <p>
          The concierge has this cart recorded as ordered, so the confirmation reached it
          before the connection dropped. Nothing else to do — ask for the order reference
          if you need it.
        </p>
        <div className="gate-actions" style={{ marginTop: 10 }}>
          <button className="btn btn-quiet" onClick={onDismiss}>Close</button>
        </div>
      </div>
    )
  }

  return (
    <div className="gate" role="alertdialog" aria-live="assertive" aria-label="Outcome unknown">
      {state === 'undetermined' ? (
        <>
          <h3><span aria-hidden="true">⛨</span> Still not settled</h3>
          <p>
            The concierge still has this cart open. That is not the same as a refusal —
            a confirmation still being worked on looks exactly like this from here, so an
            open cart cannot tell you the request failed to land. Check again in a moment.
          </p>
        </>
      ) : state === 'checking' ? (
        <>
          <h3><span aria-hidden="true">⛨</span> Checking with the concierge…</h3>
          <p>Reading back your cart to see what it actually did.</p>
        </>
      ) : state === 'unreadable' ? (
        <>
          <h3><span aria-hidden="true">⛨</span> Still cannot tell</h3>
          <p>
            The check failed as well, so this is still unknown: your order may or may not
            have been placed. Try the check again in a moment — it only reads your cart
            back, so it cannot order anything by being run twice.
          </p>
        </>
      ) : state === 'unconfirmed' ? (
        <>
          <h3><span aria-hidden="true">⛨</span> Order status unknown</h3>
          <p>{UNCONFIRMED}</p>
        </>
      ) : state === 'record_unreadable' ? (
        <>
          <h3><span aria-hidden="true">⛨</span> This tab's approval record can't be read</h3>
          <p>
            This tab keeps a record of any approval whose outcome it does not yet know, and
            that record cannot be read. Until it can, this page cannot tell whether an order
            is still unresolved, so nothing can be sent from here and the conversation
            cannot start over.
          </p>
        </>
      ) : (
        <>
          <h3><span aria-hidden="true">⛨</span> The reply to your confirmation was lost</h3>
          <p>
            The connection closed while the concierge was answering, so this browser
            never learned what happened. Your order may or may not have been placed —
            confirming again without checking is how one order becomes two.
          </p>
        </>
      )}

      {detail && <p className="auth-gate-meta">{detail}</p>}

      {/*
        No Close on any of these. `not-ordered` used to offer one, and dismissing it put
        the Place order button back — which is the replay this whole block exists to
        prevent, reached by a route that looked like the shopper agreeing the cart was
        fine. The only way out is an ordered cart: *New conversation* is refused while
        this is open, and a reload restores it.
      */}
      <div className="gate-actions">
        {state !== 'checking' && (
          <button className="btn" onClick={onCheck}>
            {checkLabel(state)}
          </button>
        )}
      </div>

      {/*
        Said here as well as on the composer, because this is the screen being read. A
        shopper told only that confirming again is risky will reasonably try asking
        instead, and asking goes to the same planner by the same route — there is no
        wording that is reliably only a question, so the conversation is paused whole.
      */}
      <p className="auth-gate-meta">
        {state === 'record_unreadable'
          ? 'The conversation is paused meanwhile: if an earlier approval is still unresolved, '
            + 'anything typed there would reach the concierge holding it. Reading the record sends nothing.'
          : 'The conversation is paused meanwhile: anything typed there reaches the concierge '
            + 'that is holding this confirmation. Checking is a read and orders nothing.'}
      </p>
    </div>
  )
}

/* ------------------------------------------------------------- after a sign-in ---- */

/**
 * The same unknown outcome, as the card that leads the shop column.
 *
 * Short on purpose: the full account, and the only live announcement, are in the block
 * above the composer. This exists so the column that used to hold the approval says why
 * it no longer does, and offers the same read-only check rather than nothing.
 */
export function OutcomeCard({
  state, onCheck,
}: {
  state: Exclude<OutcomeState, 'ordered'>
  onCheck: () => void
}) {
  const self = useRevealOnMount<HTMLElement>()
  const title = state === 'checking'
    ? 'Checking with the concierge…'
    : state === 'undetermined'
      ? 'Checkout still not settled'
      : state === 'unreadable'
        ? 'Still cannot tell'
        : state === 'unconfirmed'
          ? 'Order status unknown'
          : state === 'record_unreadable'
            ? 'Approval record unreadable'
            : 'Checkout paused — outcome unknown'
  return (
    <section className="gate gate-card" aria-labelledby="outcome-card-title" ref={self}>
      <h3 id="outcome-card-title"><span aria-hidden="true">⛨</span> {title}</h3>
      <p>
        {state === 'unconfirmed'
          ? UNCONFIRMED
          : state === 'record_unreadable'
            ? "This tab can't read its record of an earlier approval, so nothing more can be sent from it."
            : 'The reply to your confirmation never arrived, so this order may or may not have been '
              + 'placed. Nothing more can be sent until the cart is read back.'}
      </p>
      {state !== 'checking' && (
        <div className="gate-actions">
          <button className="btn" onClick={onCheck}>
            {checkLabel(state)}
          </button>
        </div>
      )}
    </section>
  )
}

/**
 * What came back from a full-page sign-in, and what did not.
 *
 * The expiry screen used to say the cart would return "exactly as you left it". The
 * session id does return — it is in `sessionStorage` — and so do the cart and the
 * products, because the server holds them. The conversation does not, because the
 * server holds an agent thread rather than a chat log. A confirmation waiting for an
 * answer comes back only when the server still holds it, with the server's own expiry,
 * and then only to be answered afresh: a page load never answers it.
 */
export function ResumedNotice({
  note, approvalBack, onDismiss,
}: {
  note: Interrupted
  /** The server handed the pending approval back with the session. */
  approvalBack: boolean
  onDismiss: () => void
}) {
  return (
    <div className="gate gate-quiet" role="status" aria-live="polite">
      <h3><span aria-hidden="true">↩</span> Signed in — picking up where it left off</h3>
      <p>
        Your cart came back from your account. The conversation did not: the concierge
        keeps the cart, not a chat log, so the panel starts empty.
      </p>
      {note.awaitingConfirmation && (approvalBack ? (
        <p>
          The approval that was waiting came back from the concierge with the time it has
          left. Nothing is ordered until you approve it.
        </p>
      ) : (
        <p>
          A confirmation was waiting for an answer when you left. You had not answered
          it, so nothing was sent to check out — ask the concierge to total the cart
          again when you are ready, and it will ask you afresh.
        </p>
      ))}
      <div className="gate-actions">
        <button className="btn btn-quiet" onClick={onDismiss}>Got it</button>
      </div>
    </div>
  )
}
