/**
 * A demonstration of what an audit record for one sandbox booking would need to capture,
 * assembled from what this page already received: the receipt, the itinerary, the mandate
 * the traveller approved and their approving message, the consent record the server wrote
 * onto the booking, every Decision-1 decision in the session, and every guardrail.
 *
 * Nothing is inferred. Each decision is copied with the verdict, threshold and step the
 * server recorded on it; a check without a verdict is marked `not_observed` rather than
 * given one. Anything that was not received is left out or named as missing. The `model`
 * field is dropped from every event, because older builds put a deployment name there;
 * tool arguments are never exported apart from the confirmation id, which the server
 * redacts.
 */

import type { ActivityEvent, Booking, Config, Itinerary, Message } from './types'
import { groupTurns, isCheckDecision } from './turn'

/** What the server binds a confirmation to, as the mandate card states it. */
export const BOUND_TO = ['You', 'This conversation', 'Exact total', 'This itinerary', 'Single use']

/** What the server requires before it books any trip: policy, not a record of this one. */
export const SERVER_POLICY = [
  'Single use',
  'Not expired',
  'Your account',
  'This conversation',
  'Approved in a later message',
  'Clear approval in your own words',
  'Same itinerary',
  'Same total and items',
  'Within the booking limit',
]

export const EVIDENCE_HINT = 'A demonstration of what an audit record would need to capture.'

const DISCLAIMER = 'Sandbox PoC demonstration export. Assembled in the browser from data this page received; '
  + 'not signed and not a dispute record. A pilot would need a server-signed, retained record.'

type Json = Record<string, unknown>

export interface BookingEvidenceInput {
  config: Config
  session: string
  /** The receipt's record of the booking. */
  booking: Booking
  /** The itinerary as the server last reported it. */
  itinerary: Itinerary | null
  messages: Message[]
  /** Every activity event this page has seen in the session. */
  history: ActivityEvent[]
  /** When each message first appeared in this browser, by message id. */
  seenAt: Map<string, number>
}

export function bookingEvidence(input: BookingEvidenceInput): Json {
  const { config, session, booking, itinerary, messages, history, seenAt } = input
  const turns = groupTurns(history).filter((t) => t.id)
  const number = (id: string) => turns.findIndex((t) => t.id === id) + 1

  // The turn that committed the booking, and the latest mandate issued before it.
  const commit = turns.find((t) => t.events.some((e) => e.name === 'booking_completed'
    && (!booking.booking_reference || e.booking_reference === booking.booking_reference)))
  const before = commit ? turns.slice(0, turns.indexOf(commit)) : turns
  const mandateTurn = [...before].reverse().find((t) => t.events.some((e) => isGuard(e, 'confirmation_required')))
  const issued = mandateTurn?.events.find((e) => isGuard(e, 'confirmation_required'))
  const requested = mandateTurn?.events.find((e) => e.name === 'booking_requested')
  const mandateAt = mandateTurn ? messages.findIndex((m) => m.result?.turn_id === mandateTurn.id) : -1
  const mandateResult = mandateAt >= 0 ? messages[mandateAt].result : undefined
  const held = mandateResult?.itinerary

  const approval = approvingMessage(messages, commit?.id, mandateAt)
  const id = confirmationId(mandateAt >= 0 ? messages[mandateAt].text : '', commit?.events ?? [])
  const results = new Map(messages.flatMap((m) => (m.result?.turn_id ? [[m.result.turn_id, m.result] as const] : [])))
  const pending = mandateResult?.pending_confirmation ?? undefined
  const record = booking.consent_record ?? null

  return {
    ...defined({
      kind: 'sandbox-booking-evidence',
      generated_at: new Date().toISOString(),
      generated_by: 'browser — unsigned demonstration export',
      reference: booking.booking_reference,
      total_usd: booking.total_usd,
      placed_at: booking.placed_at,
    }),
    server_consent_record: record,
    ...(record ? {} : { missing: ['server_consent_record'] }),
    ...defined({
      itinerary: itinerary ? defined({
        itinerary_id: itinerary.itinerary_id,
        booking_reference: itinerary.booking_reference,
        status: itinerary.status,
        title: itinerary.title,
        origin: itinerary.origin,
        destination: itinerary.destination,
        start_date: itinerary.start_date,
        end_date: itinerary.end_date,
        days: itinerary.days,
        travellers: itinerary.travellers,
        items: [...itinerary.flights, ...itinerary.hotels, ...itinerary.activities],
        pricing: itinerary.pricing,
      }) : undefined,
      mandate: mandateTurn ? defined({
        turn: number(mandateTurn.id),
        turn_id: mandateTurn.id,
        issued_at: issued?.ts,
        expires_at: pending?.expires_at,
        ttl_s: config.confirmation_ttl_s,
        ...id,
        itinerary_id: requested?.itinerary_id ?? issued?.itinerary_id,
        total_usd: pending?.total_usd ?? requested?.total_usd ?? issued?.total_usd,
        item_count: requested?.item_count ?? pending?.item_count ?? held?.item_count,
        items: held ? [...held.flights, ...held.hotels, ...held.activities].map((o) => ({
          offer_id: o.offer_id,
          kind: o.kind,
          title: o.title,
          price_usd: o.price_usd,
        })) : undefined,
        approval: approval ? defined({
          message: approval.text,
          sent_at: iso(seenAt.get(approval.id)),
          turn: commit ? number(commit.id) : undefined,
          turn_id: commit?.id,
          received_by_server_at: commit?.events.find((e) => e.name === 'turn_started')?.ts,
        }) : undefined,
      }) : undefined,
      policy_not_evidence: SERVER_POLICY,
      decision1: decisions(turns),
      guardrails: turns.flatMap((t, n) => t.events
        .filter((e) => e.kind === 'guardrail')
        .map((e) => defined({ turn: n + 1, ...received(e) }))),
      trace: {
        session_id: session,
        turns: turns.map((t, n) => defined({
          turn: n + 1,
          turn_id: t.id,
          trace_id: results.get(t.id)?.trace_id,
          span_id: results.get(t.id)?.span_id,
        })),
      },
      disclaimer: DISCLAIMER,
    }),
  }
}

