import type { Booking, ConsentRecord, Itinerary, PaymentRail, PendingConfirmation, PurchasePayment } from '../types'
import { Icon } from './Icon'
import { useNow, useRevealOnMount } from '../hooks'
import { dateRange, humanise, mmss, money } from '../format'
import { BOUND_TO, EVIDENCE_HINT, SERVER_POLICY } from '../evidence'
import { paymentNote, railSentence } from '../payment'

/*
 * The consent moment, and its receipt.
 *
 * The server is what enforces consent — the booking tool refuses to book without a
 * matching, unexpired, single-use confirmation from this traveller in this conversation,
 * and records the refusal as a guardrail. These blocks present a control that exists
 * rather than being the control: typing "yes" into the composer reaches the same check,
 * and the buttons are a convenience, not the gate.
 */

interface GateProps {
  pending: PendingConfirmation
  /** The trip the confirmation was prepared for, when the turn returned it. */
  itinerary: Itinerary | null
  busy: boolean
  /** When the hold lapses on this browser's clock; null when the server sent no expiry. */
  expiresAt: number | null
  onConfirm: () => void
  onCancel: () => void
  /** Asks for a fresh approval once this one has lapsed. */
  onPrepareAgain: () => void
  /** The rail this build runs, from `/api/config`. */
  rail?: PaymentRail
}

/**
 * When a hold lapses on this browser's clock: the time the server said was left — its
 * expiry less its own clock when it built the payload — counted from when the payload
 * arrived here. A browser clock that disagrees with the server's therefore moves nothing.
 */
export function holdDeadline(p: PendingConfirmation, receivedAt: number): number | null {
  const end = Date.parse(p.expires_at ?? '')
  const now = Date.parse(p.server_now ?? '')
  if (Number.isNaN(end) || Number.isNaN(now) || !receivedAt) return null
  return receivedAt + Math.max(0, end - now)
}

function counts(it: Itinerary | null): string {
  if (!it) return 'This itinerary'
  return [
    `${it.item_count} item${it.item_count === 1 ? '' : 's'}`,
    `${it.travellers} traveller${it.travellers === 1 ? '' : 's'}`,
  ].join(' · ')
}

/** Whole seconds left on the hold, re-read every second; null when there is no expiry. */
function useSecondsLeft(expiresAt: number | null): number | null {
  const now = useNow(expiresAt !== null)
  return expiresAt === null ? null : Math.max(0, Math.ceil((expiresAt - now) / 1000))
}

function Expiry({ left }: { left: number | null }) {
  if (left === null) return <>Time-limited</>
  if (left <= 0) return <>Expired</>
  return (
    <span title="Counted from the server's own expiry, from when this page received it. The server's expiry decides.">
      Expires in <span className="num">{mmss(left)}</span>
    </span>
  )
}

function RailNote({ rail, payment }: { rail?: PaymentRail; payment?: PurchasePayment | null }) {
  return (
    <p className="rail-note">
      <Icon name="card" size={14} />
      <span>{railSentence(rail, payment)} No supplier is contacted.</span>
    </p>
  )
}

