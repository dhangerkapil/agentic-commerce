import { useEffect, useRef, type RefObject } from 'react'
import type { ActivityOffer, FlightOffer, HotelOffer, Itinerary, LineItem } from '../types'
import type { Fit } from '../turn'
import type { IconName } from './Icon'
import { Icon } from './Icon'
import { activityGlyph, dayPlan, placementLabel, placements } from '../trip'
import type { Placement } from '../trip'
import { arrival, dateRange, hours, humanise, money, shortDay } from '../format'
import { reveal } from '../hooks'

interface Props {
  itinerary: Itinerary | null
  /** A booking is waiting for the traveller's approval. */
  awaiting: boolean
  /** The per-booking ceiling the server enforces, when the build reports it. */
  spendLimit?: number
  /** Decision-1 fit scores from this turn's ranking, by offer id. */
  fit: Record<string, Fit>
  /** Offers each search returned this turn, by kind. */
  searched: Array<{ kind: string; count: number }>
  /** A non-empty draft with nothing pending: offer the booking request. */
  canBook: boolean
  /** Why booking cannot be asked for right now, or empty when it can. */
  blocked: string
  /** Bring the trip back into view when it changes; off while another card leads the column. */
  follow: boolean
  onBook: () => void
}

/**
 * The trip, as the store holds it.
 *
 * This panel never renders anything the model said. The server builds it from the
 * persisted document on every turn precisely so that the itinerary a traveller is
 * looking at is the itinerary that would be booked — if the reply and the document
 * ever disagree, the document is right and this is what shows it.
 *
 * The day-by-day plan and each activity's day come from the plan the server generated and
 * stored with the itinerary, never from an activity's search date, so the panel shows the
 * same days the concierge describes — or says plainly that there is no current plan.
 */
export function ItineraryPanel({ itinerary, awaiting, spendLimit, fit, searched, canBook, blocked, follow, onBook }: Props) {
  // The column scrolls as one, so a change to the trip — the consequence of the turn
  // that just ran — is brought back into view, unless an approval or receipt leads.
  const self = useRef<HTMLElement>(null)
  const shape = itinerary
    ? `${itinerary.itinerary_id}|${itinerary.status}|${[...itinerary.flights, ...itinerary.hotels, ...itinerary.activities].map((o) => o.offer_id).join(',')}`
    : ''
  const seen = useRef<string | null>(null)
  useEffect(() => {
    if (follow && seen.current !== null && seen.current !== shape && shape) reveal(self.current)
    seen.current = shape
  }, [shape, follow])

  if (!itinerary) {
    return (
      <div className="empty-state">
        <span className="empty-tiles" aria-hidden="true">
          <span className="trip-tile"><Icon name="plane" size={18} /></span>
          <span className="trip-tile"><Icon name="bed" size={18} /></span>
          <span className="trip-tile"><Icon name="map" size={18} /></span>
        </span>
        <p className="empty-title">Your trip builds here</p>
        <p className="empty-text">Flights, stay, activities and a day-by-day plan — priced as the agents work.</p>
        <Searched searched={searched} />
      </div>
    )
  }

  const booked = itinerary.status === 'booked'
  const empty = itinerary.item_count === 0

  return (
    <div className="trip">
      <TripSummary
        it={itinerary}
        booked={booked}
        awaiting={awaiting}
        spendLimit={spendLimit}
        searched={searched}
        canBook={canBook && !empty}
        blocked={blocked}
        onBook={onBook}
        self={self}
      />
      {itinerary.flights.map((f) => <FlightCard key={f.offer_id} f={f} fit={fit[f.offer_id]} />)}
      {itinerary.hotels.map((h) => <HotelCard key={h.offer_id} h={h} fit={fit[h.offer_id]} />)}
      {itinerary.activities.length > 0 && (
        <Activities items={itinerary.activities} placed={placements(itinerary)} fit={fit} />
      )}
      {(itinerary.start_date || !empty) && <DayByDay it={itinerary} />}
    </div>
  )
}

