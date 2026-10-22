import { useEffect, useRef } from 'react'
import type { Cart, CartLine } from '../types'
import { Icon } from './Icon'
import { categoryGlyph, categoryTone } from '../catalog'
import { days, int, money } from '../format'
import { reveal } from '../hooks'

interface Props {
  cart: Cart | null
  /** The per-order ceiling the server enforces, when the build reports it. */
  spendLimit?: number
  /** A non-empty draft with nothing pending: offer the checkout request. */
  canCheckout: boolean
  /** Why checkout cannot be asked for right now, or empty when it can. */
  blocked: string
  onCheckout: () => void
}

/**
 * The cart, as the store holds it.
 *
 * This panel never renders anything the model said. The server rebuilds it from the
 * persisted document and reprices it on every read, so the basket on screen is the
 * basket that would be charged — if the reply and the document ever disagree, the
 * document is right and this is what shows it.
 *
 * That is why every line of the money block is here rather than a single total, and why
 * repricing, stock loss, the shopper's budget and the agent's spend limit are drawn in
 * full: they are the trust features, and a shopper should meet them here rather than at
 * a payment screen.
 */
export function CartPanel({ cart, spendLimit, canCheckout, blocked, onCheckout }: Props) {
  const empty = !cart || cart.line_count === 0
  const ordered = cart?.cart_status === 'ordered'

  // The shop column scrolls as one, so a change to the lines — the consequence of the turn
  // that just ran — is brought into view rather than left below the products.
  const self = useRef<HTMLElement>(null)
  const lines = cart?.lines.map((l) => `${l.product_id}:${l.quantity}`).join('|') ?? ''
  const seen = useRef<string | null>(null)
  useEffect(() => {
    if (seen.current !== null && seen.current !== lines && lines) reveal(self.current)
    seen.current = lines
  }, [lines])

  return (
    <section className="card cart" id="cart-card" aria-labelledby="cart-title" ref={self}>
      <header className="card-head">
        <span className="card-icon" aria-hidden="true"><Icon name="cart" size={16} /></span>
        <h3 id="cart-title">Cart</h3>
        {!empty && <span className="count-pill num">{int(cart!.item_count)} item{cart!.item_count === 1 ? '' : 's'}</span>}
        <div className="spacer" />
        {!empty && (
          <span className={`state-chip ${ordered ? 'is-pass' : 'is-draft'}`}>
            <span className="state-dot" aria-hidden="true" />
            {ordered ? 'Ordered' : 'Draft'}
          </span>
        )}
      </header>

      {empty ? (
        <div className="cart-empty">
          <span className="cat-tile cat-other" aria-hidden="true"><Icon name="cart" size={18} /></span>
          <p>
            <strong>Your cart is empty.</strong> Anything the agents add appears here, priced
            line by line.
          </p>
        </div>
      ) : (
        <CartBody
          cart={cart!}
          ordered={ordered}
          spendLimit={spendLimit}
          canCheckout={canCheckout}
          blocked={blocked}
          onCheckout={onCheckout}
        />
      )}
    </section>
  )
}

