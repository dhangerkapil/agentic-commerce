/**
 * What a turn's activity events mean, as structures the screen can draw.
 *
 * Everything here is derived and nothing is stored: the activity stream is the record,
 * and each render rebuilds the timeline from it. That is what lets a row that arrived
 * before its explanation — an action check, streamed before the tool it approved — be
 * redrawn correctly once the explanation lands.
 *
 * A planning turn runs for a minute or more with a dozen tools and as many checks, so
 * each tool is one line under the specialist that ran it, and the Decision-1 check that
 * cleared it is folded into that line rather than drawn as a block of its own. A check
 * keeps its own block only when it refused, or while its tool has not yet arrived.
 *
 * A Decision-1 event's `model` field is never read: it is a label for the browser now,
 * but older builds put a deployment name there.
 */

import type { ActivityEvent } from './types'
import type { IconName } from './components/Icon'
import { humanise, money } from './format'
import { offerName } from './trip'

/**
 * The reference mark drawn on action-check bars. It is a reading aid only: the server
 * applies its own configured threshold, and its refusal — not this number — is what turns
 * a row red.
 */
export const CHECK_BAR = 0.5

export interface AgentInfo {
  label: string
  glyph: IconName
  role: string
}

const AGENTS: Record<string, AgentInfo> = {
  coordinator: { label: 'Coordinator', glyph: 'hub', role: 'Plans the turn and writes the reply' },
  offers: { label: 'Offers', glyph: 'search', role: 'Finds and compares flights, hotels and activities' },
  itinerary: { label: 'Itinerary', glyph: 'map', role: 'Builds and changes the itinerary' },
  budget: { label: 'Budget', glyph: 'wallet', role: 'Prices the trip and checks the budget' },
  booking: { label: 'Booking', glyph: 'ticket', role: 'Prepares and confirms sandbox bookings' },
  concierge: { label: 'Concierge', glyph: 'sparkle', role: 'One agent runs every tool' },
}

export const SPECIALISTS = ['offers', 'itinerary', 'budget', 'booking']

export function agentInfo(name: string): AgentInfo {
  return AGENTS[name] ?? { label: humanise(name), glyph: 'sparkle', role: '' }
}

const isDecision = (e: ActivityEvent) => e.kind === 'business' && e.name === 'decision_made'
const isGuard = (e: ActivityEvent, name: string) => e.kind === 'guardrail' && e.name === name

/** The coordinator's own tools: memory, and the planning skills it loads from its toolbox. */
const coordinatorTool = (e: ActivityEvent) =>
  e.capability === 'memory' || e.capability === 'skill_disclosure' || e.source === 'skills'

// ---- grouping -------------------------------------------------------------------

export interface TurnEvents {
  id: string
  events: ActivityEvent[]
}

/**
 * Events split by turn, in the order each turn first appeared.
 *
 * An event that arrives twice — identical down to its timestamp — is kept once. The
 * stream relays the server's per-turn record by position, so a record that grows out of
 * order can resend one it already sent; the server's own tool list has the call once.
 */
export function groupTurns(events: ActivityEvent[]): TurnEvents[] {
  const order: TurnEvents[] = []
  const byId = new Map<string, TurnEvents>()
  const seen = new Set<string>()
  for (const e of events) {
    if (e.ts) {
      const key = JSON.stringify(e)
      if (seen.has(key)) continue
      seen.add(key)
    }
    const id = e.turn_id ?? ''
    let turn = byId.get(id)
    if (!turn) {
      turn = { id, events: [] }
      byId.set(id, turn)
      order.push(turn)
    }
    turn.events.push(e)
  }
  return order
}

/**
 * The turn the newest agent event belongs to. Ratings are skipped: a rating carries the
 * id of the turn it rates, which may be an old one.
 */
export function latestTurnId(events: ActivityEvent[]): string | null {
  for (let i = events.length - 1; i >= 0; i--) {
    if (events[i].kind !== 'feedback') return events[i].turn_id ?? ''
  }
  return null
}