function TripSummary({
  it, booked, awaiting, spendLimit, searched, canBook, blocked, onBook, self,
}: {
  it: Itinerary
  booked: boolean
  awaiting: boolean
  spendLimit?: number
  searched: Array<{ kind: string; count: number }>
  canBook: boolean
  blocked: string
  onBook: () => void
  self: RefObject<HTMLElement>
}) {
  const p = it.pricing
  const budget = it.budget_usd ?? 0
  // The budget bar answers "can I afford this trip?", and confirming a booking does not
  // make a trip cheaper — so it measures the projected total in both states. Reading the
  // committed total once booked made it fall at the moment of confirmation while the
  // caption still promised meals and transport were counted, which reads as headroom that
  // is not there. What has been committed is the row above it.
  const projected = p?.estimated_total_usd ?? 0
  const bookable = p?.booked_total_usd ?? 0
  const overBudget = budget > 0 && projected > budget
  const overLimit = !!spendLimit && bookable > spendLimit
  const flight = it.flights[0]
  const from = flight?.origin ?? it.origin ?? ''
  const to = flight?.destination ?? it.destination_id ?? it.destination ?? ''
  const status = booked ? 'Booked' : awaiting ? 'Awaiting approval' : 'Draft'

  return (
    <section className="card trip-card" id="trip-card" aria-labelledby="trip-title" ref={self}>
      <div className="trip-hero">
        {from && to && (
          <p className="trip-route" aria-label={`From ${from} to ${to}`}>
            <span>{from}</span>
            <span className="trip-route-line" aria-hidden="true"><Icon name="plane" size={14} /></span>
            <span>{to}</span>
          </p>
        )}
        <div className="trip-title-row">
          <h3 id="trip-title">{it.title || it.destination || 'Trip'}</h3>
          <span className={`state-chip ${booked ? 'is-pass' : awaiting ? 'is-pend' : 'is-draft'}`}>
            <span className="state-dot" aria-hidden="true" />
            {status}
          </span>
        </div>
        <ul className="trip-facts">
          <li><Icon name="calendar" size={13} /> {dateRange(it.start_date, it.end_date)}</li>
          <li><Icon name="sun" size={13} /> {it.days} day{it.days === 1 ? '' : 's'}</li>
          <li><Icon name="users" size={13} /> {it.travellers} traveller{it.travellers === 1 ? '' : 's'}</li>
          <li><Icon name="ticket" size={13} /> {it.item_count} item{it.item_count === 1 ? '' : 's'}</li>
        </ul>
      </div>

      {p && (
        <div className="trip-body">
          <dl className="trip-totals">
            <div className="is-main">
              <dt>{booked ? 'Booked' : 'Booking total'}</dt>
              {/* Booked is a fact about state, not a verdict on affordability: it stays
                  green even on a trip that is over budget, because the budget meter below
                  carries that verdict and two elements saying it would disagree. */}
              <dd className={`trip-amount num${booked ? ' is-good' : overLimit ? ' is-warn' : ''}`}>{money(bookable, true)}</dd>
              <dd className="trip-note">Flights, stay and activities</dd>
            </div>
            <div>
              <dt>Trip estimate</dt>
              <dd className={`trip-amount num${overBudget ? ' is-warn' : ''}`}>{money(projected, true)}</dd>
              <dd className="trip-note">{p.includes_daily_estimates ? 'Incl. meals, transport and incidentals' : 'Bookable items only'}</dd>
            </div>
          </dl>
          <p className="trip-per num">
            {money(p.per_day_usd)} per day · {money(p.per_traveller_usd)} per traveller
            {p.spend_band ? ` · ${p.spend_band} spend` : ''}
          </p>

          {budget > 0 && (
            <Meter
              label="Your budget"
              glyph="wallet"
              value={projected}
              max={budget}
              text={`${money(projected, true)} of your ${money(budget)} budget`}
              note={overBudget
                ? `${money(projected - budget, true)} over the budget you gave the agent.`
                : booked
                  ? `${money(bookable, true)} of it committed by the booking.`
                  : p.includes_daily_estimates ? 'Measured on the trip estimate, daily spend included.' : undefined}
              warn={overBudget}
            />
          )}

          {spendLimit ? (
            <Meter
              label="Spend limit"
              glyph="shield"
              value={bookable}
              max={spendLimit}
              text={`${money(bookable, true)} of ${money(spendLimit)} agent limit per booking`}
              note={overLimit
                ? 'Over the per-booking limit — the server refuses bookings above it.'
                : 'Enforced by the server on the booking total, whatever the agent is told.'}
              warn={overLimit}
            />
          ) : null}

          <details className="breakdown">
            <summary>Cost breakdown <span className="count-pill num">{p.line_items.length}</span></summary>
            <ul>
              {p.line_items.map((l, i) => <CostLine key={i} line={l} />)}
            </ul>
          </details>
        </div>
      )}

      <Searched searched={searched} />

      {(it.notes?.length ?? 0) > 0 && (
        <ul className="trip-notes">
          {it.notes.map((n, i) => <li key={i} className="nudge">{n}</li>)}
        </ul>
      )}

      {canBook && (
        <div className="trip-action">
          <button
            type="button"
            className="btn btn-primary btn-block btn-lg"
            disabled={!!blocked}
            title={blocked || 'Ask the concierge to prepare the booking. Nothing is booked until you approve.'}
            onClick={onBook}
          >
            <Icon name="lock" size={16} /> Book this trip
          </button>
        </div>
      )}

      <p className="trip-id">
        {booked && (it.booking_reference
          ? <>Booking <strong>{it.booking_reference}</strong> · </>
          : <>Booking reference unavailable · </>)}
        {it.itinerary_id}
      </p>
    </section>
  )
}

