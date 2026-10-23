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
 * keeps its own block when it refused, when it named no step, or while its tool has not
 * yet arrived; it is paired with the call to the tool its event names, never simply the
 * next tool.
 *
 * What a Decision-1 check decided is read from the verdict the server recorded on its own
 * event, never from a probability against a mark or from what happened next; a check with
 * no verdict is not observed. A guardrail is read as part of a Decision-1 halt only when
 * the event itself says so.
 *
 * A Decision-1 event's `model` field is never read: it is a label for the browser now,
 * but older builds put a deployment name there.
 */

import type { ActivityEvent, DurableOutcome, TurnStop } from './types'
import type { IconName } from './components/Icon'
import { humanise, money } from './format'
import { offerName } from './trip'

/**
 * The reference mark drawn on a Decision-1 bar whose event carries no threshold of its own.
 * A labelled reading aid only: what a check decided is its verdict.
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
const guardAt = (events: ActivityEvent[], k: number, name: string) => k < events.length && isGuard(events[k], name)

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

// ---- verdicts ---------------------------------------------------------------------------

/** What one Decision-1 check came to, by the verdict the server recorded on it. */
export type Outcome = 'approved' | 'refused' | 'abstained' | 'flagged' | 'not_observed'
export type Outcomes = Record<Outcome, number>

const VERDICTS = new Map<string, Outcome>([
  ['approved', 'approved'], ['routed', 'approved'], ['allowed', 'approved'], ['met', 'approved'],
  ['refused', 'refused'], ['blocked', 'refused'],
  ['abstained', 'abstained'],
  ['observed', 'flagged'], ['below', 'flagged'],
])

/** No verdict, or one this page does not know, is not observed — never approved by default. */
export function outcomeOf(e: ActivityEvent): Outcome {
  return (typeof e.verdict === 'string' && VERDICTS.get(e.verdict)) || 'not_observed'
}

export function noOutcomes(): Outcomes {
  return { approved: 0, refused: 0, abstained: 0, flagged: 0, not_observed: 0 }
}

const OUTCOME_WORDS: Array<[Outcome, string]> = [
  ['approved', 'approved'], ['refused', 'refused'], ['abstained', 'abstained'],
  ['flagged', 'flagged'], ['not_observed', 'not observed'],
]

/** "5 approved · 1 refused · 1 not observed", leaving out every empty bucket but approved. */
export function outcomeLine(o: Outcomes): string {
  return OUTCOME_WORDS
    .filter(([k]) => k === 'approved' || o[k] > 0)
    .map(([k, word]) => `${o[k]} ${word}`)
    .join(' · ')
}

/** Decision-1 answers the server gives a verdict on. Ranking is fit scores, not a check. */
const CHECKED = new Set(['routing', 'action_check', 'input_screening', 'tool_screening', 'response_quality'])

export function isCheckDecision(e: ActivityEvent): boolean {
  return isDecision(e) && CHECKED.has(e.decision_purpose ?? '')
}

/** Each Decision-1 call, by the name of its model event, and the decision that answers it. */
const ANSWERED_BY = new Map<string, (e: ActivityEvent) => boolean>([
  ['decision_routing', (e) => e.decision_purpose === 'routing'],
  ['decision_action_check', (e) => e.decision_purpose === 'action_check'],
  ['decision_tool_screening', (e) => e.decision_purpose === 'tool_screening'],
  ['decision_response_quality', (e) => e.decision_purpose === 'response_quality' && e.decision_type === 'noul'],
])

/**
 * Decision-1 calls whose decision never arrived, as on a stream cut between the two. A
 * decision that lands before its call's event answers that call when it comes.
 */
function unanswered(events: ActivityEvent[]): Set<number> {
  const open = new Map<string, number[]>()
  const early = new Map<string, number>()
  events.forEach((e, i) => {
    if (e.kind === 'model' && ANSWERED_BY.has(e.name)) {
      const credit = early.get(e.name) ?? 0
      if (credit > 0) early.set(e.name, credit - 1)
      else open.set(e.name, [...(open.get(e.name) ?? []), i])
      return
    }
    if (!isDecision(e)) return
    for (const [call, answers] of ANSWERED_BY) {
      if (!answers(e)) continue
      const waiting = open.get(call) ?? []
      if (waiting.length) open.set(call, waiting.slice(1))
      else early.set(call, (early.get(call) ?? 0) + 1)
    }
  })
  return new Set([...open.values()].flat())
}