/** Saves `data` as a JSON file through the browser's own download. */
export function saveJson(name: string, data: unknown): void {
  const url = URL.createObjectURL(new Blob([`${JSON.stringify(data, null, 2)}\n`], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = name
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 4000)
}

export function evidenceFileName(reference: string | undefined): string {
  return `evidence-${(reference ?? '').replace(/[^A-Za-z0-9_-]/g, '') || 'booking'}.json`
}

// ---- helpers ----------------------------------------------------------------------------

function isGuard(e: ActivityEvent, name: string): boolean {
  return e.kind === 'guardrail' && e.name === name
}

/** An event as received, minus `kind`, `model` and tool arguments. */
function received(e: ActivityEvent): Json {
  const out: Json = { ...e }
  delete out.kind
  delete out.model
  delete out.arguments
  return out
}

/** Drops fields that were never received, so absence is never written as a value. */
function defined(o: Json): Json {
  return Object.fromEntries(Object.entries(o).filter(([, v]) => (
    v !== undefined && v !== null && v !== '' && !(Array.isArray(v) && v.length === 0)
  )))
}

function iso(ms: number | undefined): string | undefined {
  return ms === undefined ? undefined : new Date(ms).toISOString()
}

/**
 * The traveller's message that approved the booking: the one before the reply to the
 * turn that committed it. When that reply was lost, it is the one before the first failed
 * reply after the mandate — nothing else can be sent while that outcome is open.
 */
function approvingMessage(messages: Message[], commitId: string | undefined, mandateAt: number): Message | undefined {
  let replyAt = commitId ? messages.findIndex((m) => m.result?.turn_id === commitId) : -1
  if (replyAt < 0 && mandateAt >= 0) {
    replyAt = messages.findIndex((m, i) => i > mandateAt && m.role === 'concierge' && !!m.failed && !m.result)
  }
  if (replyAt <= 0) return undefined
  return [...messages.slice(0, replyAt)].reverse().find((m) => m.role === 'traveller')
}

/**
 * The confirmation id, with where it came from. The server redacts it from tool
 * arguments, so the full id is only ever in the reply that presented the mandate, when
 * the concierge chose to state it.
 */
function confirmationId(reply: string, commitEvents: ActivityEvent[]): Json {
  const stated = [...new Set(reply.match(/\bcnf-[A-Za-z0-9_-]{6,}/g) ?? [])]
  if (stated.length === 1) {
    return {
      confirmation_id: stated[0],
      confirmation_id_source: 'As stated in the reply that presented the mandate; the server redacts it from tool arguments.',
    }
  }
  const onCall = commitEvents.find((e) => e.kind === 'tool' && typeof e.arguments?.confirmation_id === 'string')
  if (!onCall) return {}
  return {
    confirmation_id: onCall.arguments?.confirmation_id,
    confirmation_id_source: 'As recorded on the confirming tool call, redacted by the server.',
  }
}

/**
 * Every Decision-1 decision in the session, with its verdict, threshold and step as the
 * server recorded them. A check that arrived without a verdict is marked `not_observed`.
 */
function decisions(turns: Array<{ id: string; events: ActivityEvent[] }>): Json {
  const label = turns.flatMap((t) => t.events)
    .find((e) => e.name === 'decision_made' && /^Microsoft Decision-1$/.test(e.model ?? ''))?.model
  const events = turns.flatMap((t, n) => t.events
    .filter((e) => e.name === 'decision_made')
    .map((e) => {
      const row: Json = { turn: n + 1, ...received(e) }
      delete row.name
      if (isCheckDecision(e) && typeof e.verdict !== 'string') row.verdict = 'not_observed'
      return defined(row)
    }))
  return defined({
    model: label,
    note: 'Each verdict and threshold is as the server recorded it on the event. not_observed marks a '
      + 'check that arrived without a verdict; none is inferred. Ranking carries fit scores, not a verdict.',
    events,
  })
}