function Searched({ searched }: { searched: Array<{ kind: string; count: number }> }) {
  if (!searched.length) return null
  const glyph: Record<string, IconName> = { flights: 'plane', hotels: 'bed', activities: 'ticket' }
  return (
    <p className="searched">
      <span className="searched-label">This turn the agents searched</span>
      {searched.map((s, i) => (
        <span key={i} className="searched-chip">
          <Icon name={glyph[s.kind] ?? 'search'} size={12} /> <span className="num">{s.count}</span> {s.kind}
        </span>
      ))}
    </p>
  )
}

const LINE_GLYPH: Record<string, IconName> = {
  flight: 'plane', hotel: 'bed', activity: 'ticket', meals: 'utensils', transport: 'pin', incidentals: 'wallet',
}
const ESTIMATED = new Set(['meals', 'transport', 'incidentals'])

function CostLine({ line }: { line: LineItem }) {
  return (
    <li className={ESTIMATED.has(line.category) ? 'is-estimate' : ''}>
      <Icon name={LINE_GLYPH[line.category] ?? 'receipt'} size={13} />
      <span className="cost-label">
        {line.label}
        <small>{line.detail}{ESTIMATED.has(line.category) ? ' · estimate' : ''}</small>
      </span>
      <span className="num">{money(line.amount_usd, true)}</span>
    </li>
  )
}

