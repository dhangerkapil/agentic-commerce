import type { PendingConfirmation, Booking } from '../types'
import { money } from '../format'

/**
 * The confirmation gate.
 *
 * Rendered as a distinct, unmissable block rather than as another chat bubble, because
 * this is the one moment in the conversation where the next message commits money. The
 * server is what actually enforces it — the booking tool refuses to charge without a
 * matching confirmation record, and refusing is recorded as a guardrail — so this is a
 * presentation of a control that exists, not the control itself. Typing "yes" into the
 * composer works identically; the buttons are a convenience, not the gate.
 */
export function ConfirmationGate({
  pending, busy, onConfirm, onCancel,
}: {
  pending: PendingConfirmation
  busy: boolean
  onConfirm: () => void
  onCancel: () => void
}) {
  return (
    <div className="gate" role="alertdialog" aria-live="assertive" aria-label="Confirmation required">
      <h3><span aria-hidden="true">⛨</span> Confirmation required</h3>
      <p>
        Nothing has been booked. The agent has priced and held this trip and is waiting
        for you to confirm.
      </p>
      <span className="gate-total">{money(pending.total_usd, true)}</span>
      <div className="gate-actions">
        <button className="btn" disabled={busy} onClick={onConfirm}>
          Confirm and book
        </button>
        <button className="btn btn-ghost-danger" disabled={busy} onClick={onCancel}>
          Not yet
        </button>
      </div>
      <p style={{ margin: '10px 0 0', fontSize: 11.5, opacity: 0.85 }}>
        Simulated checkout — no supplier is contacted and no payment is taken.
      </p>
    </div>
  )
}

export function BookingConfirmed({ booking }: { booking: Booking }) {
  return (
    <div className="booked" role="status" aria-live="polite">
      <h3><span aria-hidden="true">✓</span> Booked</h3>
      {booking.booking_reference && (
        <div className="ref">{booking.booking_reference}</div>
      )}
      <p>
        {booking.total_usd !== undefined && `${money(booking.total_usd, true)} · `}
        Simulated booking. Confirming again is refused rather than charged twice.
      </p>
    </div>
  )
}
