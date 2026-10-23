/**
 * How a trip reads on screen, derived from the itinerary the server holds.
 *
 * Nothing here decides anything about a trip. It chooses glyphs, names offers by their
 * titles where the itinerary knows them, and lays the trip out day by day: flights and
 * hotels on their own dates, activities only where the server's stored day plan put them.
 * Every row it draws is a field of the stored itinerary, never a guess — in particular
 * never an activity's search date, which is when it was searched for, not when it happens.
 */

import type { IconName } from './components/Icon'
import type { ActivityOffer, FlightOffer, HotelOffer, Itinerary, Schedule, UnplacedActivity } from './types'
import { arrival, humanise, shortDay } from './format'

/** Glyph per activity template kind in the travel catalogue. */
const ACTIVITY: Record<string, IconName> = {
  'walking-tour': 'compass',
  'food-tour': 'utensils',
  museum: 'landmark',
  'day-trip': 'sun',
  hike: 'mountain',
  'cooking-class': 'pot',
  boat: 'boat',
  'night-experience': 'moon',
  market: 'store',
  wine: 'wine',
  temple: 'landmark',
  adventure: 'bolt',
}

export function activityGlyph(kind: string | undefined): IconName {
  return ACTIVITY[kind ?? ''] ?? 'ticket'
}

/** Morning, afternoon and so on, as the catalogue spells them. */
export function slotLabel(slot: string | undefined): string {
  if (!slot) return ''
  return slot === 'full-day' ? 'Full day' : humanise(slot)
}

/**
 * A glyph for a suggested opener: remembering things is a preference, planning a week is
 * a map, and any other trip is a flight.
 */
export function starterGlyph(text: string): IconName {
  const t = text.toLowerCase()
  if (/\b(remember|forget|prefer|usually)\b/.test(t)) return 'heart'
  if (/\b(plan|week|itinerary)\b/.test(t)) return 'map'
  return 'plane'
}

/** Offer titles by id, for every item the itinerary holds. */
export function offerTitles(itinerary: Itinerary | null): Map<string, string> {
  const out = new Map<string, string>()
  if (!itinerary) return out
  for (const o of [...itinerary.flights, ...itinerary.hotels, ...itinerary.activities]) out.set(o.offer_id, o.title)
  return out
}

/**
 * A readable name for an offer the itinerary does not hold, from the shape of its id:
 * `fl-BCNLIS-1112-NL3-9c1e0a` → `Flight BCN → LIS · NL3`, `ac-LIS-food-tour-3fa9c2` →
 * `Food tour`. The trailing digest of the offer's terms is optional, so ids stored before
 * it existed still read the same.
 */
export function offerName(id: string, titles: Map<string, string>): string {
  const known = titles.get(id)
  if (known) return known
  const flight = /^fl-([A-Z]{3})([A-Z]{3})-\d+-([A-Z0-9]+)(?:-[0-9a-f]{6})?$/.exec(id)
  if (flight) return `Flight ${flight[1]} → ${flight[2]} · ${flight[3]}`
  const hotel = /^ht-([A-Z]{3})-/.exec(id)
  if (hotel) return `Hotel in ${hotel[1]}`
  const activity = /^ac-[A-Z]{3}-(.+?)(?:-[0-9a-f]{6})?$/.exec(id)
  if (activity) return humanise(activity[1])
  return id
}

export type PlanKind = 'depart' | 'return' | 'checkin' | 'checkout' | 'activity'

export interface PlanItem {
  key: string
  kind: PlanKind
  glyph: IconName
  title: string
  detail: string
  /** Minutes after midnight, for ordering within a day. */
  at: number
}

export interface PlanDay {
  date: string
  /** The stored plan's number for this day, or null for a day the plan does not have. */
  dayNumber: number | null
  items: PlanItem[]
}

/** The day panel: the trip's days, and how far its activities are planned. */
export interface DayPanel {
  /** The stored plan's status. Activities appear on days only when it is `current`. */
  status: Schedule['status']
  days: PlanDay[]
  /** Activities a current plan could not fit, with the server's reason. */
  unplaced: UnplacedActivity[]
}

/** When each slot starts: `SLOT_START_MIN` in `tools/itinerary.py`, used only to order a day. */
const SLOT_AT: Record<string, number> = { 'full-day': 540, morning: 540, afternoon: 840, evening: 1140 }

function minutes(time: string | undefined, fallback: number): number {
  const m = /^(\d{1,2}):(\d{2})$/.exec(time ?? '')
  return m ? Number(m[1]) * 60 + Number(m[2]) : fallback
}

function isoDays(from: string, to: string): string[] {
  const out: string[] = []
  const start = new Date(`${from}T00:00:00Z`)
  const end = new Date(`${to}T00:00:00Z`)
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime()) || end < start) return out
  for (let d = start; d <= end && out.length < 60; d = new Date(d.getTime() + 86_400_000)) {
    out.push(d.toISOString().slice(0, 10))
  }
  return out
}

function flightItems(f: FlightOffer): Array<[string | undefined, PlanItem]> {
  const route = f.origin && f.destination ? `${f.origin} → ${f.destination}` : f.title
  const back = f.origin && f.destination ? `${f.destination} → ${f.origin}` : f.title
  // The landing time is the flight's own arithmetic, shown so the first day reads in order.
  const lands = arrival(f.depart_time, f.duration_hours)
  return [
    [f.depart_date, {
      key: `${f.offer_id}-out`, kind: 'depart', glyph: 'plane', title: `Fly ${route}`,
      detail: [f.depart_time && lands ? `${f.depart_time} → lands ${lands}` : f.depart_time, f.airline]
        .filter(Boolean).join(' · '),
      at: minutes(f.depart_time, 720),
    }],
    [f.return_date, {
      key: `${f.offer_id}-back`, kind: 'return', glyph: 'plane', title: `Return ${back}`,
      detail: f.airline ?? '', at: 720,
    }],
  ]
}

