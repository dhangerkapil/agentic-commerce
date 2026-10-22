/**
 * How a trip reads on screen, derived from the itinerary the server holds.
 *
 * Nothing here decides anything about a trip. It chooses glyphs, names offers by their
 * titles where the itinerary knows them, and lays the items out day by day from their
 * own dates — so every row it draws is a field of the stored itinerary, never a guess.
 */

import type { IconName } from './components/Icon'
import type { ActivityOffer, FlightOffer, HotelOffer, Itinerary } from './types'
import { humanise } from './format'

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
 * `fl-BCNLIS-1112-NL3` → `Flight BCN → LIS · NL3`, `ac-LIS-food-tour` → `Food tour`.
 */
export function offerName(id: string, titles: Map<string, string>): string {
  const known = titles.get(id)
  if (known) return known
  const flight = /^fl-([A-Z]{3})([A-Z]{3})-\d+-([A-Z0-9]+)$/.exec(id)
  if (flight) return `Flight ${flight[1]} → ${flight[2]} · ${flight[3]}`
  const hotel = /^ht-([A-Z]{3})-/.exec(id)
  if (hotel) return `Hotel in ${hotel[1]}`
  const activity = /^ac-[A-Z]{3}-(.+)$/.exec(id)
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
  items: PlanItem[]
}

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
  return [
    [f.depart_date, {
      key: `${f.offer_id}-out`, kind: 'depart', glyph: 'plane', title: `Fly ${route}`,
      detail: [f.depart_time, f.airline].filter(Boolean).join(' · '), at: minutes(f.depart_time, 720),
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

function activityItem(a: ActivityOffer): [string | undefined, PlanItem] {
  return [a.date, {
    key: a.offer_id, kind: 'activity', glyph: activityGlyph(a.activity_kind), title: a.title,
    detail: slotLabel(a.preferred_slot), at: SLOT_AT[a.preferred_slot ?? ''] ?? 900,
  }]
}

/**
 * The trip laid out day by day, from each item's own dates.
 *
 * Every day of the trip appears, so a day with nothing on it reads as free rather than
 * as missing. Items dated outside the trip's range are still shown, on their own day.
 */
export function dayPlan(itinerary: Itinerary): PlanDay[] {
  const placed: Array<[string | undefined, PlanItem]> = [
    ...itinerary.flights.flatMap(flightItems),
    ...itinerary.hotels.flatMap(hotelItems),
    ...itinerary.activities.map(activityItem),
  ]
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
  return [...byDay.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([date, items]) => ({ date, items: items.sort((x, y) => x.at - y.at) }))
}