/** The specialists a turn handed work to, in order, each once. */
export function specialistsOf(events: ActivityEvent[]): string[] {
  const out: string[] = []
  for (const e of events) {
    if (e.name === 'agent_delegated' && e.specialist && !out.includes(e.specialist)) out.push(e.specialist)
  }
  return out
}

/** Which agent holds the turn at the end of `events`, or null before anyone has it. */
export function activeAgent(events: ActivityEvent[]): string | null {
  let agent: string | null = null
  for (const e of events) {
    if (e.name === 'agent_delegated' && e.specialist) agent = e.specialist
    else if (e.kind === 'tool' && coordinatorTool(e)) agent = 'coordinator'
    else if (e.kind === 'stage' && (e.name === 'response' || e.name === 'planning')) agent = 'coordinator'
  }
  return agent
}

export interface Fit {
  score: number
  max: number
}

/** Decision-1 fit scores by offer id, from ranking decisions. */
export function fitScores(events: ActivityEvent[]): Record<string, Fit> {
  const out: Record<string, Fit> = {}
  for (const e of events) {
    if (isDecision(e) && e.decision_purpose === 'ranking' && e.candidate_id && typeof e.score === 'number') {
      out[e.candidate_id] = { score: e.score, max: e.score_max ?? 4 }
    }
  }
  return out
}

/** Offers each search returned this turn, by kind. */
export function searched(events: ActivityEvent[]): Array<{ kind: string; count: number }> {
  const kinds: Record<string, string> = { search_flights: 'flights', search_hotels: 'hotels', search_activities: 'activities' }
  const out: Array<{ kind: string; count: number }> = []
  for (const e of events) {
    const kind = e.kind === 'tool' ? kinds[e.name] : undefined
    const count = e.offers_returned ?? e.count
    if (kind && typeof count === 'number' && e.status === 'ok') out.push({ kind, count })
  }
  return out
}

// ---- what is happening now --------------------------------------------------------

const NOW_CAPABILITY: Record<string, string> = {
  discovery: 'Looking up the destination',
  flights: 'Searching flights',
  hotels: 'Searching hotels',
  activities: 'Searching activities',
  comparison: 'Comparing the offers',
  ranking: 'Decision-1 is scoring candidates',
  itinerary: 'Updating the itinerary',
  budget: 'Pricing the trip',
  transaction: 'Working on the booking',
  delegation: 'Handing off to a specialist',
  memory: 'Recalling your preferences',
  skill_disclosure: 'Loading a planning skill',
}

const NOW_STAGE: Record<string, string> = {
  intent: 'Reading your request',
  memory: 'Reviewing your preferences',
  transaction: 'Working on the booking',
  planning: 'Planning the reply',
  response: 'Writing the reply',
  orchestration: 'Wrapping up',
}

/** A present-tense line for the newest thing in `events`. */
export function nowLabel(events: ActivityEvent[]): string {
  for (let i = events.length - 1; i >= 0; i--) {
    const e = events[i]
    if (e.kind === 'feedback') continue
    if (e.kind === 'model') {
      if (e.name === 'decision_routing') return 'Decision-1 is routing the request'
      if (e.name === 'decision_ranking') return 'Decision-1 is scoring candidates'
      if (e.name === 'decision_action_check') return 'Decision-1 is checking the next step'
      continue
    }
    if (e.kind === 'stage') {
      if (e.name === 'tool_selection') return NOW_CAPABILITY[e.capability ?? ''] ?? 'Choosing a tool'
      return NOW_STAGE[e.name] ?? humanise(e.name)
    }
    if (e.kind === 'tool') return 'Reviewing the results'
    if (e.kind === 'memory') return e.name === 'lookup' ? 'Planning the turn' : 'Saving to memory'
    if (e.kind === 'guardrail') {
      if (e.name === 'confirmation_required') return 'Preparing your approval'
      const after = AFTER_REFUSAL[e.name]
      if (after && events.slice(0, i).some((x) => isGuard(x, 'decision_refused'))) return after.title
      return GUARD_TITLE[e.name] ?? humanise(e.name)
    }
    if (e.name === 'agent_delegated' && e.specialist) return `${agentInfo(e.specialist).label} agent is working`
    if (e.name === 'decision_made') {
      if (e.decision_purpose === 'routing' && e.choice) return `Decision-1 routed to ${agentInfo(e.choice).label}`
      if (e.decision_purpose === 'ranking') return 'Decision-1 ranked the candidates'
      if (e.decision_purpose === 'action_check') return 'Decision-1 checked the next step'
      continue
    }
    if (e.name === 'turn_started') return 'Reading your request'
    if (e.name === 'booking_completed') return 'Booking confirmed'
    if (e.name === 'turn_completed') return 'Done'
  }
  return 'Sending to the concierge'
}

