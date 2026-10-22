import type { Order, PendingConfirmation } from '../types'
import { Icon } from './Icon'
import { useNow, useRevealOnMount } from '../hooks'
import { mmss, money } from '../format'
import { BOUND_TO, EVIDENCE_HINT, SERVER_CHECKS } from '../evidence'

/*
 * The consent moment, and its receipt.
 *
 * The server is what enforces consent — `confirm_checkout` refuses to place an order
 * without a matching, unexpired, single-use confirmation from this shopper in this
 * conversation, and records the refusal as a guardrail. These blocks present a control
 * that exists rather than being the control: typing "yes" into the composer reaches the
 * same check, and the buttons are a convenience, not the gate.
 */

interface GateProps {
  pending: PendingConfirmation
  busy: boolean
  /** When the confirmation lapses, counted in this browser; null when unknown. */
  expiresAt: number | null
  onConfirm: () => void
  onCancel: () => void
}

function counts(p: PendingConfirmation): string {
  return `${p.item_count} item${p.item_count === 1 ? '' : 's'} · ${p.line_count} line${p.line_count === 1 ? '' : 's'}`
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
  if (left <= 0) return <>Likely expired — ask to check out again</>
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
      <span>Payment rail · integration point — not connected in this sandbox. No payment is taken.</span>
    </p>
  )
}

/** The purchase mandate, in full, leading the shop column. */
export function ConfirmationGate({ pending, busy, expiresAt, onConfirm, onCancel }: GateProps) {
  const self = useRevealOnMount<HTMLElement>()
  return (
    <section className="mandate" aria-labelledby="mandate-title" ref={self}>
      <div className="mandate-head">
        <span className="mandate-lock" aria-hidden="true"><Icon name="lock" size={20} strokeWidth={2} /></span>
        <div>
          <p className="kicker">Purchase mandate · waiting for you</p>
          <h3 id="mandate-title">Approve purchase</h3>
        </div>
      </div>

      <p className="mandate-lede">
        Nothing has been ordered. The agent priced this basket and is waiting for your approval.
      </p>

      <div className="mandate-total">
        <span className="mandate-amount num">{money(pending.order_total_usd)}</span>
        <span className="mandate-sub">{counts(pending)} · includes tax and shipping</span>
      </div>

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
          <Icon name="shieldCheck" size={17} /> Approve purchase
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
export function MandateBanner({ pending, busy, expiresAt, onConfirm, onCancel }: GateProps) {
  return (
    <div className="mandate-bar" role="group" aria-labelledby="mandate-bar-title">
      <p className="sr-only" role="alert">
        Approval needed: {money(pending.order_total_usd)} for {counts(pending)}. Nothing is
        ordered until you approve.
      </p>
      <span className="mandate-bar-icon" aria-hidden="true"><Icon name="lock" size={18} strokeWidth={2} /></span>
      <div className="mandate-bar-text">
        <p id="mandate-bar-title">
          <strong>Approve purchase</strong> · <span className="num">{money(pending.order_total_usd)}</span>
        </p>
        <p className="mandate-bar-sub">
          {counts(pending)} · single use · <Expiry expiresAt={expiresAt} />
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
 * The receipt, leading the shop column while the order is fresh. `onEvidence` saves the
 * record behind it — the mandate, the approval and every check — as a file.
 */
export function OrderPlaced({ order, onEvidence }: { order: Order; onEvidence?: () => void }) {
  const self = useRevealOnMount<HTMLElement>()
  return (
    <section className="receipt" aria-labelledby="receipt-title" ref={self}>
      <div className="receipt-head">
        <span className="receipt-badge" aria-hidden="true"><Icon name="check" size={20} strokeWidth={2.6} /></span>
        <div>
          <p className="kicker">Sandbox order</p>
          <h3 id="receipt-title">Order confirmed</h3>
        </div>
      </div>

      <dl className="receipt-facts">
        <div>
          <dt>Reference</dt>
          <dd className="mono">{order.order_reference ?? 'Unavailable'}</dd>
        </div>
        {order.order_total_usd !== undefined && (
          <div>
            <dt>Total</dt>
            <dd className="num">{money(order.order_total_usd)}</dd>
          </div>
        )}
      </dl>

      <p className="receipt-checks-title">Checks the server enforced before placing it</p>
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
export function OrderBanner({ order }: { order: Order }) {
  return (
    <div className="order-bar" role="status">
      <span className="order-bar-icon" aria-hidden="true"><Icon name="check" size={16} strokeWidth={2.6} /></span>
      <p>
        <strong>Order confirmed</strong>
        {order.order_reference && <> · <span className="mono">{order.order_reference}</span></>}
        {order.order_total_usd !== undefined && <> · <span className="num">{money(order.order_total_usd)}</span></>}
        <span className="order-bar-sub"> · sandbox — no payment taken</span>
      </p>
    </div>
  )
}
