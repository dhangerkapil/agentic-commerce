import type { Itinerary, FlightOffer, HotelOffer, ActivityOffer } from '../types'
import { money, dateRange, day } from '../format'

interface Props {
  itinerary: Itinerary | null
}

/**
 * The trip, as the store holds it.
 *
 * This panel never renders anything the model said. The server builds it from the
 * persisted document on every turn precisely so that the itinerary a traveller is
 * looking at is the itinerary that would be booked — if the reply and the document
 * ever disagree, the document is right and this is what shows it.
 */
export function ItineraryPanel({ itinerary }: Props) {
  if (!itinerary) {
    return (
      <section className="panel grow">
        <div className="panel-head"><h2>Trip</h2></div>
        <div className="panel-body">
          <p className="empty">
            No trip in progress yet.<br />
            Describe where you'd like to go and the plan builds here as the agent works.
          </p>
        </div>
      </section>
    )
  }

  const p = itinerary.pricing
  const booked = itinerary.status === 'booked'
  const budget = itinerary.budget_usd ?? 0

  // The bar answers "can I afford this trip?", and confirming a booking does not make a
  // trip cheaper — so it measures the projected total in both states. Reading the
  // committed total once booked made it fall from 102% to 44% at the moment of
  // confirmation while the caption still promised meals and transport were counted,
  // which reads as headroom that is not there. What has been committed is a different
  // question and the row above is where it is answered.
  const projected = p?.estimated_total_usd ?? 0
  const used = budget > 0 && projected ? projected / budget : 0
  const over = budget > 0 && projected ? projected > budget : false

  return (
    <section className="panel grow">
      <div className="panel-head">
        <h2>Trip</h2>
        <div className="spacer" />
        <span className={`chip ${booked ? 'chip-live' : ''}`}>
          <span className={`dot ${booked ? 'dot-ok' : 'dot-idle'}`} />
          {booked ? 'Booked' : 'Draft'}
        </span>
      </div>

      <div className="panel-body flush" style={{ flex: 1 }}>
        <div className="trip-head">
          <h3 className="trip-title">{itinerary.title || itinerary.destination || 'Trip'}</h3>
          <p className="trip-sub">{dateRange(itinerary.start_date, itinerary.end_date)}</p>
          {booked && (
            <p className="trip-reference">
              {itinerary.booking_reference
                ? <>Booking reference: <strong>{itinerary.booking_reference}</strong></>
                : 'Booking reference unavailable.'}
            </p>
          )}
          <div className="trip-chips">
            {itinerary.origin && <span className="chip chip-mono">{itinerary.origin} → {itinerary.destination_id}</span>}
            <span className="chip">{itinerary.days} day{itinerary.days === 1 ? '' : 's'}</span>
            <span className="chip">{itinerary.travellers} traveller{itinerary.travellers === 1 ? '' : 's'}</span>
            <span className="chip">{itinerary.item_count} item{itinerary.item_count === 1 ? '' : 's'}</span>
          </div>
        </div>

        {p && (
          <>
            <div className="money">
              <div>
                <div className="k">{booked ? 'Booked' : 'Estimated total'}</div>
                {/*
                  Booked is a fact about state, not a verdict on affordability: it stays
                  green even on a trip that is over budget, because the bar below is what
                  carries the budget verdict and two elements saying it disagree.
                */}
                <div className={`v ${booked ? 'ok' : over ? 'warn' : ''}`}>
                  {money(booked ? p.booked_total_usd : p.estimated_total_usd)}
                </div>
              </div>
              <div>
                <div className="k">Per traveller</div>
                <div className="v">{money(p.per_traveller_usd)}</div>
              </div>
              <div>
                <div className="k">Per day</div>
                <div className="v">{money(p.per_day_usd)}</div>
              </div>
              <div>
                <div className="k">Budget</div>
                <div className={`v ${over ? 'warn' : ''}`}>
                  {budget > 0 ? money(budget) : '—'}
                </div>
              </div>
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
                  {over && ` · ${money(projected - budget)} over`}
                  {p.includes_daily_estimates && ' · includes estimated meals, transport and incidentals'}
                  {booked && ` · ${money(p.booked_total_usd)} of it committed`}
                </div>
              </div>
            )}
          </>
        )}

        <Group label="Flights" items={itinerary.flights} render={flight} />
        <Group label="Stay" items={itinerary.hotels} render={hotel} />
        <Group label="Activities" items={itinerary.activities} render={activity} />

        {itinerary.notes?.length > 0 && (
          <div className="notes">
            <ul>{itinerary.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
          </div>
        )}

        <div style={{ padding: '4px 14px 14px', fontSize: 11, color: 'var(--ink-3)', fontFamily: 'var(--mono)' }}>
          {itinerary.itinerary_id}
        </div>
      </div>
    </section>
  )
}

