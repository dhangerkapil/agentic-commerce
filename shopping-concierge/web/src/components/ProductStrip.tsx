import type { Product, Comparison } from '../types'
import { money, stars, days, int } from '../format'

interface Props {
  products: Product[]
  comparison: Comparison | null
}

/**
 * What the agent found, and — when it ranked them — why.
 *
 * The strip is fed from the session's offer cache rather than from this turn's tool
 * payload, so it keeps showing what the shopper saw two turns ago instead of emptying
 * itself the moment they ask a follow-up question about something already on screen.
 * "Add the second one" only means something if the second one is still visible.
 *
 * When a comparison has happened, the ranking takes over: the same products, in the
 * order the agent chose, each carrying the reasons it gave, followed by the tradeoffs.
 * A recommendation with its reasoning removed is just an assertion, and the brief asks
 * specifically for tradeoff explanation — so this is where that gets shown rather than
 * left to scroll past in the chat.
 */
export function ProductStrip({ products, comparison }: Props) {
  const ranked = comparison?.ranked ?? []
  const showRanking = ranked.length > 0

  return (
    <section className="panel grow">
      <div className="panel-head">
        <h2>{showRanking ? 'Comparison' : 'Results'}</h2>
        <div className="spacer" />
        {showRanking && comparison!.criteria.length > 0 && (
          <span className="chip" title="What the ranking weighed, derived from the stated need">
            by {comparison!.criteria.slice(0, 3).map(human).join(', ')}
          </span>
        )}
        {(showRanking ? ranked.length : products.length) > 0 && (
          <span className="chip chip-mono">{showRanking ? ranked.length : products.length}</span>
        )}
      </div>

      <div className="panel-body flush" style={{ flex: 1 }}>
        {showRanking ? (
          <>
            {comparison!.cross_category && (
              <div className="alert alert-warn">
                <strong>Different categories.</strong> The ranking uses price, rating and
                availability only — specifications are not comparable across categories.
              </div>
            )}
            {!comparison!.cross_category && comparison!.note && (
              <p className="nudge">{comparison!.note}</p>
            )}

            {ranked.map((r) => (
              <div className={`offer${r.product_id === comparison!.winner_id ? ' offer-winner' : ''}`} key={r.product_id}>
                <div className="offer-top">
                  <div className="offer-title">
                    <span className="rank">#{r.rank}</span> {r.title}
                  </div>
                  <div className="offer-price">{money(r.price_usd)}</div>
                </div>
                <div className="offer-sub">
                  {r.brand}
                  {r.rating ? ` · ${stars(r.rating)}` : ''}
                  {!r.in_stock && ' · out of stock'}
                </div>
                {r.why.length > 0 && (
                  <ul className="why">
                    {r.why.map((w, i) => <li key={i}>{w}</li>)}
                  </ul>
                )}
                <div className="offer-id">{r.product_id}</div>
              </div>
            ))}

            {comparison!.tradeoffs.length > 0 && (
              <>
                <div className="group-head">
                  What you give up <span className="count">{comparison!.tradeoffs.length}</span>
                </div>
                {comparison!.tradeoffs.map((t, i) => (
                  <div className="tradeoff" key={i}>
                    <div className="tradeoff-head">
                      {t.preferred_title} <span className="vs">vs</span> {t.alternative_title}
                    </div>
                    <ul>
                      {t.notes.map((n, j) => <li key={j}>{n}</li>)}
                    </ul>
                  </div>
                ))}
              </>
            )}
          </>
        ) : products.length === 0 ? (
          <p className="empty">
            Nothing found yet.<br />
            Describe what you need — a use, a budget, a brand — and matches appear here.
          </p>
        ) : (
          products.map((p) => <Card key={p.product_id} p={p} />)
        )}
      </div>
    </section>
  )
}

function Card({ p }: { p: Product }) {
  const facts: Array<[string, 'plain' | 'good' | 'miss']> = []
  if (p.rating) facts.push([stars(p.rating), 'plain'])
  if (p.review_count) facts.push([`${int(p.review_count)} reviews`, 'plain'])
  if (p.discount_pct) facts.push([`${p.discount_pct}% off`, 'good'])
  if (p.shipping_days !== undefined) facts.push([days(p.shipping_days), 'plain'])
  if (!p.in_stock) facts.push(['out of stock', 'miss'])
  else if ((p.stock_units ?? 99) <= 3) facts.push([`only ${p.stock_units} left`, 'miss'])

  return (
    <div className="offer">
      <div className="offer-top">
        <div className="offer-title">{p.title}</div>
        <div className="offer-price">
          {money(p.price_usd)}
          {p.list_price_usd && p.list_price_usd > p.price_usd && (
            <span className="was">{money(p.list_price_usd)}</span>
          )}
        </div>
      </div>
      <div className="offer-sub">{p.brand} · {p.subcategory || p.category}</div>
      {facts.length > 0 && (
        <div className="offer-facts">
          {facts.map(([t, kind], i) => (
            <span key={i} className={`fact${kind === 'good' ? ' fact-good' : kind === 'miss' ? ' fact-miss' : ''}`}>{t}</span>
          ))}
        </div>
      )}
      {/*
        Why *this* row matched, when the search said. Kept to two: the list is ranked
        evidence, not a spec sheet, and a card that grows to eight lines stops being
        scannable at exactly the moment the shopper is trying to scan.
      */}
      {p.match_reasons?.length ? (
        <ul className="why">
          {p.match_reasons.slice(0, 2).map((r, i) => <li key={i}>{r}</li>)}
        </ul>
      ) : null}
      <div className="offer-id">{p.product_id}</div>
    </div>
  )
}

/** `battery_hours` → `battery hours`. Criteria come from the catalogue's spec keys. */
function human(s: string): string {
  return s.replace(/[_-]+/g, ' ')
}