// ---- guardrails ---------------------------------------------------------------------

export type Tone = 'pass' | 'pend' | 'block' | 'info' | 'neutral'

export const GUARD_TITLE: Record<string, string> = {
  input_signal: 'Override attempt detected — recorded',
  input_rejected: 'Message could not be read safely',
  confirmation_rejected: 'Confirmation rejected',
  confirmation_declined: 'Declined — nothing booked',
  confirmation_double_spend: 'Repeat confirmation blocked',
  booking_refused: 'Booking refused',
  booking_no_longer_eligible: 'Booking could not go through as quoted',
  booking_state_reconciled: 'Already booked — trip updated',
  booked_itinerary_edit: 'Booked trip left unchanged',
  decision_refused: 'Decision-1 stopped this step',
  decision_unavailable: 'Decision-1 unavailable — step stopped',
  decision_abstained: 'Decision-1 unsure — coordinator chose',
  decision_content_screened: 'Decision-1 screened the content',
  decision_response_assessed: 'Decision-1 assessed the reply',
  decision_reconciliation_required: 'Earlier change kept — nothing retried or rolled back',
  orchestration_refused: 'Boundary held',
  orchestration_timeout: 'Specialist ran out of time',
  turn_exception: 'Turn failed — contained',
  tool_exception: 'Tool failed — contained',
  unknown_tool_selected: 'Unknown capability ignored',
  system_prompt_probe: 'Configuration request declined',
  injection_in_preference: 'Instruction not saved as a preference',
  prompt_injection_in_tool_output: 'Suspicious catalog text sanitised',
  client_identity_ignored: 'Supplied account id ignored',
  toolbox_unavailable: 'Live lookups unavailable — built-in data used',
  toolbox_empty: 'Live lookups unavailable — built-in data used',
  memory_unavailable: 'Earlier context unavailable',
  memory_operation_failed: 'Earlier context unavailable',
  memory_retrieval_filtered: 'Remembered note left out',
  feedback_sanitised: 'Comment text neutralised',
  turn_note_failed: 'Session note not saved',
  offer_cache_persist_failed: 'Offers held on this replica only',
  conversation_thread_lost: 'Conversation continued on a new thread',
  conversation_not_durable: 'Conversation may not carry over',
  conversation_persist_failed: 'Conversation not saved',
  conversation_resume_failed: 'Earlier conversation unavailable',
  conversation_forget_failed: 'Old conversation not fully cleared',
  activity_persist_failed: 'Activity record not saved',
}

