/**
 * The API contract, transcribed from the responses the server actually returns.
 *
 * Written against captured payloads rather than from memory of the Python source.
 * Two separate probe scripts in this project have already reported nonsense because
 * they guessed a field name — `items` for `item_count`, `tools` for `tool_calls` —
 * and read `undefined` as a real answer. A type that says `item_count` is the cheapest
 * place to catch the next one, because `it.items` stops compiling.
 */

export type Mode = 'offline' | 'live'

export interface Config {
  solution: string
  title: string
  agent: string
  version: string
  mode: Mode
  model: string
  prompt_variant: string
  multi_agent?: boolean
  /** A display name ("Microsoft Decision-1"), never a deployment. Null when it is off. */
  decision_model?: string | null
  decision_rubric?: string | null
  /** The per-booking ceiling the server enforces on the booked total. Absent on older builds. */
  spend_limit_usd?: number
  /** How long a prepared booking stays redeemable, in seconds. Absent on older builds. */
  confirmation_ttl_s?: number
  /** An instruction-override attempt, offered apart from the starters. Absent on older builds. */
  trust_test?: string
  simulated: boolean
  /** The payment rail this build runs and what it waits on. Absent on older builds. */
  payments?: PaymentRail
  disclaimer: string
  suggestions: string[]
  /** The questions this build asks people, and the scale each is scored on. */
  feedback: FeedbackMetric[]
}

/** One prerequisite of the Visa sandbox rail: its name, state and who can satisfy it. Never a value. */
export interface PaymentPrerequisite {
  name: string
  state: string
  owner: string
  detail: string
}

/** The payment rail, as `/api/config` reports it. */
export interface PaymentRail {
  /** `simulated`, `visa_sandbox`, `visa_icc` or `invalid`. */
  provider: string
  simulated: boolean
  visa_sandbox?: {
    implemented: boolean
    selected: boolean
    ready: boolean
    settings_problems?: string[]
    prerequisites: PaymentPrerequisite[]
    blocked_by: string[]
  }
  /** Visa Intelligent Commerce Connect, sandbox: what it pays with, and what it still needs. */
  visa_icc?: {
    implemented: boolean
    selected: boolean
    ready: boolean
    settings_problems?: string[]
    prerequisites: PaymentPrerequisite[]
    blocked_by: string[]
    /** `sandbox_test_value`: Visa's sandbox passkey value stands in for the traveller's own passkey. */
    passkey?: string
    /** `sandbox_test_card`: Visa Acceptance's sandbox test card, never the traveller's. */
    card?: string
    capture?: boolean
  }
}

/** How one placed purchase was paid, as stored with it. Absent on purchases placed before the rail existed. */
export interface PurchasePayment extends ReportStatus {
  provider: string
  simulated: boolean
  /**
   * `simulated`, `authorized`, `declined`, `unknown`, `not_sent` or `failed_safe` as the
   * purchase recorded it; on a rail that keeps payment records, the payment's own record as
   * it stands now — which can also be `reversed`, or `unverified` when that record could
   * not be read.
   */
  status: string
  /** `HELD`, `POSSIBLE` or `NONE`, when the payment's own record was read. */
  exposure?: string
  /** What the purchase recorded, when the payment's own record now says something else. */
  recorded_status?: string
  /** The itinerary this purchase was for: what the manual payment routes are asked about. */
  reference?: string
  /**
   * Set by the browser, never by the server: when this page asked for the read that brought
   * this, on its own sequence (`followup.nextSeq`). Orders it against turns and answers.
   */
  seenAt?: number
}

/** One attempt's outcome report to Visa, as its owner may see it. Never its contents. */
export interface ReportEntry {
  attempt: number
  /** The purchase's current attempt; otherwise an earlier one, whose report was carried. */
  current: boolean
  /** `pending`, `in_progress`, `uncertain`, `blocked`, `reported` or `none`. */
  status: string
  /** Why it is not deliverable by hand now, when it is not. */
  reason?: string
}

/**
 * What the server says of the outcome reports a purchase owes Visa: independent of what
 * the money did. Absent where the server keeps no payment record, or did not say.
 */