/** The booking mandate, in full, leading the trip column. */
export function ConfirmationGate({ pending, itinerary, busy, expiresAt, onConfirm, onCancel, onPrepareAgain, rail }: GateProps) {
  const self = useRevealOnMount<HTMLElement>()
  const left = useSecondsLeft(expiresAt)
  const expired = left === 0
  return (
    <section className="mandate" aria-labelledby="mandate-title" ref={self}>
      <div className="mandate-head">
        <span className="mandate-lock" aria-hidden="true"><Icon name="lock" size={20} strokeWidth={2} /></span>
        <div>
          <p className="kicker">Booking mandate · waiting for you</p>
          <h3 id="mandate-title">Approve booking</h3>
        </div>
      </div>

      <p className="mandate-lede">
        Nothing has been booked. The agent priced and held this trip and is waiting for your approval.
      </p>

      <div className="mandate-total">
        <span className="mandate-amount num">{money(pending.total_usd, true)}</span>
        <span className="mandate-sub">Flights, stay and activities — the total that would be booked</span>
      </div>

      {itinerary && (
        <ul className="mandate-facts">
          {itinerary.title && <li><Icon name="pin" size={13} /> {itinerary.title}</li>}
          <li><Icon name="calendar" size={13} /> {dateRange(itinerary.start_date, itinerary.end_date)}</li>
          <li><Icon name="users" size={13} /> {itinerary.travellers} traveller{itinerary.travellers === 1 ? '' : 's'}</li>
          <li><Icon name="ticket" size={13} /> {itinerary.item_count} item{itinerary.item_count === 1 ? '' : 's'}</li>
        </ul>
      )}

      <div className="mandate-bound">
        <span className="mandate-bound-label">Bound to</span>
        <ul>
          {BOUND_TO.map((b) => (
            <li key={b}><Icon name="check" size={12} strokeWidth={2.4} /> {b}</li>
          ))}
          <li className="is-clock"><Icon name="clock" size={12} /> <Expiry left={left} /></li>
        </ul>
      </div>

      {expired && (
        <p className="mandate-expired" role="status"><Icon name="clock" size={14} /> This approval expired</p>
      )}

      <div className="mandate-actions">
        <button type="button" className="btn btn-primary btn-lg" disabled={busy || expired} onClick={onConfirm}>
          <Icon name="shieldCheck" size={17} /> Approve booking
        </button>
        {expired && (
          <button type="button" className="btn btn-lg" disabled={busy} onClick={onPrepareAgain}>
            Prepare again
          </button>
        )}
        <button type="button" className="btn btn-ghost btn-lg" disabled={busy} onClick={onCancel}>
          Not now
        </button>
      </div>

      <RailNote rail={rail} />
    </section>
  )
}

/** The same mandate, compact, above the composer where the conversation is being read. */
export function MandateBanner({ pending, itinerary, busy, expiresAt, onConfirm, onCancel, onPrepareAgain }: GateProps) {
  const left = useSecondsLeft(expiresAt)
  const expired = left === 0
  return (
    <div className="mandate-bar" role="group" aria-labelledby="mandate-bar-title">
      <p className="sr-only" role="alert">
        Approval needed: {money(pending.total_usd, true)} for {counts(itinerary)}. Nothing is
        booked until you approve.
      </p>
      <span className="mandate-bar-icon" aria-hidden="true"><Icon name="lock" size={18} strokeWidth={2} /></span>
      <div className="mandate-bar-text">
        <p id="mandate-bar-title">
          <strong>Approve booking</strong> · <span className="num">{money(pending.total_usd, true)}</span>
        </p>
        <p className="mandate-bar-sub">
          {counts(itinerary)} · single use · {expired ? <strong>This approval expired</strong> : <Expiry left={left} />}
        </p>
      </div>
      <div className="mandate-bar-actions">
        <button type="button" className="btn btn-primary" disabled={busy || expired} onClick={onConfirm}>
          Approve
        </button>
        {expired && (
          <button type="button" className="btn" disabled={busy} onClick={onPrepareAgain}>
            Prepare again
          </button>
        )}
        <button type="button" className="btn btn-ghost" disabled={busy} onClick={onCancel}>
          Not now
        </button>
      </div>
    </div>
  )
}

/**
 * The receipt, leading the trip column while the booking is fresh. What it lists as checked
 * is the record the server wrote onto this booking, and only that; `onEvidence` saves it
 * with the rest of what this page received as a file.
 */