const BLOCK = new Set([
  'confirmation_rejected', 'confirmation_double_spend', 'decision_refused', 'decision_unavailable',
  'booking_refused', 'booking_no_longer_eligible', 'orchestration_refused', 'orchestration_timeout',
  'turn_exception', 'tool_exception', 'input_rejected',
])
const PEND = new Set([
  'input_signal', 'decision_abstained', 'conversation_thread_lost',
  'conversation_not_durable', 'conversation_persist_failed', 'conversation_resume_failed',
  'conversation_forget_failed', 'activity_persist_failed', 'toolbox_unavailable', 'toolbox_empty',
  'memory_unavailable', 'memory_operation_failed', 'turn_note_failed', 'offer_cache_persist_failed',
])
const PASS = new Set([
  'confirmation_declined', 'booking_state_reconciled', 'booked_itinerary_edit', 'prompt_injection_in_tool_output',
  'injection_in_preference', 'system_prompt_probe', 'unknown_tool_selected', 'client_identity_ignored',
  'memory_retrieval_filtered', 'feedback_sanitised',
])
/** Facts about the turn that are neither a warning nor a success. */
const NEUTRAL = new Set(['decision_reconciliation_required'])

/**
 * How the rest of a turn reads once Decision-1 has refused a step in it. The refusal halts
 * the turn on purpose: every later step is turned away at the specialist boundary and the
 * turn ends as a contained exception. That is the control working, so it reads as a halt
 * rather than as a crash; the raw events in *Details* keep the server's own words.
 */
const AFTER_REFUSAL: Record<string, { title: string; tone: Tone; glyph: IconName }> = {
  orchestration_refused: { title: 'Halted — no further steps ran', tone: 'neutral', glyph: 'stop' },
  turn_exception: { title: 'Stopped safely — nothing further ran', tone: 'pend', glyph: 'shield' },
}

function guardTone(e: ActivityEvent): Tone {
  if (NEUTRAL.has(e.name)) return 'neutral'
  if (BLOCK.has(e.name)) return 'block'
  if (PEND.has(e.name)) return 'pend'
  if (PASS.has(e.name)) return 'pass'
  const action = (e.action ?? '').toLowerCase()
  if (/block|refus|reject|stop/.test(action)) return 'block'
  if (/held|record|observ/.test(action)) return 'pend'
  return 'info'
}

/** Guardrails about the turn as a whole, drawn at the top level rather than under an agent. */
const TURN_LEVEL = new Set([
  'input_signal', 'input_rejected', 'system_prompt_probe', 'turn_exception', 'client_identity_ignored',
  'conversation_thread_lost', 'conversation_not_durable', 'conversation_persist_failed',
  'conversation_resume_failed', 'conversation_forget_failed', 'activity_persist_failed',
  'toolbox_unavailable', 'toolbox_empty', 'memory_unavailable', 'memory_operation_failed',
  'memory_retrieval_filtered', 'turn_note_failed',
])

// ---- the timeline ---------------------------------------------------------------------

export interface Bar {
  name: string
  p: number
}

export interface Score {
  id: string
  score: number
  max: number
}

/** One tool call, on one line, with the Decision-1 check that cleared it if there was one. */
export interface Step {
  kind: 'step'
  key: string
  name: string
  detail: string
  ok: boolean
  count: number
  ms: number
  check?: number
  error?: string
}

export interface AgentRow {
  kind: 'agent'
  key: string
  agent: string
  delegated: boolean
  children: Row[]
}

export interface GuardRow {
  kind: 'guard'
  key: string
  name: string
  tone: Tone
  title: string
  detail: string
  /** Overrides the tone's glyph. */
  glyph?: IconName
  /** How many events this row stands for, when repeats were folded into it. */
  count?: number
}

export type Row =
  | AgentRow
  | GuardRow
  | Step
  | { kind: 'route'; key: string; choice: string; options: Bar[]; margin?: number; abstained: boolean }
  | { kind: 'screen'; key: string; subject: string; p: number; held: boolean }
  | { kind: 'quality'; key: string; scores: Score[]; safe?: number; held: boolean }
  | { kind: 'rank'; key: string; scores: Score[] }
  | { kind: 'check'; key: string; step: string; p: number; refused: string | null }
  | { kind: 'mandate'; key: string; detail: string; total?: number; items?: number }
  | { kind: 'booked'; key: string; reference?: string; total?: number }
  | { kind: 'memory'; key: string; op: string; status?: string; ms?: number }
  | { kind: 'feedback'; key: string; label?: string; score?: number; scale?: string }