function Meter({
  label, glyph, value, max, text, note, warn,
}: {
  label: string
  glyph: IconName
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

function FitBar({ fit }: { fit?: Fit }) {
  if (!fit) return null
  return (
    <div className="fit" title="Decision-1 scored this offer against your request">
      <span className="fit-label"><Icon name="decision" size={12} /> Decision-1 fit</span>
      <span className="fit-track" aria-hidden="true">
        <span className="fit-fill" style={{ width: `${(fit.score / fit.max) * 100}%` }} />
      </span>
      <span className="fit-val num">{fit.score.toFixed(1)} / {fit.max}</span>
    </div>
  )
}

/** A flight, drawn as the boarding-pass row a traveller already knows how to read. */
function FlightCard({ f, fit }: { f: FlightOffer; fit?: Fit }) {
  // The catalogue gives a departure time and a flight time, not an arrival: the landing
  // time is their sum on the departure clock, and is labelled as an estimate.
  const lands = arrival(f.depart_time, f.duration_hours)
  const nextDays = Number(/\+(\d+)$/.exec(lands)?.[1] ?? 0)
  const stops = f.stops === undefined ? '' : f.stops === 0 ? 'Nonstop' : `${f.stops} stop${f.stops === 1 ? '' : 's'}`
  return (
    <article className="card item-card flight-card" aria-label={`Flight ${f.title}`}>
      <div className="item-head">
        <span className="item-tile" aria-hidden="true"><Icon name="plane" size={18} /></span>
        <div className="item-name">
          <span className="item-kicker">Flight{f.airline_code ? ` · ${f.airline_code}` : ''}</span>
          <span className="item-title">{f.airline ?? f.title}</span>
          <span className="item-sub">{[f.cabin, f.fare_type?.replace(/-/g, ' ')].filter(Boolean).join(' · ')}</span>
        </div>
        <span className="item-price num">{money(f.price_usd, true)}</span>
      </div>

      <div className="fc-route">
        <div className="fc-end">
          <span className="fc-code">{f.origin ?? '—'}</span>
          <span className="fc-time num">{f.depart_time ?? ''}</span>
          <span className="fc-date">{shortDay(f.depart_date)}</span>
        </div>
        <div className="fc-mid">
          <span className="fc-dur num">{hours(f.duration_hours)}</span>
          <span className="fc-line" aria-hidden="true"><Icon name="plane" size={14} /></span>
          <span className={`fc-stops${f.stops === 0 ? ' is-good' : ''}`}>{stops}</span>
        </div>
        <div className="fc-end is-arrive">
          <span className="fc-code">{f.destination ?? '—'}</span>
          {lands && (
            <span
              className="fc-time num"
              title="Departure time plus flight time, on the departure clock. The sandbox does not model time zones."
            >
              <span className="fc-est" aria-hidden="true">≈</span>
              <span className="sr-only">About </span>
              {lands.replace(/\s*\+\d+$/, '')}
            </span>
          )}
          <span className="fc-date">{shortDay(addDays(f.depart_date, nextDays))}</span>
        </div>
      </div>

      <ul className="item-chips">
        {f.return_date && <li><Icon name="calendar" size={12} /> Return {shortDay(f.return_date)}</li>}
        {f.on_time_rate !== undefined && <li>{Math.round(f.on_time_rate * 100)}% on time</li>}
        {f.refundable !== undefined && <li className={f.refundable ? 'is-good' : ''}>{f.refundable ? 'Refundable' : 'Non-refundable'}</li>}
      </ul>
      <FitBar fit={fit} />
    </article>
  )
}

function addDays(iso: string | undefined, n: number): string | undefined {
  if (!iso || !n) return iso
  const d = new Date(`${iso.slice(0, 10)}T00:00:00Z`)
  if (Number.isNaN(d.getTime())) return iso
  return new Date(d.getTime() + n * 86_400_000).toISOString().slice(0, 10)
}

function HotelCard({ h, fit }: { h: HotelOffer; fit?: Fit }) {
  return (
    <article className="card item-card hotel-card" aria-label={`Hotel ${h.title}`}>
      <div className="item-head">
        <span className="item-tile" aria-hidden="true"><Icon name="bed" size={18} /></span>
        <div className="item-name">
          <span className="item-kicker">Stay{h.nights ? ` · ${h.nights} night${h.nights === 1 ? '' : 's'}` : ''}</span>
          <span className="item-title">{h.title}</span>
          <span className="item-sub">{[h.brand, h.tier, h.style].filter(Boolean).join(' · ')}</span>
        </div>
        <span className="item-price num">{money(h.price_usd, true)}</span>
      </div>
      <ul className="hc-facts">
        {(h.check_in || h.check_out) && <li><Icon name="calendar" size={12} /> {shortDay(h.check_in)} → {shortDay(h.check_out)}</li>}
        {h.guest_rating !== undefined && <li><Icon name="star" size={12} /> <span><span className="num">{h.guest_rating}</span>/10 from guests</span></li>}
        {h.distance_to_centre_km !== undefined && <li><Icon name="pin" size={12} /> {h.distance_to_centre_km} km to centre</li>}
        {h.nightly_usd !== undefined && <li className="num">{money(h.nightly_usd, true)}/night</li>}
      </ul>
      {((h.amenities?.length ?? 0) > 0 || (h.missing_requested_amenities?.length ?? 0) > 0 || h.free_cancellation !== undefined) && (
        <ul className="item-chips">
          {h.free_cancellation !== undefined && (
            <li className={h.free_cancellation ? 'is-good' : ''}>{h.free_cancellation ? 'Free cancellation' : 'No free cancellation'}</li>
          )}
          {(h.amenities ?? []).slice(0, 5).map((a) => <li key={a}>{humanise(a)}</li>)}
          {/* Shown, not hidden: a hotel missing something the traveller asked for is the
              fact a comparison most needs. */}
          {(h.missing_requested_amenities ?? []).map((m) => <li key={`no-${m}`} className="is-miss">No {m.replace(/[-_]/g, ' ')}</li>)}
        </ul>
      )}
      <FitBar fit={fit} />
    </article>
  )
}

function Activities({ items, placed, fit }: {
  items: ActivityOffer[]
  placed: Map<string, Placement>
  fit: Record<string, Fit>
}) {
  return (
    <section className="card acts-card" aria-labelledby="acts-title">
      <header className="card-head">
        <span className="card-icon" aria-hidden="true"><Icon name="ticket" size={16} /></span>
        <h3 id="acts-title">Activities</h3>
        <span className="count-pill num">{items.length}</span>
      </header>
      <ul className="acts">
        {items.map((a) => {
          const f = fit[a.offer_id]
          const p = placed.get(a.offer_id)
          return (
            <li key={a.offer_id} className="act">
              <span className="item-tile is-sm" aria-hidden="true"><Icon name={activityGlyph(a.activity_kind)} size={16} /></span>
              <div className="act-main">
                <p className="act-title">{a.title}</p>
                <p className={`act-meta${p?.kind === 'scheduled' ? '' : ' is-unscheduled'}`}>
                  {[placementLabel(p), a.duration_hours ? hours(a.duration_hours) : '',
                    a.rating ? `★ ${a.rating}` : ''].filter((x) => x && x !== '—').join(' · ')}
                </p>
                {(a.matched_interests?.length ?? 0) > 0 && (
                  <ul className="item-chips">
                    {a.matched_interests!.map((m) => <li key={m} className="is-good">{humanise(m)}</li>)}
                  </ul>
                )}
                {f && <FitBar fit={f} />}
              </div>
              <span className="act-price num">{money(a.price_usd, true)}</span>
            </li>
          )
        })}
      </ul>
    </section>
  )
}

function DayByDay({ it }: { it: Itinerary }) {
  const { status, days, unplaced } = dayPlan(it)
  if (!days.length) return null
  // Only a current plan says what a day holds. Without one, an empty day is free only if
  // there are no activities waiting to be planned.
  const planned = status === 'current' || it.activities.length === 0
  return (
    <section className="card plan-card" aria-labelledby="plan-title">
      <header className="card-head">
        <span className="card-icon" aria-hidden="true"><Icon name="map" size={16} /></span>
        <h3 id="plan-title">Day by day</h3>
        <span className="count-pill num">{days.length} days</span>
      </header>
      {!planned && (
        <p className="plan-notice" role="note">
          <Icon name="info" size={13} />
          <span>
            {status === 'stale'
              ? 'The trip changed after this plan was made, so activities are not shown on days. '
                + 'Ask for the day-by-day plan to lay them out again.'
              : 'Activities are not on a day yet. Ask for a day-by-day plan to schedule them.'}
          </span>
        </p>
      )}
      <ol className="plan">
        {days.map((d, i) => (
          <li key={d.date} className={`plan-day${d.items.length || !planned ? '' : ' is-free'}`}>
            <p className="plan-date"><span className="plan-n num">Day {d.dayNumber ?? i + 1}</span> {shortDay(d.date)}</p>
            {d.items.length ? (
              <ul className="plan-items">
                {d.items.map((x) => (
                  <li key={x.key} className={`plan-item is-${x.kind}`}>
                    <Icon name={x.glyph} size={13} />
                    <span className="plan-title">{x.title}</span>
                    {x.detail && <span className="plan-detail">{x.detail}</span>}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="plan-free">{planned ? 'Free day' : 'Not planned yet'}</p>
            )}
          </li>
        ))}
      </ol>
      {unplaced.length > 0 && (
        <div className="plan-unplaced">
          <p className="plan-unplaced-head">Not scheduled</p>
          <ul>
            {unplaced.map((u) => (
              <li key={u.offer_id}><span className="plan-title">{u.title}</span> <span className="plan-detail">{u.reason}</span></li>
            ))}
          </ul>
        </div>
      )}
    </section>
  )
}