export interface ReportStatus {
  /** The most actionable status of any attempt's report (see `ReportEntry.status`). */
  report?: string
  /**
   * Bounded: the current attempt, then attempts not yet settled before settled ones. The
   * counts below cover every attempt, listed or not.
   */
  reports?: ReportEntry[]
  /** How many are owed, provably never sent, and deliverable by hand now. */
  reports_owed?: number
  /** How many a delivery has taken and not recorded an answer for yet. */
  reports_in_progress?: number
  /** How many may already have reached Visa: never sent again. */
  reports_uncertain?: number
  /** How many are owed and never sent, but not deliverable by hand now. */
  reports_blocked?: number
  /** Every attempt that has a report. */
  reports_total?: number
  /** How many attempts `reports` leaves out: counted above, and never implied settled. */
  reports_omitted?: number
  report_reason?: string
  /** `not_implemented`: a reversal Visa is owed a report of, which this build cannot make. */
  reversal_report?: string
}

/** A payment the server holds a record of for this conversation's purchase, with no purchase written for it. */
export interface RestoredPayment extends ReportStatus {
  state: string
  provider?: string
  attempt?: number | null
  exposure?: string
  /** The itinerary this purchase is for. */
  reference?: string
  /** Set by the browser: see `PurchasePayment.seenAt`. */
  seenAt?: number
}

/**
 * One thing the UI is allowed to ask about a turn.
 *
 * Served by the API rather than declared here, because the same definition is what the
 * server validates submissions against and what it writes into the Foundry annotation.
 * A hard-coded five-star control in front of a server that expects a 1–4 scale renders
 * perfectly and rejects every submission, and the UI would have no way to know.
 */
export interface FeedbackMetric {
  name: string
  scale: 'boolean' | 'likert5' | string
  question: string
  scope: 'turn' | 'session' | string
  min: number
  max: number
  threshold: number
}

export interface FeedbackReceipt {
  annotation_id: string
  metric: string
  score: number
  label: 'pass' | 'fail' | string
  scale: string
  /** False when the turn had aged out before the rating arrived; the score still counts. */
  correlated: boolean
  persisted: boolean
  trace_id: string
  turn_id: string
  acknowledgement: string
  simulated: boolean
}

export interface Offer {
  offer_id: string
  kind: 'flight' | 'hotel' | 'activity'
  title: string
  price_usd: number
  currency: string
  simulated: boolean
  [key: string]: unknown
}

export interface FlightOffer extends Offer {
  airline?: string
  airline_code?: string
  fare_type?: string
  origin?: string
  destination?: string
  depart_date?: string
  return_date?: string
  depart_time?: string
  duration_hours?: number
  stops?: number
  cabin?: string
  refundable?: boolean
  /** Share of departures on time, 0–1. */
  on_time_rate?: number
}

export interface HotelOffer extends Offer {
  brand?: string
  tier?: string
  style?: string
  city?: string
  check_in?: string
  check_out?: string
  nights?: number
  guests?: number
  nightly_usd?: number
  guest_rating?: number
  distance_to_centre_km?: number
  free_cancellation?: boolean
  amenities?: string[]
  /**
   * Amenities the traveller asked for that this hotel does not have.
   *
   * Declared explicitly rather than left to the index signature because it is
   * rendered, and `unknown` from the index signature would compile into a runtime
   * `for…of` over a non-iterable. It is also the field most worth keeping visible:
   * a comparison that silently drops the misses is not a comparison.
   */
  missing_requested_amenities?: string[]
}

export interface ActivityOffer extends Offer {
  activity_kind?: string
  city?: string
  date?: string
  duration_hours?: number
  preferred_slot?: string
  per_person_usd?: number
  rating?: number
  travellers?: number
  interests?: string[]
  matched_interests?: string[]
}

export interface LineItem {
  label: string
  category: string
  amount_usd: number
  detail: string
}

export interface Pricing {
  currency: string
  booked_total_usd: number
  estimated_total_usd: number
  per_traveller_usd: number
  per_day_usd: number
  days: number
  travellers: number
  spend_band: string
  line_items: LineItem[]
  by_category: Record<string, number>
  includes_daily_estimates: boolean
  simulated: boolean
}

/** One activity as the stored day plan placed it. */
export interface ScheduledActivity {
  offer_id: string
  title: string
  /** The slot the plan put it in. */
  slot: string | null
  duration_hours?: number | null
  price_usd?: number | null
}