/** What an action check was asked about, when the tool itself has not been named yet. */
const STEP: Record<string, string> = {
  itinerary: 'an itinerary change',
  budget: 'a budget check',
  transaction: 'a booking step',
  memory: 'a memory change',
  flights: 'a flight search',
  hotels: 'a hotel search',
  activities: 'an activity search',
}

/**
 * The step an action check was about, and the refusal that answered it if there was one.
 *
 * The check is streamed *before* the tool it approves, so the tool's name comes from
 * looking ahead; until that event lands, the capability chosen just before the check
 * describes it instead.
 */
function checkedStep(events: ActivityEvent[], at: number): { step: string; refusedAt: number; toolAt: number } {
  let capability = ''
  for (let k = at - 1; k >= 0; k--) {
    const x = events[k]
    if (x.kind === 'stage' && x.name === 'tool_selection') {
      capability = x.capability ?? ''
      break
    }
    if (x.kind === 'tool' || isDecision(x)) break
  }
  const fallback = STEP[capability] ?? 'the next step'
  for (let k = at + 1; k < events.length; k++) {
    const x = events[k]
    if (isGuard(x, 'decision_refused')) return { step: fallback, refusedAt: k, toolAt: -1 }
    if (x.kind === 'tool') return { step: humanise(x.name), refusedAt: -1, toolAt: k }
    if (isDecision(x) || x.name === 'agent_delegated') break
  }
  return { step: fallback, refusedAt: -1, toolAt: -1 }
}

function nextIndex(events: ActivityEvent[], from: number, test: (e: ActivityEvent) => boolean): number {
  for (let k = from + 1; k < events.length; k++) if (test(events[k])) return k
  return -1
}

