import { useEffect, useState } from 'react'
import type { Comparison, Product } from '../types'
import type { Fit } from '../turn'
import { Icon } from './Icon'
import { categoryGlyph, categoryTone, specChips } from '../catalog'
import { days, int, money } from '../format'

interface Props {
  products: Product[]
  comparison: Comparison | null
  /** Decision-1 fit scores from this turn's ranking, by product id. */
  fit: Record<string, Fit>
  /** Quantities already in the draft cart, by product id. */
  inCart: Record<string, number>
  /** Why adding is not possible right now, or empty when it is. */
  blocked: string
  onAdd: (product: Product) => void
}

/**
 * What the agent found, and — when it ranked them — why.
 *
 * Fed from the session's offer cache rather than this turn's tool payload, so it keeps
 * showing what the shopper saw two turns ago instead of emptying itself the moment they
 * ask a follow-up. "Add the second one" only means something if the second one is still
 * visible.
 *
 * When a comparison has happened the ranking leads: the same products in the order the
 * agent chose, each with the reasons it gave, then the tradeoffs. A recommendation with
 * its reasoning removed is just an assertion.
 */
export function ProductStrip({ products, comparison, fit, inCart, blocked, onAdd }: Props) {
  const ranked = comparison?.ranked ?? []
  const byId = new Map(products.map((p) => [p.product_id, p]))
  const rankOf = new Map(ranked.map((r) => [r.product_id, r]))

  // Without a comparison, Decision-1's fit scores order the list — and that order is kept
  // while the same products stay on screen, so the cards do not jump back when the next
  // turn (which carries no ranking) arrives.
  const rest = products.filter((p) => !rankOf.has(p.product_id))
  const fitOrder = ranked.length || !rest.some((p) => fit[p.product_id])
    ? null
    : [...rest].sort((a, b) => (fit[b.product_id]?.score ?? -1) - (fit[a.product_id]?.score ?? -1))
        .map((p) => p.product_id)
  const [pinned, setPinned] = useState<string[]>([])
  const fitKey = fitOrder?.join('|') ?? ''
  useEffect(() => {
    if (fitKey) setPinned(fitKey.split('|'))
  }, [fitKey])
  const order = fitOrder ?? (sameSet(pinned, rest.map((p) => p.product_id)) ? pinned : null)
  if (order) rest.sort((a, b) => order.indexOf(a.product_id) - order.indexOf(b.product_id))

  // Ranked first, in rank order; then everything else still on offer.
  const ordered: Product[] = [
    ...ranked.map((r) => byId.get(r.product_id) ?? fromRanked(r)),
    ...rest,
  ]
  const scored = ordered.some((p) => fit[p.product_id])
  const topFit = !comparison?.winner_id && fitOrder ? fitOrder[0] : undefined

  return (
    <section className="card products" aria-labelledby="products-title">
      <header className="card-head">
        <span className="card-icon" aria-hidden="true"><Icon name="search" size={16} /></span>
        <h3 id="products-title">{ranked.length ? 'Compared for you' : 'Products'}</h3>
        {ordered.length > 0 && <span className="count-pill num">{ordered.length}</span>}
        <div className="spacer" />
        {scored && (
          <span className="d1-chip" title="Fit scored by Decision-1 against your request">
            <Icon name="decision" size={13} /> Decision-1 fit
          </span>
        )}
      </header>

      {ranked.length > 0 && (comparison!.need || comparison!.criteria.length > 0) && (
        <p className="products-need">
          {comparison!.need && <>Ranked for <strong>“{comparison!.need}”</strong></>}
          {comparison!.criteria.length > 0 && (
            <> · weighing {comparison!.criteria.slice(0, 4).map(human).join(', ')}</>
          )}
        </p>
      )}
      {comparison?.cross_category && (
        <div className="alert alert-warn">
          <strong>Different categories.</strong> The ranking uses price, rating and
          availability only — specifications are not comparable across categories.
        </div>
      )}
      {comparison && !comparison.cross_category && comparison.note && (
        <p className="nudge">{comparison.note}</p>
      )}

      {ordered.length === 0 ? (
        <div className="empty-state">
          <span className="empty-tiles" aria-hidden="true">
            <span className="cat-tile cat-laptops"><Icon name="laptop" size={18} /></span>
            <span className="cat-tile cat-coffee-machines"><Icon name="coffee" size={18} /></span>
            <span className="cat-tile cat-monitors"><Icon name="monitor" size={18} /></span>
          </span>
          <p className="empty-title">Products the agents find appear here</p>
          <p className="empty-text">Priced, rated and compared — with the reasons for each match.</p>
        </div>
      ) : (
        <ul className="product-grid">
          {ordered.map((p) => (
            <ProductCard
              key={p.product_id}
              p={p}
              rank={rankOf.get(p.product_id)?.rank}
              best={!!comparison && comparison.winner_id === p.product_id}
              topFit={p.product_id === topFit}
              reasons={rankOf.get(p.product_id)?.why ?? p.match_reasons ?? []}
              fit={fit[p.product_id]}
              qty={inCart[p.product_id] ?? 0}
              blocked={blocked}
              onAdd={onAdd}
            />
          ))}
        </ul>
      )}

      {comparison && comparison.tradeoffs.length > 0 && (
        <details className="tradeoffs">
          <summary>
            What you give up <span className="count-pill num">{comparison.tradeoffs.length}</span>
          </summary>
          {comparison.tradeoffs.map((t, i) => (
            <div className="tradeoff" key={i}>
              <p className="tradeoff-head">
                {t.preferred_title} <span className="vs">vs</span> {t.alternative_title}
              </p>
              <ul>
                {t.notes.map((n, j) => <li key={j}>{n}</li>)}
              </ul>
            </div>
          ))}
        </details>
      )}
    </section>
  )
}