function hotelItems(h: HotelOffer): Array<[string | undefined, PlanItem]> {
  return [
    [h.check_in, {
      key: `${h.offer_id}-in`, kind: 'checkin', glyph: 'bed', title: `Check in · ${h.title}`,
      detail: h.nights ? `${h.nights} night${h.nights === 1 ? '' : 's'}` : '', at: 1080,
    }],
    [h.check_out, {
      key: `${h.offer_id}-out`, kind: 'checkout', glyph: 'bed', title: `Check out · ${h.title}`,
      detail: '', at: 600,
    }],
  ]
}

const NO_PLAN: Schedule = { status: 'not_generated', generated_at: null, days: [], unplaced: [] }

/**
 * The stored plan, as far as the page may rely on it.
 *
 * A build that does not send one reads as `not_generated`. A `current` plan accounts for
 * every activity on the trip, and only those, exactly once; one that does not disagrees
 * with the itinerary beside it, and is treated as out of date rather than half-believed —
 * so the day panel and the activity cards can never tell two different stories.
 */
export function scheduleOf(itinerary: Itinerary): Schedule {
  const s = itinerary.schedule
  if (!s || !Array.isArray(s.days) || !['current', 'stale', 'not_generated'].includes(s.status)) return NO_PLAN
  const plan: Schedule = { ...s, unplaced: Array.isArray(s.unplaced) ? s.unplaced : [] }
  if (plan.status !== 'current') return plan
  const held = new Set(itinerary.activities.map((a) => a.offer_id))
  const named = [
    ...plan.days.flatMap((d) => (d.activities ?? []).map((x) => x.offer_id)),
    ...plan.unplaced.map((u) => u.offer_id),
  ]
  const agrees = named.length === held.size && new Set(named).size === named.length && named.every((id) => held.has(id))
  return agrees ? plan : { ...plan, status: 'stale' }
}

/** Where the stored plan put one activity, or why it has no day. */
export type Placement =
  | { kind: 'scheduled'; date: string; dayNumber: number; slot: string }
  | { kind: 'unplaced'; reason: string }
  | { kind: 'stale' }
  | { kind: 'not_generated' }

/** Every activity's placement, by offer id. Only a current plan places anything. */
export function placements(itinerary: Itinerary): Map<string, Placement> {
  const s = scheduleOf(itinerary)
  const out = new Map<string, Placement>()
  for (const a of itinerary.activities) out.set(a.offer_id, { kind: s.status === 'stale' ? 'stale' : 'not_generated' })
  if (s.status !== 'current') return out
  for (const d of s.days) {
    for (const x of d.activities ?? []) {
      out.set(x.offer_id, { kind: 'scheduled', date: d.date, dayNumber: d.day_number, slot: x.slot ?? '' })
    }
  }
  for (const u of s.unplaced) out.set(u.offer_id, { kind: 'unplaced', reason: u.reason })
  return out
}

/** What an activity card says about when it happens. */
export function placementLabel(p: Placement | undefined): string {
  switch (p?.kind) {
    case 'scheduled':
      return [`Day ${p.dayNumber}`, shortDay(p.date), slotLabel(p.slot)].filter((x) => x && x !== '—').join(' · ')
    case 'unplaced':
      return `Not scheduled: ${p.reason}`
    case 'stale':
      return 'Day plan out of date'
    default:
      return 'Not on a day yet'
  }
}

/**
 * The trip laid out day by day.
 *
 * Flights and hotels sit on their own dates. Activities sit only where a `current` stored
 * plan put them, in the slot it chose; with no plan, or one the trip has changed under,
 * they are left off the days and the panel says so. Every day of the trip appears, so a
 * day with nothing on it reads as free rather than as missing. Items dated outside the
 * trip's range are still shown, on their own day.
 */
export function dayPlan(itinerary: Itinerary): DayPanel {
  const schedule = scheduleOf(itinerary)
  const current = schedule.status === 'current'
  const byOffer = new Map(itinerary.activities.map((a): [string, ActivityOffer] => [a.offer_id, a]))
  const numbers = new Map<string, number>()
  const placed: Array<[string | undefined, PlanItem]> = [
    ...itinerary.flights.flatMap(flightItems),
    ...itinerary.hotels.flatMap(hotelItems),
  ]
  for (const d of current ? schedule.days : []) {
    numbers.set(d.date, d.day_number)
    for (const x of d.activities ?? []) {
      const offer = byOffer.get(x.offer_id)
      if (!offer) continue
      placed.push([d.date, {
        key: x.offer_id, kind: 'activity', glyph: activityGlyph(offer.activity_kind), title: offer.title,
        detail: slotLabel(x.slot ?? undefined), at: SLOT_AT[x.slot ?? ''] ?? 900,
      }])
    }
  }
  const byDay = new Map<string, PlanItem[]>()
  if (itinerary.start_date && itinerary.end_date) {
    for (const d of isoDays(itinerary.start_date, itinerary.end_date)) byDay.set(d, [])
  }
  for (const [date, item] of placed) {
    if (!date) continue
    const day = date.slice(0, 10)
    if (!byDay.has(day)) byDay.set(day, [])
    byDay.get(day)!.push(item)
  }
  return {
    status: schedule.status,
    days: [...byDay.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([date, items]) => ({ date, dayNumber: numbers.get(date) ?? null, items: items.sort((x, y) => x.at - y.at) })),
    unplaced: current ? schedule.unplaced.filter((u) => byOffer.has(u.offer_id)) : [],
  }
}