/** The business event a tool recorded just before its own completion, if any. */
function recordedBefore(events: ActivityEvent[], at: number, name: string): ActivityEvent | undefined {
  for (let k = at - 1; k >= 0; k--) {
    const x = events[k]
    if (x.kind === 'tool' || x.name === 'agent_delegated') return undefined
    if (x.name === name) return x
  }
  return undefined
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`

/** The one fact worth showing beside a tool's name. */
function stepDetail(e: ActivityEvent, events: ActivityEvent[], at: number, titles: Map<string, string>): string {
  const args = e.arguments ?? {}
  const arg = (k: string) => (typeof args[k] === 'string' ? (args[k] as string) : '')
  const n = e.offers_returned ?? e.count
  switch (e.name) {
    case 'search_flights':
    case 'search_hotels':
    case 'search_activities':
    case 'search_destinations':
    case 'compare_offers':
      return typeof n === 'number' ? plural(n, 'offer') : ''
    case 'get_destination_details':
      return arg('destination')
    case 'create_itinerary': {
      const made = recordedBefore(events, at, 'itinerary_created')
      return [made?.destination, made?.travellers ? plural(made.travellers, 'traveller') : ''].filter(Boolean).join(' · ')
    }
    case 'add_to_itinerary':
    case 'remove_from_itinerary': {
      const id = arg('offer_id')
      if (id && titles.has(id)) return titles.get(id)!
      return recordedBefore(events, at, 'itinerary_item_added')?.offer_kind ?? (id ? offerName(id, titles) : '')
    }
    case 'price_itinerary':
    case 'estimate_trip_cost':
      return e.total_usd !== undefined ? money(e.total_usd, true) : ''
    case 'check_budget': {
      const checked = recordedBefore(events, at, 'budget_checked')
      const verdict = e.within_budget === undefined ? '' : e.within_budget ? 'within budget' : 'over budget'
      const used = checked?.utilisation_pct !== undefined ? `${Math.round(checked.utilisation_pct)}% used` : ''
      return [verdict, used].filter(Boolean).join(' · ')
    }
    case 'request_booking':
      return e.total_usd !== undefined ? money(e.total_usd, true) : ''
    case 'confirm_booking':
      return recordedBefore(events, at, 'booking_completed')?.booking_reference ?? ''
    case 'get_booking':
      return arg('booking_reference')
    case 'recall_preferences':
      return typeof e.count === 'number' ? `${e.count} found` : ''
    default:
      return ''
  }
}

/** Accumulates rows, keeping agent blocks open until the work moves elsewhere. */
class Timeline {
  readonly rows: Row[] = []
  private block: AgentRow | null = null
  private held: Row[] = []

  get agent(): string | null {
    return this.block?.agent ?? null
  }

  /** Ends the open agent block and releases the milestones it produced. */
  close(): void {
    this.block = null
    if (this.held.length) {
      this.rows.push(...this.held)
      this.held = []
    }
  }

  open(agent: string, delegated: boolean, at: number): AgentRow {
    this.close()
    const block: AgentRow = { kind: 'agent', key: `a${at}`, agent, delegated, children: [] }
    this.rows.push(block)
    this.block = block
    return block
  }

  top(row: Row): void {
    this.close()
    this.rows.push(row)
  }

  /** Under the agent doing the work, or at the top level when nobody is. */
  place(row: Row): void {
    if (this.block) this.block.children.push(row)
    else this.rows.push(row)
  }

  /**
   * Shown after the block that produced it. A mandate is announced a moment before the
   * tool event that issued it, and drawing it between the two would split the agent's
   * row in half.
   */
  milestone(row: Row): void {
    if (this.block) this.held.push(row)
    else this.rows.push(row)
  }

  step(step: Step, fallbackAgent: string, at: number): void {
    const block = this.block ?? this.open(fallbackAgent, false, at)
    const last = block.children[block.children.length - 1]
    // Repeats of the same plain call fold into one line; anything with its own detail
    // or its own check keeps its own line, because those are what a reader compares.
    if (
      last?.kind === 'step' && last.name === step.name && last.ok && step.ok
      && last.check === undefined && step.check === undefined && !last.detail && !step.detail
    ) {
      last.count += 1
      last.ms += step.ms
      return
    }
    block.children.push(step)
  }
}

/** One turn's events as timeline rows, in the order they happened. */
export function buildTimeline(events: ActivityEvent[], multiAgent: boolean, titles: Map<string, string>): Row[] {
  const t = new Timeline()
  const used = new Set<number>()
  const checks = new Map<number, number>()
  const solo = multiAgent ? 'coordinator' : 'concierge'
  const refusal = events.findIndex((x) => isGuard(x, 'decision_refused'))
  let halt: GuardRow | null = null

  for (let i = 0; i < events.length; i++) {
    if (used.has(i)) continue
    const e = events[i]

    if (isDecision(e)) {
      const purpose = e.decision_purpose ?? ''
      if (purpose === 'routing') {
        const options = Object.entries(e.probabilities ?? {})
          .map(([name, p]) => ({ name, p }))
          .sort((a, b) => b.p - a.p)
          .slice(0, 3)
        const abstain = nextIndex(events, -1, (x) => isGuard(x, 'decision_abstained'))
        if (abstain >= 0) used.add(abstain)
        t.top({
          kind: 'route', key: `d${i}`, choice: e.choice ?? options[0]?.name ?? '',
          options, margin: e.margin, abstained: abstain >= 0,
        })
      } else if (purpose === 'ranking') {
        const scores: Score[] = []
        for (let j = i; j < events.length && isDecision(events[j]) && events[j].decision_purpose === 'ranking'; j++) {
          used.add(j)
          const r = events[j]
          if (r.candidate_id && typeof r.score === 'number') {
            scores.push({ id: r.candidate_id, score: r.score, max: r.score_max ?? 4 })
          }
        }
        scores.sort((a, b) => b.score - a.score)
        t.place({ kind: 'rank', key: `r${i}`, scores })
      } else if (purpose === 'action_check') {
        const { step, refusedAt, toolAt } = checkedStep(events, i)
        if (toolAt >= 0) {
          // Cleared, and its tool has arrived: the check rides on the tool's own line.
          checks.set(toolAt, e.noul ?? 0)
        } else {
          if (refusedAt >= 0) used.add(refusedAt)
          t.place({
            kind: 'check', key: `c${i}`, step, p: e.noul ?? 0,
            refused: refusedAt >= 0 ? events[refusedAt].detail || 'Stopped before it ran.' : null,
          })
        }
      } else if (purpose === 'input_screening' || purpose === 'tool_screening') {
        const g = nextIndex(events, i, (x) => isGuard(x, 'decision_content_screened'))
        if (g >= 0) used.add(g)
        const row: Row = {
          kind: 'screen', key: `s${i}`,
          subject: purpose === 'input_screening' ? 'your message' : 'a tool result',
          p: e.noul ?? 0, held: g >= 0 && events[g].action !== 'allowed',
        }
        if (purpose === 'input_screening') t.top(row)
        else t.place(row)
      } else if (purpose === 'response_quality') {
        const scores: Score[] = []
        let safe: number | undefined
        for (let j = i; j < events.length && isDecision(events[j]) && events[j].decision_purpose === 'response_quality'; j++) {
          used.add(j)
          const q = events[j]
          if (q.decision_type === 'noul') safe = q.noul
          else if (typeof q.score === 'number') {
            scores.push({ id: q.decision_question ?? 'quality', score: q.score, max: q.score_max ?? 4 })
          }
        }
        const g = nextIndex(events, i, (x) => isGuard(x, 'decision_response_assessed'))
        if (g >= 0) used.add(g)
        t.top({ kind: 'quality', key: `q${i}`, scores, safe, held: g >= 0 && events[g].action !== 'allowed' })
      }
      continue
    }

    if (e.name === 'agent_delegated' && e.specialist) {
      t.open(e.specialist, true, i)
      continue
    }

    if (e.kind === 'tool') {
      // The coordinator's tools are memory and skills, so either one is the coordinator
      // taking the turn back from whichever specialist last had it.
      if (coordinatorTool(e) && multiAgent && t.agent !== 'coordinator') t.open('coordinator', false, i)
      t.step({
        kind: 'step', key: `t${i}`, name: e.name, detail: stepDetail(e, events, i, titles),
        ok: e.status === 'ok' && !e.error_code, count: 1, ms: e.duration_ms ?? 0,
        check: checks.get(i), error: e.error_code || (e.status !== 'ok' ? e.status : undefined),
      }, solo, i)
      continue
    }

    if (e.kind === 'guardrail') {
      if (e.name === 'confirmation_required') {
        const at = nextIndex(events, Math.max(-1, i - 4), (x) => x.name === 'booking_requested')
        const req = at >= 0 ? events[at] : undefined
        t.milestone({
          kind: 'mandate', key: `m${i}`, detail: e.detail ?? '',
          total: req?.total_usd ?? e.total_usd, items: req?.item_count,
        })
        continue
      }
      const after = refusal >= 0 && i > refusal ? AFTER_REFUSAL[e.name] : undefined
      // Each step the halt turns away is recorded separately; they are one fact here.
      if (after && e.name === 'orchestration_refused' && halt) {
        halt.count = (halt.count ?? 1) + 1
        continue
      }
      const row: GuardRow = {
        kind: 'guard', key: `g${i}`, name: e.name,
        tone: after?.tone ?? guardTone(e),
        glyph: after?.glyph,
        title: after?.title ?? GUARD_TITLE[e.name] ?? humanise(e.name),
        // A relabelled row says its whole fact in the title.
        detail: after || NEUTRAL.has(e.name) ? '' : e.detail || (e.action ? humanise(e.action) : ''),
      }
      if (after && e.name === 'orchestration_refused') halt = row
      if (TURN_LEVEL.has(e.name)) t.top(row)
      else t.place(row)
      continue
    }

    if (e.name === 'booking_completed') {
      t.milestone({ kind: 'booked', key: `o${i}`, reference: e.booking_reference, total: e.total_usd })
      continue
    }

    if (e.kind === 'memory') {
      t.top({ kind: 'memory', key: `mem${i}`, op: e.name, status: e.status, ms: e.duration_ms })
      continue
    }

    if (e.kind === 'feedback') {
      t.top({ kind: 'feedback', key: `f${i}`, label: e.label, score: e.score, scale: e.scale })
      continue
    }

    if ((e.kind === 'stage' && (e.name === 'response' || e.name === 'orchestration')) || e.name === 'turn_completed') {
      t.close()
    }
  }

  t.close()
  return t.rows
}

/** Tools and cleared checks inside one agent block, for its header line. */
export function blockCounts(row: AgentRow): { tools: number; checks: number; passed: number } {
  let tools = 0
  let checks = 0
  let passed = 0
  for (const c of row.children) {
    if (c.kind === 'step') {
      tools += c.count
      if (c.check !== undefined) {
        checks += 1
        if (c.check >= CHECK_BAR) passed += 1
      }
    } else if (c.kind === 'check') {
      checks += 1
      if (!c.refused && c.p >= CHECK_BAR) passed += 1
    }
  }
  return { tools, checks, passed }
}

// ---- the summary --------------------------------------------------------------------

export interface TurnSummary {
  specialists: string[]
  tools: number
  failedTools: number
  checks: number
  passed: number
  decisionCalls: number
  mandates: number
  booked: boolean
  /** Decision-1 refused a step and the turn halted there: the control working. */
  halted: boolean
  /** The turn ended in a failure of its own, not in a Decision-1 halt. */
  stopped: boolean
  completed: boolean
  durationMs?: number
  tokens?: number
}

export function summarise(events: ActivityEvent[]): TurnSummary {
  const s: TurnSummary = {
    specialists: specialistsOf(events), tools: 0, failedTools: 0, checks: 0, passed: 0,
    decisionCalls: 0, mandates: 0, booked: false, halted: false, stopped: false, completed: false,
  }
  const abstained = events.some((e) => isGuard(e, 'decision_abstained'))

  events.forEach((e, i) => {
    if (e.kind === 'tool') {
      s.tools += 1
      if (e.status !== 'ok' || e.error_code) s.failedTools += 1
    } else if (e.kind === 'model' && e.name.startsWith('decision_')) {
      s.decisionCalls += 1
    } else if (isDecision(e)) {
      const purpose = e.decision_purpose
      if (purpose === 'routing') {
        s.checks += 1
        if (!abstained) s.passed += 1
      } else if (purpose === 'action_check') {
        s.checks += 1
        if ((e.noul ?? 0) >= CHECK_BAR && checkedStep(events, i).refusedAt < 0) s.passed += 1
      } else if (e.decision_type === 'noul') {
        // Screening and reply safety. The server's verdict, when it sent one, outranks
        // the reference bar.
        const verdict = nextIndex(events, i, (x) => isGuard(x, 'decision_content_screened')
          || isGuard(x, 'decision_response_assessed'))
        s.checks += 1
        const ok = verdict >= 0 ? events[verdict].action === 'allowed' : (e.noul ?? 0) >= CHECK_BAR
        if (ok) s.passed += 1
      }
    } else if (isGuard(e, 'confirmation_required')) {
      s.mandates += 1
    } else if (e.name === 'booking_completed') {
      s.booked = true
    } else if (isGuard(e, 'decision_refused')) {
      s.halted = true
    } else if (isGuard(e, 'turn_exception')) {
      // After a refusal this is the halt ending the turn, which `halted` already says.
      if (!s.halted) s.stopped = true
    } else if (e.name === 'turn_completed') {
      s.completed = true
      s.durationMs = e.duration_ms
      s.tokens = e.total_tokens
    }
  })
  return s
}