function Group<T extends { offer_id: string }>({
  label, items, render,
}: { label: string; items: T[] | undefined; render: (o: T) => JSX.Element }) {
  if (!items?.length) return null
  return (
    <>
      <div className="group-head">
        {label} <span className="count">{items.length}</span>
      </div>
      {items.map((o) => <div key={o.offer_id}>{render(o)}</div>)}
    </>
  )
}

function Shell({ title, price, facts, id }: {
  title: string; price: number; facts: Array<[string, 'plain' | 'good' | 'miss']>; id: string
}) {
  return (
    <div className="offer">
      <div className="offer-top">
        <div className="offer-title">{title}</div>
        <div className="offer-price">{money(price)}</div>
      </div>
      {facts.length > 0 && (
        <div className="offer-facts">
          {facts.map(([t, kind], i) => (
            <span key={i} className={`fact${kind === 'good' ? ' fact-good' : kind === 'miss' ? ' fact-miss' : ''}`}>{t}</span>
          ))}
        </div>
      )}
      <div className="offer-id">{id}</div>
    </div>
  )
}

function flight(o: FlightOffer) {
  const facts: Array<[string, 'plain' | 'good' | 'miss']> = []
  if (o.depart_date) facts.push([day(o.depart_date), 'plain'])
  if (o.depart_time) facts.push([o.depart_time, 'plain'])
  if (o.duration_hours) facts.push([`${o.duration_hours}h`, 'plain'])
  facts.push([o.stops === 0 ? 'Non-stop' : `${o.stops} stop${o.stops === 1 ? '' : 's'}`, o.stops === 0 ? 'good' : 'plain'])
  if (o.cabin) facts.push([o.cabin, 'plain'])
  if (o.refundable) facts.push(['Refundable', 'good'])
  return <Shell title={o.title} price={o.price_usd} facts={facts} id={o.offer_id} />
}

function hotel(o: HotelOffer) {
  const facts: Array<[string, 'plain' | 'good' | 'miss']> = []
  if (o.nights) facts.push([`${o.nights} night${o.nights === 1 ? '' : 's'}`, 'plain'])
  if (o.nightly_usd) facts.push([`${money(o.nightly_usd)}/night`, 'plain'])
  if (o.guest_rating) facts.push([`★ ${o.guest_rating}`, 'plain'])
  if (o.distance_to_centre_km !== undefined) facts.push([`${o.distance_to_centre_km} km to centre`, 'plain'])
  if (o.free_cancellation) facts.push(['Free cancellation', 'good'])
  // Shown, not hidden. A hotel that is missing something the traveller asked for is
  // exactly the fact a comparison needs, and burying it is how a recommendation stops
  // being trustworthy.
  for (const m of o.missing_requested_amenities ?? []) facts.push([`no ${m}`, 'miss'])
  return <Shell title={o.title} price={o.price_usd} facts={facts} id={o.offer_id} />
}

function activity(o: ActivityOffer) {
  const facts: Array<[string, 'plain' | 'good' | 'miss']> = []
  if (o.date) facts.push([day(o.date), 'plain'])
  if (o.preferred_slot) facts.push([o.preferred_slot, 'plain'])
  if (o.duration_hours) facts.push([`${o.duration_hours}h`, 'plain'])
  if (o.rating) facts.push([`★ ${o.rating}`, 'plain'])
  for (const m of o.matched_interests ?? []) facts.push([m, 'good'])
  return <Shell title={o.title} price={o.price_usd} facts={facts} id={o.offer_id} />
}