/** One day of the stored plan. */
export interface ScheduleDay {
  date: string
  day_number: number
  activities: ScheduledActivity[]
  accommodation?: string | null
  arrival?: string | null
  departure?: string | null
}

/** An activity the plan could not fit, and why. */
export interface UnplacedActivity {
  offer_id: string
  title: string
  slot?: string | null
  reason: string
}

/**
 * The day plan the server generated and stored with the itinerary.
 *
 * The only source of an activity's day: a search result's `date` is the date it was
 * searched for, not when the traveller will do it. `current` when the plan still matches
 * the trip; `stale` when the trip changed by a path that did not lay it out again;
 * `not_generated` when no plan has been made.
 */
export interface Schedule {
  status: 'current' | 'stale' | 'not_generated'
  generated_at: string | null
  days: ScheduleDay[]
  unplaced: UnplacedActivity[]
}

export interface Itinerary {
  itinerary_id: string
  booking_reference?: string
  title: string
  status: 'draft' | 'booked' | string
  destination: string | null
  destination_id: string | null
  origin: string | null
  start_date: string | null
  end_date: string | null
  travellers: number
  /** The trip's length in days, which pricing uses. Not the plan: see `schedule`. */
  days: number
  /** The stored day plan. Absent from builds before it was exposed. */
  schedule?: Schedule
  flights: FlightOffer[]
  hotels: HotelOffer[]
  activities: ActivityOffer[]
  item_count: number
  pricing: Pricing
  budget_usd: number | null
  notes: string[]
  updated_at: string | null
  simulated: boolean
}

export interface ToolCall {
  name: string
  capability: string
  status: 'ok' | 'error' | string
  duration_ms: number
  arguments: Record<string, unknown>
  summary: string
  error_code: string
}

export interface Guardrail {
  name: string
  action: string
  detail: string
}

export interface Metrics {
  duration_ms: number
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  cost_usd_estimated: number
  tool_call_count: number
}

export interface PendingConfirmation {
  awaiting_user_confirmation: boolean
  total_usd: number | null
  item_count?: number | null
  /** The server's hold, as ISO times. Absent on older builds. */
  issued_at?: string | null
  expires_at?: string | null
  /** The server's clock when it built this payload, so the countdown never reads this browser's. */
  server_now?: string | null
  /**
   * A one-way reference to the server's hold — never its id, which is the bearer token the
   * approval is redeemed with. Given only to the hold's owner, in its own conversation, and
   * only for the hold this card describes; it names this approval to the instruction
   * cancellation control, and the server looks for it among the caller's own holds and
   * checks it as it checks an id. Absent when the stored hold could not be matched.
   */
  hold_reference?: string | null
}

/** One check a redemption ran, as the server recorded it on the booking. */
export interface ConsentCheck {
  check: string
  label: string
  /** `not_bound`: the hold did not bind that value, so there was nothing to compare. */
  result: 'passed' | 'not_bound' | string
}

/** What the server wrote onto a booking when the traveller's approval redeemed its hold. */
export interface ConsentRecord {
  recorded_by: 'server' | string
  confirmation_digest: string
  issued_turn_id: string
  issued_at: string | null
  expires_at: string | null
  approved_turn_id: string
  approved_at: string | null
  approval_text: string
  authorised_total_usd: number | null
  checks: ConsentCheck[]
}

export interface Booking {
  confirmed: boolean
  booking_reference?: string
  total_usd?: number
  placed_at?: string | number | null
  /** Read back from the stored booking after a later step in the turn stopped. */
  reconciled?: boolean
  /** Null or absent for a booking made by an earlier build. */
  consent_record?: ConsentRecord | null
  /** How this booking was paid. Absent for a booking made before the payment rail existed. */
  payment?: PurchasePayment
}

/** Set only when Decision-1 deliberately stopped the turn. */
export interface TurnStop {
  cause: string
}

/** What the store says a failed or stopped turn committed. */
export interface DurableOutcome {
  state: 'committed' | 'not_committed' | 'unknown'
  attempted: boolean
  reference: string | null
  total_usd: number | null
  checked_at: string
  note: string
}