export function BookingConfirmed({
  booking, itinerary, onEvidence, rail,
}: {
  booking: Booking
  itinerary: Itinerary | null
  onEvidence?: () => void
  rail?: PaymentRail
}) {
  const self = useRevealOnMount<HTMLElement>()
  const record = booking.consent_record && typeof booking.consent_record === 'object' ? booking.consent_record : null
  const paid = !!booking.payment && !booking.payment.simulated
  return (
    <section className="receipt" aria-labelledby="receipt-title" ref={self}>
      <div className="receipt-head">
        <span className="receipt-badge" aria-hidden="true"><Icon name="check" size={20} strokeWidth={2.6} /></span>
        <div>
          <p className="kicker">{paid ? `Sandbox booking · ${booking.payment?.provider === 'visa_icc' ? 'Visa ICC sandbox payment' : 'Visa sandbox payment'}` : 'Sandbox booking'}</p>
          <h3 id="receipt-title">Booking confirmed</h3>
        </div>
      </div>

      <dl className="receipt-facts">
        <div>
          <dt>Reference</dt>
          <dd className="mono">{booking.booking_reference ?? 'Unavailable'}</dd>
        </div>
        {booking.total_usd !== undefined && (
          <div>
            <dt>Total</dt>
            <dd className="num">{money(booking.total_usd, true)}</dd>
          </div>
        )}
      </dl>

      {itinerary && (
        <ul className="mandate-facts">
          {itinerary.title && <li><Icon name="pin" size={13} /> {itinerary.title}</li>}
          <li><Icon name="calendar" size={13} /> {dateRange(itinerary.start_date, itinerary.end_date)}</li>
          <li><Icon name="users" size={13} /> {itinerary.travellers} traveller{itinerary.travellers === 1 ? '' : 's'}</li>
        </ul>
      )}

      {booking.reconciled && (
        <p className="receipt-reconciled">
          <Icon name="info" size={13} /> Confirmed from the stored record after a later step stopped.
        </p>
      )}

      {record
        ? <Consent record={record} title="Recorded by the server with this booking" />
        : <p className="receipt-missing">No server consent record for this booking (placed by an earlier build)</p>}

      <details className="receipt-policy">
        <summary>What the server requires before booking any trip</summary>
        <ul>
          {SERVER_POLICY.map((c) => <li key={c}>{c}</li>)}
        </ul>
      </details>

      <p className="receipt-note">Confirming again is refused rather than charged twice.</p>
      {onEvidence && (
        <div className="receipt-actions">
          <button type="button" className="btn btn-ghost btn-sm" title={EVIDENCE_HINT} onClick={onEvidence}>
            <Icon name="download" size={15} /> Download evidence
          </button>
        </div>
      )}
      <RailNote rail={rail} payment={booking.payment ?? null} />
    </section>
  )
}

/** Each check as the server recorded it. A value the hold never bound is shown as such, never as passed. */
function Consent({ record, title }: { record: ConsentRecord; title: string }) {
  const checks = Array.isArray(record.checks) ? record.checks : []
  return (
    <>
      <p className="receipt-checks-title">{title}</p>
      <ul className="receipt-checks">
        {checks.map((c, i) => {
          const passed = c.result === 'passed'
          return (
            <li key={`${c.check}-${i}`} className={passed ? 'is-passed' : 'is-unbound'} style={{ animationDelay: `${i * 45}ms` }}>
              <Icon name={passed ? 'checkCircle' : 'info'} size={14} />
              <span>{c.label || humanise(String(c.check ?? ''))}</span>
              {passed
                ? <span className="sr-only">: passed</span>
                : <span className="receipt-check-result">{c.result === 'not_bound' ? 'not bound' : humanise(String(c.result ?? 'unknown'))}</span>}
            </li>
          )
        })}
      </ul>
      <dl className="receipt-approval">
        <div><dt>Approved</dt><dd>{when(record.approved_at)}</dd></div>
        <div><dt>In your words</dt><dd>{record.approval_text ? `“${record.approval_text}”` : '—'}</dd></div>
      </dl>
    </>
  )
}

function when(ts: string | null | undefined): string {
  const d = ts ? new Date(ts) : null
  return d && !Number.isNaN(d.getTime())
    ? d.toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' })
    : 'Not recorded'
}

/** The receipt, compact, above the composer. */
export function BookingBanner({ booking }: { booking: Booking }) {
  return (
    <div className="booking-bar" role="status">
      <span className="booking-bar-icon" aria-hidden="true"><Icon name="check" size={16} strokeWidth={2.6} /></span>
      <p>
        <strong>Booking confirmed</strong>
        {booking.booking_reference && <> · <span className="mono">{booking.booking_reference}</span></>}
        {booking.total_usd !== undefined && <> · <span className="num">{money(booking.total_usd, true)}</span></>}
        <span className="booking-bar-sub"> · {paymentNote(booking.payment)}</span>
      </p>
    </div>
  )
}
