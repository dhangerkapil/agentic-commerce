import type { Cart, CartLine } from '../types'
import { money, days, int } from '../format'

interface Props {
  cart: Cart | null
}

/**
 * The cart, as the store holds it.
 *
 * This panel never renders anything the model said. The server rebuilds it from the
 * persisted document and reprices it on every read, precisely so that the basket a
 * shopper is looking at is the basket that would be charged — if the reply and the
 * document ever disagree, the document is right and this is what shows it.
 *
 * That is also why every line of the money block is here rather than summarised into a
 * single total. Subtotal, discount, shipping and tax are four separate claims, and a
 * panel that shows only the last one gives a shopper no way to notice that the shipping
 * they were promised as free is being charged.
 */
export function CartPanel({ cart }: Props) {
  if (!cart || cart.line_count === 0) {
    return (
      <section className="panel grow">
        <div className="panel-head"><h2>Cart</h2></div>
        <div className="panel-body">
          <p className="empty">
            Your cart is empty.<br />
            Tell the concierge what you're looking for and anything you add builds here.
          </p>
        </div>
      </section>
    )
  }

  const ordered = cart.cart_status === 'ordered'
  const budget = cart.budget_usd ?? 0
  const used = budget > 0 ? cart.order_total_usd / budget : 0
  const over = budget > 0 && cart.order_total_usd > budget

  return (
    <section className="panel grow">
      <div className="panel-head">
        <h2>Cart</h2>
        <div className="spacer" />
        <span className={`chip ${ordered ? 'chip-live' : ''}`}>
          <span className={`dot ${ordered ? 'dot-ok' : 'dot-idle'}`} />
          {ordered ? 'Ordered' : 'Draft'}
        </span>
      </div>

      <div className="panel-body flush" style={{ flex: 1 }}>
        <div className="trip-head">
          <h3 className="trip-title">
            {int(cart.item_count)} item{cart.item_count === 1 ? '' : 's'}
          </h3>
          <p className="trip-sub">
            {cart.line_count} line{cart.line_count === 1 ? '' : 's'} ·{' '}
            arriving in {days(cart.estimated_delivery_days)}
          </p>
          {ordered && (
            <p className="trip-reference">
              {cart.order_reference
                ? <>Order reference: <strong>{cart.order_reference}</strong></>
                : 'Order reference unavailable.'}
            </p>
          )}
          <div className="trip-chips">
            {cart.free_shipping && <span className="chip chip-live">Free shipping</span>}
            {cart.promotion?.applied && (
              <span className="chip chip-live" title={cart.promotion.label}>
                {cart.promotion.code}
              </span>
            )}
            {budget > 0 && (
              <span className={`chip ${over ? 'chip-sim' : ''}`}>Budget {money(budget)}</span>
            )}
          </div>
        </div>

        {/*
          Repricing and stock loss, first and loud. These are the two ways a cart can
          change without the shopper touching it, and a shopper who discovers either at
          the payment screen has been ambushed. The agent says so in the reply too; this
          is the copy that survives a scrolled-away conversation.
        */}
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

        <div className="money">
          <div>
            <div className="k">Subtotal</div>
            <div className="v">{money(cart.subtotal_usd)}</div>
          </div>
          <div>
            <div className="k">Discount</div>
            <div className={`v ${cart.discount_usd > 0 ? 'ok' : ''}`}>
              {cart.discount_usd > 0 ? `−${money(cart.discount_usd)}` : '—'}
            </div>
          </div>
          <div>
            <div className="k">Shipping</div>
            <div className={`v ${cart.free_shipping ? 'ok' : ''}`}>
              {cart.free_shipping ? 'Free' : money(cart.shipping_usd)}
            </div>
          </div>
          <div>
            <div className="k">Tax</div>
            <div className="v">{money(cart.tax_usd)}</div>
          </div>
        </div>

        <div className="total-row">
          <span className="k">Order total</span>
          <span className={`v ${over ? 'warn' : ordered ? 'ok' : ''}`}>
            {money(cart.order_total_usd)}
          </span>
        </div>

        {budget > 0 && (
          <div style={{ padding: '10px 14px 2px' }}>
            <div className="budget-track">
              <div
                className="budget-fill"
                style={{
                  width: `${Math.min(used * 100, 100)}%`,
                  background: over ? 'var(--danger)' : used > 0.85 ? 'var(--warn)' : 'var(--ok)',
                }}
              />
            </div>
            <div style={{ fontSize: 11.5, color: over ? 'var(--warn)' : 'var(--ink-3)', marginTop: 5 }}>
              {Math.round(used * 100)}% of budget
              {over && ` · ${money(cart.order_total_usd - budget)} over`}
            </div>
          </div>
        )}

        {!cart.free_shipping && cart.amount_to_free_shipping_usd > 0 && (
          <p className="nudge">
            {money(cart.amount_to_free_shipping_usd)} more qualifies for free shipping.
          </p>
        )}

        <div className="group-head">
          Items <span className="count">{cart.line_count}</span>
        </div>
        {cart.lines.map((l) => <Line key={l.product_id} line={l} />)}

        <div style={{ padding: '4px 14px 14px', fontSize: 11, color: 'var(--ink-3)', fontFamily: 'var(--mono)' }}>
          {cart.cart_id}
        </div>
      </div>
    </section>
  )
}

function Line({ line }: { line: CartLine }) {
  const facts: Array<[string, 'plain' | 'good' | 'miss']> = []
  if (line.quantity > 1) facts.push([`× ${line.quantity} @ ${money(line.unit_price_usd)}`, 'plain'])
  if (line.discount_pct) facts.push([`${line.discount_pct}% off list`, 'good'])
  if (line.shipping_days !== undefined) facts.push([days(line.shipping_days), 'plain'])
  if (line.return_window_days) facts.push([`${line.return_window_days}-day returns`, 'plain'])
  if (!line.in_stock) facts.push(['out of stock', 'miss'])
  else if ((line.stock_units ?? 99) < line.quantity) facts.push([`only ${line.stock_units} left`, 'miss'])

  return (
    <div className="offer">
      <div className="offer-top">
        <div className="offer-title">{line.title}</div>
        <div className="offer-price">{money(line.line_total_usd)}</div>
      </div>
      <div className="offer-sub">{line.brand} · {line.category}</div>
      {facts.length > 0 && (
        <div className="offer-facts">
          {facts.map(([t, kind], i) => (
            <span key={i} className={`fact${kind === 'good' ? ' fact-good' : kind === 'miss' ? ' fact-miss' : ''}`}>{t}</span>
          ))}
        </div>
      )}
      <div className="offer-id">{line.product_id}</div>
    </div>
  )
}