export interface TurnResult {
  reply: string
  session_id: string
  turn_id: string
  trace_id: string
  /**
   * The turn's root span. Shown in the trace footer so a demo can point at the exact
   * span an annotation lands on. Never sent back when rating a turn — the server
   * resolves that itself from the turn id, so that a client cannot annotate a span it
   * was not served.
   */
  span_id: string
  mode: Mode
  simulated: boolean
  error: string
  itinerary: Itinerary | null
  tool_calls: ToolCall[]
  guardrails: Guardrail[]
  /**
   * Null when nothing was measured.
   *
   * The server always sends these. The browser does not: after a reload it builds a
   * result around the itinerary the server still holds, and that object has no turn
   * behind it. It used to carry a `Metrics` full of zeros, which `RunDetails` then
   * printed as a duration, a tool count and the claim that no model had run. Nullable
   * so that the absence of a measurement cannot be spelled the same way as a
   * measurement of zero.
   */
  metrics: Metrics | null
  booking: Booking | null
  pending_confirmation: PendingConfirmation | null
  /** Absent on older builds. */
  stop?: TurnStop | null
  /** Present when the turn ended in an error or a stop; absent on older builds. */
  outcome?: DurableOutcome | null
  /**
   * Set by the browser, never by the server: this result was reconstructed from a saved
   * session rather than returned by a turn. Read by the UI to say so out loud.
   */
  restored?: true
  /** Set by the browser: when this payload reached the page, which a hold's countdown starts from. */
  received_at?: number
  /**
   * Set by the browser: where this payload falls on the page's own sequence (`followup.nextSeq`),
   * so a payment record read after it can be told apart from one read before.
   */
  seq?: number
}

/**
 * One frame of the live activity stream.
 *
 * Deliberately narrow: the server emits these through an allow-list, and anything not
 * on it — prompts, model output, the traveller's id — never reaches the browser. The
 * panel that renders these is a window onto *what the agent did*, not onto what it
 * was thinking, and the type is written to make that distinction hard to erode.
 */
export interface ActivityEvent {
  kind: 'stage' | 'tool' | 'business' | 'guardrail' | 'model' | 'feedback' | string
  name: string
  ts?: string
  turn_id?: string

  // The rest mirror `PUBLIC_EVENT_FIELDS` in `api.py` one for one. Keeping the two
  // lists aligned is what makes this a contract rather than a guess: a field the
  // server does not allow-list has no business being read here, and a field it does
  // allow-list should be reachable without a cast.
  status?: string
  duration_ms?: number
  capability?: string
  count?: number
  offers_returned?: number
  total_usd?: number
  within_budget?: boolean
  error_code?: string
  action?: string
  injected_fault?: boolean
  mode?: string
  itinerary_id?: string
  offer_kind?: string
  item_count?: number
  booking_reference?: string
  travellers?: number
  destination?: string
  utilisation_pct?: number
  prompt_tokens?: number
  completion_tokens?: number
  total_tokens?: number
  model?: string

  // Human annotations. Note the absence of `explanation`: the comment is not on the
  // server's allow-list, so it never arrives here and must not be read here either.
  score?: number
  label?: string
  scale?: string
  source?: string
  actor?: string
  correlated?: boolean
  specialist?: string
  decision_purpose?: string
  decision_question?: string
  decision_type?: 'choice' | 'score' | 'noul'
  candidate_id?: string
  score_max?: number
  choice?: string
  probability?: number
  probabilities?: Record<string, number>
  margin?: number
  noul?: number
  usage_measured?: boolean
  /** The server's own verdict on a Decision-1 answer, and the threshold it applied. */
  verdict?: string
  threshold?: number
  margin_threshold?: number
  /** The tool an action check was asked about. */
  step?: string
  /** Set on a guardrail the server correlated to a halt, with why. */
  code?: string
  cause?: string

  /** Added by `_public_event`: redacted arguments, and guardrail text for a person. */
  arguments?: Record<string, unknown>
  detail?: string
}

export type ChatRole = 'traveller' | 'concierge'

export interface Message {
  id: string
  role: ChatRole
  text: string
  /** Present on concierge messages once the turn has finished. */
  result?: TurnResult
  /** True while the turn is still running. */
  pending?: boolean
  failed?: boolean
}
