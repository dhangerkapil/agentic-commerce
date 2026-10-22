/**
 * The evidence a dispute or an audit would need for one sandbox booking, assembled from
 * what this page already received: the receipt, the itinerary, the mandate the traveller
 * approved and their approving message, every Decision-1 routing, ranking and action
 * check in the session, and every guardrail.
 *
 * Nothing is inferred beyond pairing events the stream already relates — a check with the
 * tool it cleared, an approval with the turn that committed it — and anything that was
 * not received is left out rather than filled in. The `model` field is dropped from every
 * event, because older builds put a deployment name there; tool arguments are never
 * exported apart from the confirmation id, which the server redacts.
 */

import type { ActivityEvent, Booking, Config, Itinerary, Message } from './types'
import { groupTurns } from './turn'

/** What the server binds a confirmation to, as the mandate card states it. */
export const BOUND_TO = ['You', 'This conversation', 'Exact total', 'This itinerary', 'Single use']

/** What the server checks before it books, as the receipt states it. */
export const SERVER_CHECKS = [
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

export const EVIDENCE_HINT = 'What a dispute or audit would need: the mandate, the approval and every check.'

const DISCLAIMER = 'Sandbox PoC. Assembled in the browser from the server\'s event stream; not signed. '
  + 'In a pilot the server would sign and retain this record.'

const PURPOSES = new Set(['routing', 'ranking', 'action_check'])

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

  return defined({
    kind: 'sandbox-booking-evidence',
    generated_at: new Date().toISOString(),
    generated_by: 'browser — unsigned',
    reference: booking.booking_reference,
    total_usd: booking.total_usd,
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
      ttl_s: config.confirmation_ttl_s,
      ...id,
      itinerary_id: requested?.itinerary_id ?? issued?.itinerary_id,
      total_usd: mandateResult?.pending_confirmation?.total_usd ?? requested?.total_usd ?? issued?.total_usd,
      item_count: requested?.item_count ?? held?.item_count,
      items: held ? [...held.flights, ...held.hotels, ...held.activities].map((o) => ({
        offer_id: o.offer_id,
        kind: o.kind,
        title: o.title,
        price_usd: o.price_usd,
      })) : undefined,
      bound_to: [...BOUND_TO, 'Time-limited'],
      approval: approval ? defined({
        message: approval.text,
        sent_at: iso(seenAt.get(approval.id)),
        turn: commit ? number(commit.id) : undefined,
        turn_id: commit?.id,
        received_by_server_at: commit?.events.find((e) => e.name === 'turn_started')?.ts,
      }) : undefined,
    }) : undefined,
    server_checks: {
      enforced: SERVER_CHECKS,
      note: 'A booking is only committed when every check passes; a replay is refused.',
    },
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
  })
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

/** Every routing, ranking and action-check decision in the session, as received. */
function decisions(turns: Array<{ id: string; events: ActivityEvent[] }>): Json {
  const label = turns.flatMap((t) => t.events)
    .find((e) => e.name === 'decision_made' && /^Microsoft Decision-1$/.test(e.model ?? ''))?.model
  const events = turns.flatMap((t, n) => {
    const abstained = t.events.some((e) => isGuard(e, 'decision_abstained'))
    return t.events.flatMap((e, i) => {
      if (e.name !== 'decision_made' || !PURPOSES.has(e.decision_purpose ?? '')) return []
      const row: Json = { turn: n + 1, ...received(e) }
      delete row.name
      if (e.decision_purpose === 'routing') row.outcome = abstained ? 'abstained' : 'routed'
      if (e.decision_purpose === 'action_check') Object.assign(row, actionOutcome(t.events, i))
      return [defined(row)]
    })
  })
  return defined({
    model: label,
    note: 'Thresholds are applied by the server and are not part of its event stream; each outcome is what the server then did.',
    events,
  })
}

/** What became of the step an action check was about: the tool that ran, or the refusal. */
function actionOutcome(events: ActivityEvent[], at: number): Json {
  let capability: string | undefined
  for (let k = at - 1; k >= 0; k--) {
    const x = events[k]
    if (x.kind === 'stage' && x.name === 'tool_selection') { capability = x.capability; break }
    if (x.kind === 'tool' || x.name === 'decision_made') break
  }
  for (let k = at + 1; k < events.length; k++) {
    const x = events[k]
    if (isGuard(x, 'decision_refused')) return defined({ step_capability: capability, outcome: 'refused' })
    if (x.kind === 'tool') return defined({ step: x.name, step_status: x.status, outcome: 'approved' })
    if (x.name === 'decision_made' || x.name === 'agent_delegated') break
  }
  return defined({ step_capability: capability })
}