/** Decision-1 failed to answer a check: unavailable, unless the call was a ranking. */
function failedCheck(events: ActivityEvent[], at: number): boolean {
  if (!isGuard(events[at], 'decision_unavailable')) return false
  for (let k = at - 1; k >= 0; k--) {
    const x = events[k]
    if (x.kind === 'stage' && x.name === 'tool_selection') return x.capability !== 'ranking'
    if (x.kind === 'tool' || isDecision(x)) break
  }
  return true
}

// ---- how a turn ended -------------------------------------------------------------------

/** The one halt cause that is Decision-1 working as intended. */
const SAFE_STOP = 'decision_refused'

/** A step turned away only because Decision-1 had already halted the turn, as the event says. */
export function isHaltFold(e: ActivityEvent): boolean {
  return isGuard(e, 'orchestration_refused') && e.code === 'turn_halted' && e.cause === SAFE_STOP
}

/** The turn ending because Decision-1 halted it, as the server correlated it. */
export function isSafeStop(e: ActivityEvent): boolean {
  return isGuard(e, 'turn_exception') && e.cause === SAFE_STOP
}

/** Whether a finished turn's own result says Decision-1 stopped it. */
export function stoppedByDecision(result: { stop?: TurnStop | null } | null | undefined): boolean {
  return result?.stop?.cause === SAFE_STOP
}

const OUTCOME_STATES = new Set(['committed', 'not_committed', 'unknown'])

/**
 * The store's account of a failed or stopped turn, when one arrived. A state this page
 * does not recognise reads as unknown, the one reading that cannot invite a second booking.
 */
export function readOutcome(raw: unknown): DurableOutcome | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const o = raw as Record<string, unknown>
  const state = typeof o.state === 'string' && OUTCOME_STATES.has(o.state) ? o.state : 'unknown'
  return {
    state: state as DurableOutcome['state'],
    attempted: o.attempted === true,
    reference: typeof o.reference === 'string' ? o.reference : null,
    total_usd: typeof o.total_usd === 'number' ? o.total_usd : null,
    checked_at: typeof o.checked_at === 'string' ? o.checked_at : '',
    note: typeof o.note === 'string' ? o.note : '',
  }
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
      return relabel(e)?.title ?? GUARD_TITLE[e.name] ?? humanise(e.name)
    }
    if (e.name === 'agent_delegated' && e.specialist) return `${agentInfo(e.specialist).label} agent is working`
    if (e.name === 'decision_made') {
      if (e.decision_purpose === 'routing') {
        if (e.verdict === 'abstained') return 'Decision-1 unsure — the coordinator is choosing'
        if (e.verdict === 'routed' && e.choice) return `Decision-1 routed to ${agentInfo(e.choice).label}`
        return 'Decision-1 scored the routes'
      }
      if (e.decision_purpose === 'ranking') return 'Decision-1 ranked the candidates'
      if (e.decision_purpose === 'action_check') {
        if (e.verdict === 'approved') return 'Decision-1 approved the next step'
        if (e.verdict === 'refused') return 'Decision-1 refused the next step'
        return 'Decision-1 checked the next step'
      }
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
  decision_reconciliation_required: 'An earlier step may have changed your itinerary — check it before continuing',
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
  payment_unavailable: 'Payment not available — approval kept',
  payment_not_completed: 'Payment did not complete — nothing booked',
  payment_session_closed: 'Payment session with Visa closed',
  payment_session_close_unconfirmed: 'Payment session with Visa not confirmed closed',
}