function CartBody({
  cart, ordered, spendLimit, canCheckout, blocked, onCheckout,
}: Omit<Props, 'cart'> & { cart: Cart; ordered: boolean }) {
  const total = cart.order_total_usd
  const budget = cart.budget_usd ?? 0
  const overBudget = budget > 0 && total > budget
  const overLimit = !!spendLimit && total > spendLimit

  return (
    <div className="cart-body">
      {/* Repricing and stock loss, first and loud: the two ways a cart changes without
          the shopper touching it. The agent says so in its reply too; this is the copy
          that survives a scrolled-away conversation. */}
      {cart.repriced?.length > 0 && (
        <div className="alert alert-warn">
          <strong>Prices changed since you added these.</strong>
          <ul>
            {cart.repriced.map((r) => (
              <li key={r.product_id}>
                {r.title ?? r.product_id}: {money(r.was_usd)} → {money(r.now_usd)}
              </li>
            ))}
          </ul>
        </div>
      )}
      {cart.unavailable_product_ids?.length > 0 && (
        <div className="alert alert-danger">
          <strong>Out of stock and cannot be ordered:</strong>{' '}
          {cart.unavailable_product_ids.join(', ')}
        </div>
      )}

      <ul className="cart-lines">
        {cart.lines.map((l) => <Line key={l.product_id} line={l} />)}
      </ul>

      <dl className="totals">
        <div><dt>Subtotal</dt><dd className="num">{money(cart.subtotal_usd)}</dd></div>
        <div>
          <dt>Discount{cart.promotion?.applied && cart.promotion.code ? ` · ${cart.promotion.code}` : ''}</dt>
          <dd className={`num${cart.discount_usd > 0 ? ' is-good' : ''}`}>
            {cart.discount_usd > 0 ? `−${money(cart.discount_usd)}` : '—'}
          </dd>
        </div>
        <div>
          <dt>Shipping</dt>
          <dd className={`num${cart.free_shipping ? ' is-good' : ''}`}>
            {cart.free_shipping ? 'Free' : money(cart.shipping_usd)}
          </dd>
        </div>
        <div><dt>Tax</dt><dd className="num">{money(cart.tax_usd)}</dd></div>
        <div className="totals-total">
          <dt>Order total</dt>
          <dd className={`num${overBudget || overLimit ? ' is-warn' : ordered ? ' is-good' : ''}`}>{money(total)}</dd>
        </div>
      </dl>

      <p className="cart-meta">
        <Icon name="truck" size={13} /> Arrives in {days(cart.estimated_delivery_days)}
        {cart.line_count > 1 && <> · {cart.line_count} lines</>}
      </p>

      {!cart.free_shipping && cart.amount_to_free_shipping_usd > 0 && (
        <p className="nudge">{money(cart.amount_to_free_shipping_usd)} more qualifies for free shipping.</p>
      )}

      {budget > 0 && (
        <Meter
          label="Your budget"
          glyph="bag"
          value={total}
          max={budget}
          text={`${money(total)} of your ${money(budget, false)} budget`}
          note={overBudget ? `${money(total - budget)} over the budget you gave the agent.` : undefined}
          warn={overBudget}
        />
      )}

      {spendLimit ? (
        <Meter
          label="Spend limit"
          glyph="shield"
          value={total}
          max={spendLimit}
          text={`${money(total)} of ${money(spendLimit, false)} agent limit per order`}
          note={overLimit
            ? 'Over the per-order limit — the server will refuse to place this order.'
            : 'Enforced by the server at checkout, whatever the agent is told.'}
          warn={overLimit}
        />
      ) : null}

      {canCheckout && (
        <button
          type="button"
          className="btn btn-primary btn-block btn-lg"
          disabled={!!blocked}
          title={blocked || 'Ask the concierge to prepare checkout. Nothing is ordered until you approve.'}
          onClick={onCheckout}
        >
          <Icon name="lock" size={16} /> Check out
        </button>
      )}

      <p className="cart-id">
        {ordered && cart.order_reference && <>Order <strong>{cart.order_reference}</strong> · </>}
        {cart.cart_id}
      </p>
    </div>
  )
}

function Meter({
  label, glyph, value, max, text, note, warn,
}: {
  label: string
  glyph: 'shield' | 'bag'
  value: number
  max: number
  text: string
  note?: string
  warn: boolean
}) {
  const share = max > 0 ? Math.min(value / max, 1) : 0
  return (
    <div className={`meter${warn ? ' is-warn' : ''}`}>
      <div className="meter-head">
        <span className="meter-label"><Icon name={glyph} size={13} /> {label}</span>
        <span className="meter-text num">{text}</span>
      </div>
      <div className="meter-track" aria-hidden="true">
        <span className="meter-fill" style={{ width: `${Math.max(share * 100, 1)}%` }} />
      </div>
      {note && <p className="meter-note">{note}</p>}
    </div>
  )
}

function Line({ line }: { line: CartLine }) {
  const facts: Array<[string, 'plain' | 'good' | 'miss']> = []
  if (line.discount_pct) facts.push([`${Math.round(line.discount_pct)}% off list`, 'good'])
  if (line.return_window_days) facts.push([`${line.return_window_days}-day returns`, 'plain'])
  if (!line.in_stock) facts.push(['Out of stock', 'miss'])
  else if ((line.stock_units ?? 99) < line.quantity) facts.push([`Only ${line.stock_units} left`, 'miss'])
  else if ((line.stock_units ?? 99) <= 3) facts.push([`Only ${line.stock_units} left`, 'plain'])

  return (
    <li className="cart-line">
      <span className={`cat-tile cat-sm ${categoryTone(line.category)}`} aria-hidden="true">
        <Icon name={categoryGlyph(line.category)} size={16} />
      </span>
      <div className="cart-line-main">
        <p className="cart-line-title">{line.title}</p>
        <p className="cart-line-sub">
          <span className="num">Qty {line.quantity} × {money(line.unit_price_usd)}</span>
          {' · '}{line.product_id}
        </p>
        {facts.length > 0 && (
          <ul className="fact-chips">
            {facts.map(([t, kind]) => <li key={t} className={`fact is-${kind}`}>{t}</li>)}
          </ul>
        )}
      </div>
      <span className="cart-line-total num">{money(line.line_total_usd)}</span>
    </li>
  )
}
