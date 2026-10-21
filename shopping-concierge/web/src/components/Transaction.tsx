import type { PendingConfirmation, Order } from '../types'
import { money } from '../format'

/**
 * The confirmation gate.
 *
 * Rendered as a distinct, unmissable block rather than as another chat bubble, because
 * this is the one moment in the conversation where the next message commits money. The
 * server is what actually enforces it — `confirm_checkout` refuses to place an order
 * without a matching, unexpired confirmation record, and refusing is recorded as a
 * guardrail — so this is a presentation of a control that exists, not the control
 * itself. Typing "yes" into the composer works identically; the buttons are a
 * convenience, not the gate.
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
        Nothing has been ordered. The agent has priced this basket and is waiting for you
        to confirm.
      </p>
      <span className="gate-total">{money(pending.order_total_usd)}</span>
      <p className="gate-sub">
        {pending.item_count} item{pending.item_count === 1 ? '' : 's'} across{' '}
        {pending.line_count} line{pending.line_count === 1 ? '' : 's'} · includes tax and shipping
      </p>
      <div className="gate-actions">
        <button className="btn" disabled={busy} onClick={onConfirm}>
          Confirm and order
        </button>
        <button className="btn btn-ghost-danger" disabled={busy} onClick={onCancel}>
          Not yet
        </button>
      </div>
      <p style={{ margin: '10px 0 0', fontSize: 11.5, opacity: 0.85 }}>
        Simulated checkout — no merchant is contacted and no payment is taken.
      </p>
    </div>
  )
}

export function OrderPlaced({ order }: { order: Order }) {
  return (
    <div className="booked" role="status" aria-live="polite">
      <h3><span aria-hidden="true">✓</span> Order placed</h3>
      {order.order_reference && <div className="ref">{order.order_reference}</div>}
      <p>
        {order.order_total_usd !== undefined && `${money(order.order_total_usd)} · `}
        Simulated order. Confirming again is refused rather than charged twice.
      </p>
    </div>
  )
}