const BLOCK = new Set([
  'confirmation_rejected', 'confirmation_double_spend', 'decision_refused', 'decision_unavailable',
  'booking_refused', 'booking_no_longer_eligible', 'orchestration_refused', 'orchestration_timeout',
  'turn_exception', 'tool_exception', 'input_rejected', 'payment_unavailable', 'payment_not_completed',
])
const PEND = new Set([
  'input_signal', 'decision_abstained', 'conversation_thread_lost',
  'conversation_not_durable', 'conversation_persist_failed', 'conversation_resume_failed',
  'conversation_forget_failed', 'activity_persist_failed', 'toolbox_unavailable', 'toolbox_empty',
  'memory_unavailable', 'memory_operation_failed', 'turn_note_failed', 'offer_cache_persist_failed',
  'payment_session_close_unconfirmed',
])
const PASS = new Set([
  'confirmation_declined', 'booking_state_reconciled', 'booked_itinerary_edit', 'prompt_injection_in_tool_output',
  'injection_in_preference', 'system_prompt_probe', 'unknown_tool_selected', 'client_identity_ignored',
  'memory_retrieval_filtered', 'feedback_sanitised',
])
/** Facts about the turn that are neither a warning nor a success. */
const NEUTRAL = new Set(['decision_reconciliation_required', 'payment_session_closed'])

interface Relabel {
  title: string
  tone: Tone
  glyph: IconName
}

const HALTED: Relabel = { title: 'Halted — no further steps ran', tone: 'neutral', glyph: 'stop' }
const STOPPED_SAFELY: Relabel = { title: 'Stopped safely — nothing further ran', tone: 'pend', glyph: 'shield' }

/**
 * How a guardrail reads when the server tied it to a Decision-1 halt. The refusal stops the
 * turn on purpose: later steps are turned away and the turn ends as a contained exception,
 * which is the control working rather than a crash. Only events that carry that cause are
 * relabelled; any other refusal or failure keeps its own title and detail, whatever came
 * before it. The raw events in *Details* keep the server's own words.
 */
function relabel(e: ActivityEvent): Relabel | undefined {
  if (isHaltFold(e)) return HALTED
  if (isSafeStop(e)) return STOPPED_SAFELY
  return undefined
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
  check?: StepCheck
  error?: string
}