function ProductCard({
  p, rank, best, topFit, reasons, fit, qty, blocked, onAdd,
}: {
  p: Product
  rank?: number
  best: boolean
  /** Decision-1's highest fit, marked when no comparison named a winner. */
  topFit: boolean
  reasons: string[]
  fit?: Fit
  qty: number
  blocked: string
  onAdd: (product: Product) => void
}) {
  const chips = specChips(p.category, p.attributes)
  const discount = p.list_price_usd && p.list_price_usd > p.price_usd ? Math.round(p.discount_pct ?? 0) : 0
  const reason = !p.in_stock ? 'Out of stock' : blocked

  return (
    <li className={`pcard${best ? ' is-best' : ''}`}>
      <div className="pcard-top">
        <span className={`cat-tile ${categoryTone(p.category)}`} aria-hidden="true">
          <Icon name={categoryGlyph(p.category)} size={22} />
        </span>
        <div className="pcard-brand">
          <span className="pcard-brandname">{p.brand}</span>
          <span className="pcard-sub">{p.subcategory || p.category}</span>
        </div>
        {best ? (
          <span className="best-badge"><Icon name="sparkle" size={12} /> Best match</span>
        ) : topFit ? (
          <span className="topfit-badge" title="Highest Decision-1 fit score in this set">
            <Icon name="decision" size={12} /> Top fit
          </span>
        ) : rank ? (
          <span className="rank-badge num">#{rank}</span>
        ) : null}
      </div>

      <h4 className="pcard-title">{p.title}</h4>
      <p className="pcard-id">{p.product_id}</p>

      <div className="pcard-price">
        <span className="price num">{money(p.price_usd)}</span>
        {discount > 0 && (
          <>
            <s className="list-price num" aria-label={`List price ${money(p.list_price_usd)}`}>{money(p.list_price_usd)}</s>
            <span className="disc-badge num">−{discount}%</span>
          </>
        )}
      </div>

      {p.rating ? <Rating rating={p.rating} reviews={p.review_count} /> : null}

      {chips.length > 0 && (
        <ul className="spec-chips" aria-label="Key specs">
          {chips.map((c) => <li key={c}>{c}</li>)}
        </ul>
      )}

      {reasons.length > 0 && (
        <ul className="ticks" aria-label="Why it matched">
          {reasons.slice(0, 3).map((r, i) => (
            <li key={i}><Icon name="check" size={12} strokeWidth={2.4} /> {r}</li>
          ))}
        </ul>
      )}

      {fit && (
        <div className="fit" title="Decision-1 scored this candidate against your request">
          <span className="fit-label"><Icon name="decision" size={12} /> Decision-1 fit</span>
          <span className="fit-track" aria-hidden="true">
            <span className="fit-fill" style={{ width: `${(fit.score / fit.max) * 100}%` }} />
          </span>
          <span className="fit-val num">{fit.score.toFixed(1)} / {fit.max}</span>
        </div>
      )}

      <div className="pcard-foot">
        <Stock p={p} />
        {qty > 0 && <span className="incart"><Icon name="cart" size={12} /> In cart{qty > 1 ? ` ×${qty}` : ''}</span>}
      </div>

      <button
        type="button"
        className="btn btn-soft btn-block"
        disabled={!!reason}
        title={reason || `Ask the concierge to add ${p.title}`}
        onClick={() => onAdd(p)}
      >
        <Icon name="cart" size={15} /> Add to cart
      </button>
    </li>
  )
}

