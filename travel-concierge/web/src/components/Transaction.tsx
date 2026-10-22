import type { Booking, Itinerary, PendingConfirmation } from '../types'
import { Icon } from './Icon'
import { useNow, useRevealOnMount } from '../hooks'
import { dateRange, mmss, money } from '../format'
import { BOUND_TO, EVIDENCE_HINT, SERVER_CHECKS } from '../evidence'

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
  /** When the confirmation lapses, counted in this browser; null when unknown. */
  expiresAt: number | null
  onConfirm: () => void
  onCancel: () => void
}

function counts(it: Itinerary | null): string {
  if (!it) return 'This itinerary'
  return [
    `${it.item_count} item${it.item_count === 1 ? '' : 's'}`,
    `${it.travellers} traveller${it.travellers === 1 ? '' : 's'}`,
  ].join(' · ')
}

/**
 * Time left on the confirmation, as an approximation.
 *
 * Counted from when this browser first saw the hold, which is a little after the server
 * created it — so it errs long, and says so. The server's own expiry is what decides.
 */
function Expiry({ expiresAt }: { expiresAt: number | null }) {
  const now = useNow(expiresAt !== null)
  if (expiresAt === null) return <>Time-limited</>
  const left = Math.round((expiresAt - now) / 1000)
  if (left <= 0) return <>Likely expired — ask to book again</>
  return (
    <span title="Approximate: counted in this browser from when the approval appeared. The server's own expiry decides.">
      Expires in ≈ <span className="num">{mmss(left)}</span>
    </span>
  )
}

function RailNote() {
  return (
    <p className="rail-note">
      <Icon name="card" size={14} />
      <span>
        Payment rail · integration point — not connected in this sandbox. No payment is taken
        and no supplier is contacted.
      </span>
    </p>
  )
}

/** The booking mandate, in full, leading the trip column. */
export function ConfirmationGate({ pending, itinerary, busy, expiresAt, onConfirm, onCancel }: GateProps) {
  const self = useRevealOnMount<HTMLElement>()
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
          <li className="is-clock"><Icon name="clock" size={12} /> <Expiry expiresAt={expiresAt} /></li>
        </ul>
      </div>

      <div className="mandate-actions">
        <button type="button" className="btn btn-primary btn-lg" disabled={busy} onClick={onConfirm}>
          <Icon name="shieldCheck" size={17} /> Approve booking
        </button>
        <button type="button" className="btn btn-ghost btn-lg" disabled={busy} onClick={onCancel}>
          Not now
        </button>
      </div>

      <RailNote />
    </section>
  )
}

/** The same mandate, compact, above the composer where the conversation is being read. */
export function MandateBanner({ pending, itinerary, busy, expiresAt, onConfirm, onCancel }: GateProps) {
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
          {counts(itinerary)} · single use · <Expiry expiresAt={expiresAt} />
        </p>
      </div>
      <div className="mandate-bar-actions">
        <button type="button" className="btn btn-primary" disabled={busy} onClick={onConfirm}>
          Approve
        </button>
        <button type="button" className="btn btn-ghost" disabled={busy} onClick={onCancel}>
          Not now
        </button>
      </div>
    </div>
  )
}

/**
 * The receipt, leading the trip column while the booking is fresh. `onEvidence` saves the
 * record behind it — the mandate, the approval and every check — as a file.
 */
export function BookingConfirmed({
  booking, itinerary, onEvidence,
}: {
  booking: Booking
  itinerary: Itinerary | null
  onEvidence?: () => void
}) {
  const self = useRevealOnMount<HTMLElement>()
  return (
    <section className="receipt" aria-labelledby="receipt-title" ref={self}>
      <div className="receipt-head">
        <span className="receipt-badge" aria-hidden="true"><Icon name="check" size={20} strokeWidth={2.6} /></span>
        <div>
          <p className="kicker">Sandbox booking</p>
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

      <p className="receipt-checks-title">Checks the server enforced before booking it</p>
      <ul className="receipt-checks">
        {SERVER_CHECKS.map((c, i) => (
          <li key={c} style={{ animationDelay: `${i * 45}ms` }}>
            <Icon name="checkCircle" size={14} /> {c}
          </li>
        ))}
      </ul>

      <p className="receipt-note">Confirming again is refused rather than charged twice.</p>
      {onEvidence && (
        <div className="receipt-actions">
          <button type="button" className="btn btn-ghost btn-sm" title={EVIDENCE_HINT} onClick={onEvidence}>
            <Icon name="download" size={15} /> Download evidence
          </button>
        </div>
      )}
      <RailNote />
    </section>
  )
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
        <span className="booking-bar-sub"> · sandbox — no payment taken</span>
      </p>
    </div>
  )
}