/** The action check paired with a step by the tool its event names. */
export interface StepCheck {
  p?: number
  threshold?: number
  outcome: Outcome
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

/** An action check, read from its own event, drawn on its own while no step carries it. */
export interface CheckRow {
  kind: 'check'
  key: string
  step: string
  /** Decision-1's probability that the step is appropriate, when the event carried one. */
  p?: number
  /** The server's threshold. Absent on older builds, when the bar shows a reading aid instead. */
  threshold?: number
  outcome: Outcome
  /** The refusal's own words, when the server's refusal directly followed the check. */
  detail: string
}

export interface RouteRow {
  kind: 'route'
  key: string
  choice: string
  options: Bar[]
  margin?: number
  threshold?: number
  marginThreshold?: number
  outcome: Outcome
}

export interface ScreenRow {
  kind: 'screen'
  key: string
  subject: string
  p?: number
  threshold?: number
  outcome: Outcome
}

/** One answer in a reply assessment: the safety probability, or a score out of `max`. */
export interface Grade {
  id: string
  type: 'safety' | 'score'
  value?: number
  max?: number
  threshold?: number
  outcome: Outcome
}

export type Row =
  | AgentRow
  | GuardRow
  | Step
  | CheckRow
  | RouteRow
  | ScreenRow
  | { kind: 'quality'; key: string; grades: Grade[] }
  | { kind: 'rank'; key: string; scores: Score[] }
  /** A Decision-1 call whose decision never arrived, named by its model event. */
  | { kind: 'unanswered'; key: string; call: string }
  | { kind: 'mandate'; key: string; detail: string; total?: number; items?: number }
  | { kind: 'booked'; key: string; reference?: string; total?: number }
  | { kind: 'memory'; key: string; op: string; status?: string; ms?: number }
  | { kind: 'feedback'; key: string; label?: string; score?: number; scale?: string }

/** What an action check was asked about, when the event does not name the step. */
const STEP: Record<string, string> = {
  itinerary: 'an itinerary change',
  budget: 'a budget check',
  transaction: 'a booking step',
  memory: 'a memory change',
  flights: 'a flight search',
  hotels: 'a hotel search',
  activities: 'an activity search',
}

/** The capability chosen just before a check, which describes it when its event names no step. */
function chosenStep(events: ActivityEvent[], at: number): string {
  for (let k = at - 1; k >= 0; k--) {
    const x = events[k]
    if (x.kind === 'stage' && x.name === 'tool_selection') return STEP[x.capability ?? ''] ?? 'the next step'
    if (x.kind === 'tool' || isDecision(x)) break
  }
  return 'the next step'
}

/**
 * The call an action check cleared: the next call to the tool its event names that no other
 * check has claimed, up to the next check on that same tool. No step named, no pairing.
 */
function pairedTool(events: ActivityEvent[], at: number, claimed: Set<number>): number {
  const step = events[at].step
  if (!step) return -1
  for (let k = at + 1; k < events.length; k++) {
    const x = events[k]
    if (x.kind === 'tool' && x.name === step && !claimed.has(k)) return k
    if (isDecision(x) && x.decision_purpose === 'action_check' && x.step === step) break
  }
  return -1
}

function nextIndex(events: ActivityEvent[], from: number, test: (e: ActivityEvent) => boolean): number {
  for (let k = from + 1; k < events.length; k++) if (test(events[k])) return k
  return -1
}

/** The first event after `from` that passes `test`, before the turn moves to a tool or a handoff. */
function within(events: ActivityEvent[], from: number, test: (e: ActivityEvent) => boolean): number {
  for (let k = from + 1; k < events.length; k++) {
    const x = events[k]
    if (test(x)) return k
    if (x.kind === 'tool' || x.name === 'agent_delegated') break
  }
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
  const checks = new Map<number, StepCheck>()
  const claimed = new Set<number>()
  const missing = unanswered(events)
  const solo = multiAgent ? 'coordinator' : 'concierge'
  let halt: GuardRow | null = null

  for (let i = 0; i < events.length; i++) {
    if (used.has(i)) continue
    const e = events[i]

    if (missing.has(i)) {
      const row: Row = { kind: 'unanswered', key: `u${i}`, call: e.name }
      if (e.name === 'decision_action_check' || e.name === 'decision_tool_screening') t.place(row)
      else t.top(row)
      continue
    }

    if (isDecision(e)) {
      const purpose = e.decision_purpose ?? ''
      if (purpose === 'routing') {
        const options = Object.entries(e.probabilities ?? {})
          .map(([name, p]) => ({ name, p }))
          .sort((a, b) => b.p - a.p)
          .slice(0, 3)
        const outcome = outcomeOf(e)
        // The guardrail restates the verdict, so it folds in only when the verdict says it.
        if (outcome === 'abstained') {
          const g = within(events, i, (x) => isGuard(x, 'decision_abstained'))
          if (g >= 0) used.add(g)
        }
        t.top({
          kind: 'route', key: `d${i}`, choice: e.choice ?? options[0]?.name ?? '', options,
          margin: e.margin, threshold: e.threshold, marginThreshold: e.margin_threshold, outcome,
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
        const outcome = outcomeOf(e)
        const toolAt = outcome === 'refused' ? -1 : pairedTool(events, i, claimed)
        if (toolAt >= 0) {
          // Its tool has arrived: the check rides on the tool's own line.
          claimed.add(toolAt)
          checks.set(toolAt, { p: e.noul, threshold: e.threshold, outcome })
        } else {
          const refusal = outcome === 'refused' && guardAt(events, i + 1, 'decision_refused')
          if (refusal) used.add(i + 1)
          t.place({
            kind: 'check', key: `c${i}`, step: e.step ? humanise(e.step) : chosenStep(events, i),
            p: e.noul, threshold: e.threshold, outcome, detail: refusal ? events[i + 1].detail ?? '' : '',
          })
        }
      } else if (purpose === 'input_screening' || purpose === 'tool_screening') {
        const outcome = outcomeOf(e)
        if (outcome !== 'not_observed' && guardAt(events, i + 1, 'decision_content_screened')) used.add(i + 1)
        const row: Row = {
          kind: 'screen', key: `s${i}`,
          subject: purpose === 'input_screening' ? 'your message' : 'a tool result',
          p: e.noul, threshold: e.threshold, outcome,
        }
        if (purpose === 'input_screening') t.top(row)
        else t.place(row)
      } else if (purpose === 'response_quality') {
        const grades: Grade[] = []
        let j = i
        for (; j < events.length && isDecision(events[j]) && events[j].decision_purpose === 'response_quality'; j++) {
          used.add(j)
          const q = events[j]
          grades.push(q.decision_type === 'noul'
            ? { id: q.decision_question ?? 'safety', type: 'safety', value: q.noul, threshold: q.threshold, outcome: outcomeOf(q) }
            : {
                id: q.decision_question ?? 'quality', type: 'score', value: q.score, max: q.score_max ?? 4,
                threshold: q.threshold, outcome: outcomeOf(q),
              })
        }
        if (grades.every((g) => g.outcome !== 'not_observed') && guardAt(events, j, 'decision_response_assessed')) used.add(j)
        t.top({ kind: 'quality', key: `q${i}`, grades })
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
      const fold = isHaltFold(e)
      // Each step the halt turns away is recorded separately; they are one fact here.
      if (fold && halt) {
        halt.count = (halt.count ?? 1) + 1
        continue
      }
      const as = relabel(e)
      const row: GuardRow = {
        kind: 'guard', key: `g${i}`, name: e.name,
        tone: as?.tone ?? guardTone(e),
        glyph: as?.glyph,
        title: as?.title ?? GUARD_TITLE[e.name] ?? humanise(e.name),
        // A relabelled row says its whole fact in the title.
        detail: as || NEUTRAL.has(e.name) ? '' : e.detail || (e.action ? humanise(e.action) : ''),
      }
      if (fold) halt = row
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

/** Tools and the action checks among them inside one agent block, for its header line. */
export function blockCounts(row: AgentRow): { tools: number; checks: number; outcomes: Outcomes } {
  let tools = 0
  let checks = 0
  const outcomes = noOutcomes()
  for (const c of row.children) {
    if (c.kind === 'step') {
      tools += c.count
      if (c.check) {
        checks += 1
        outcomes[c.check.outcome] += 1
      }
    } else if (c.kind === 'check') {
      checks += 1
      outcomes[c.outcome] += 1
    } else if (c.kind === 'unanswered' && c.call === 'decision_action_check') {
      checks += 1
      outcomes.not_observed += 1
    }
  }
  return { tools, checks, outcomes }
}

// ---- the summary --------------------------------------------------------------------

export interface TurnSummary {
  specialists: string[]
  tools: number
  failedTools: number
  /** Decision-1 checks, including any the server started and never answered. */
  checks: number
  /** Those checks by the verdict the server recorded; not observed where none arrived. */
  outcomes: Outcomes
  decisionCalls: number
  mandates: number
  booked: boolean
  /** The server tied the turn's end to a Decision-1 refusal: the control working. */
  halted: boolean
  /** The turn ended in a failure of its own, whatever came before it. */
  stopped: boolean
  completed: boolean
  durationMs?: number
  tokens?: number
}

export function summarise(events: ActivityEvent[]): TurnSummary {
  const s: TurnSummary = {
    specialists: specialistsOf(events), tools: 0, failedTools: 0, checks: 0, outcomes: noOutcomes(),
    decisionCalls: 0, mandates: 0, booked: false, halted: false, stopped: false, completed: false,
  }
  const missing = unanswered(events)
  const count = (o: Outcome) => {
    s.checks += 1
    s.outcomes[o] += 1
  }

  events.forEach((e, i) => {
    if (missing.has(i) || failedCheck(events, i)) count('not_observed')
    if (e.kind === 'tool') {
      s.tools += 1
      if (e.status !== 'ok' || e.error_code) s.failedTools += 1
    } else if (e.kind === 'model' && e.name.startsWith('decision_')) {
      s.decisionCalls += 1
    } else if (isCheckDecision(e)) {
      count(outcomeOf(e))
    } else if (isGuard(e, 'confirmation_required')) {
      s.mandates += 1
    } else if (e.name === 'booking_completed') {
      s.booked = true
    } else if (isHaltFold(e) || isSafeStop(e)) {
      s.halted = true
    } else if (isGuard(e, 'turn_exception')) {
      s.stopped = true
    } else if (e.name === 'turn_completed') {
      s.completed = true
      s.durationMs = e.duration_ms
      s.tokens = e.total_tokens
    }
  })
  return s
}