function Rating({ rating, reviews }: { rating: number; reviews?: number }) {
  return (
    <div
      className="rating"
      role="img"
      aria-label={`Rated ${rating.toFixed(1)} out of 5${reviews ? ` from ${int(reviews)} reviews` : ''}`}
    >
      <span className="rating-stars" aria-hidden="true">
        ★★★★★<span className="rating-stars-fill" style={{ width: `${(rating / 5) * 100}%` }}>★★★★★</span>
      </span>
      <span className="rating-val num">{rating.toFixed(1)}</span>
      {reviews ? <span className="rating-n num">({int(reviews)})</span> : null}
    </div>
  )
}

function Stock({ p }: { p: Product }) {
  if (!p.in_stock) return <span className="stock is-out"><Icon name="ban" size={12} /> Out of stock</span>
  const ship = p.shipping_days === undefined ? '' : p.shipping_days <= 1 ? ` · ships ${days(p.shipping_days)}` : ` · ships in ${days(p.shipping_days)}`
  if ((p.stock_units ?? 99) <= 3) {
    return <span className="stock is-low"><Icon name="alert" size={12} /> Only {p.stock_units} left{ship}</span>
  }
  return <span className="stock is-in"><Icon name="truck" size={12} /> In stock{ship}</span>
}

/** A ranked row whose full listing is no longer in the offer cache. */
function fromRanked(r: Comparison['ranked'][number]): Product {
  return {
    product_id: r.product_id, title: r.title, brand: r.brand, category: '', price_usd: r.price_usd,
    currency: 'USD', rating: r.rating, in_stock: r.in_stock, simulated: true,
  }
}

function sameSet(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((id) => b.includes(id))
}

const CRITERIA: Record<string, string> = {
  discrete_gpu: 'GPU', ram_gb: 'RAM', usb_c_power_w: 'USB-C power', srgb_coverage_pct: 'colour accuracy',
  ibis: 'stabilisation', ecg: 'ECG', gps: 'GPS',
}

/** A spec key as words: `battery_hours` → `battery`, `ram_gb` → `RAM`. */
function human(s: string): string {
  return CRITERIA[s]
    ?? s.replace(/_(gb|inches|hours|kg|g|mm|w|hz|pct|litres|days|seconds|cm|bar|mp)$/, '').replace(/[_-]+/g, ' ')
}
