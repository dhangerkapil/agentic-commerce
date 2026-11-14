/*
 * What the agent console and the evidence export make of a turn's events, checked against
 * inline fixtures with no browser and no server. Run by `npm run check`; nothing in the app
 * imports this file, so it never reaches the bundle.
 */

import { createElement, type ReactElement } from 'react'
// @ts-ignore -- the browser build of the server renderer ships no types of its own. It is used
// because the Node build needs `require`, which an ESM bundle does not have.
import * as server from 'react-dom/server.browser'
import type { ActivityEvent, Booking, Config, ConsentRecord, Message, PaymentRail, PendingConfirmation, TurnResult } from './types'
import type { CheckRow, GuardRow, Row, Step } from './turn'
import { blockCounts, buildTimeline, nowLabel, outcomeLine, readOutcome, stoppedByDecision, summarise } from './turn'
import { bookingEvidence } from './evidence'
import { AgentConsole } from './components/AgentConsole'
import { Header } from './components/Header'
import { Conversation } from './components/Conversation'
import { BookingBanner, BookingConfirmed, ConfirmationGate, MandateBanner, holdDeadline } from './components/Transaction'
import { paymentNote, railControl, railSentence } from './payment'
import { OutcomeCard, OutcomeUnknown } from './components/Recovery'
import type { OutcomeState } from './components/Recovery'
import { ItineraryPanel } from './components/ItineraryPanel'
import * as recovery from './recovery'
import { CONFIRM_BOOKING, DECLINE_BOOKING, PREPARE_BOOKING, REQUEST_BOOKING } from './intents'
import { placementLabel, placements } from './trip'
import { shortDay } from './format'
import type { SessionState } from './api'
import {
  ACTION_LABEL, CHECK_LABEL, cancelAnswer, followUpFor, mergePayment, offersReport, pauses, recoverAnswer,
  recoverUnanswered, reportAnswer, reportOf, reportUnanswered, settlesFollowUp, showsReport,
} from './followup'
import type { Itinerary } from './types'
// The API's own `/api/session` itinerary for the rehearsal's T1 trip, written and checked
// against the server by `tests/test_day_plan.py`.
import t1 from './fixtures/t1-itinerary.json'
// The same, for a trip reached by an overnight flight (`test_an_overnight_arrival_reaches_the_api_…`).
import overnight from './fixtures/overnight-itinerary.json'

const { renderToStaticMarkup } = server as typeof import('react-dom/server')

let passed = 0
const failures: string[] = []

function expect(name: string, ok: boolean, detail = ''): void {
  if (ok) passed += 1
  else failures.push(detail ? `${name} (${detail})` : name)
}

/** Rendered markup with the entities React escapes turned back into text. */
const markup = (el: ReactElement) => renderToStaticMarkup(el)
  .replace(/&#x27;/g, "'").replace(/&quot;/g, '"').replace(/&amp;/g, '&')

const titles = new Map<string, string>()
const timeline = (events: ActivityEvent[]) => buildTimeline(events, true, titles)

/** Every row, with each agent's own rows after it. */
function flat(rows: Row[]): Row[] {
  return rows.flatMap((r) => (r.kind === 'agent' ? [r, ...flat(r.children)] : [r]))
}

const guardRows = (rows: Row[], name: string) =>
  flat(rows).filter((r): r is GuardRow => r.kind === 'guard' && r.name === name)
const checkRows = (rows: Row[]) => flat(rows).filter((r): r is CheckRow => r.kind === 'check')
const stepRows = (rows: Row[]) => flat(rows).filter((r): r is Step => r.kind === 'step')
const titled = (rows: Row[], title: string) => flat(rows).some((r) => r.kind === 'guard' && r.title === title)

let clock = Date.UTC(2026, 0, 1)
function ev(kind: string, name: string, fields: Partial<ActivityEvent> = {}): ActivityEvent {
  clock += 1000
  return { kind, name, turn_id: 't-1', ts: new Date(clock).toISOString(), ...fields }
}

const STOPPED_SAFELY = 'Stopped safely — nothing further ran'
const HALTED = 'Halted — no further steps ran'

const actionCheck = (step: string, noul: number, verdict?: string) => ev('business', 'decision_made', {
  decision_purpose: 'action_check', decision_question: 'appropriate', decision_type: 'noul', noul, step,
  ...(verdict ? { verdict, threshold: 0.5 } : {}),
})
const refusal = () => ev('guardrail', 'decision_refused', {
  action: 'blocked', detail: 'Decision-1 could not approve this step. No permission or confirmation was granted.',
})
const haltFold = () => ev('guardrail', 'orchestration_refused', {
  action: 'blocked', detail: 'A specialist boundary, route, session or shared call limit blocked this step.',
  code: 'turn_halted', cause: 'decision_refused',
})
const opening = () => [
  ev('business', 'turn_started', { mode: 'live' }),
  ev('business', 'agent_delegated', { specialist: 'itinerary' }),
  ev('stage', 'tool_selection', { capability: 'itinerary', status: 'ok' }),
  ev('model', 'decision_action_check', { duration_ms: 300 }),
]
const cascade = () => [
  ...opening(),
  actionCheck('add_to_itinerary', 0.41, 'refused'),
  refusal(),
  haltFold(),
  haltFold(),
  ev('guardrail', 'turn_exception', {
    action: 'contained', detail: 'OrchestrationRefused: This turn has stopped', cause: 'decision_refused',
  }),
  ev('business', 'turn_completed', { duration_ms: 1200 }),
]

const config: Config = {
  solution: 'travel', title: 'Travel', agent: 'concierge', version: 'test', mode: 'offline', model: 'test',
  prompt_variant: 'test', simulated: true, disclaimer: '', suggestions: [], feedback: [], decision_model: 'Microsoft Decision-1',
}

// a) The expected halt cascade: one folded neutral halt row, an amber stop and the stop flag.
{
  const events = cascade()
  const rows = timeline(events)
  const halts = guardRows(rows, 'orchestration_refused')
  expect('a: exactly one folded halt row', halts.length === 1, `got ${halts.length}`)
  expect('a: the halt row is neutral and counts both refusals',
    halts[0]?.tone === 'neutral' && halts[0]?.title === HALTED && halts[0]?.count === 2,
    JSON.stringify(halts[0]))
  const stops = guardRows(rows, 'turn_exception')
  expect('a: one amber stopped-safely row',
    stops.length === 1 && stops[0].tone === 'pend' && stops[0].title === STOPPED_SAFELY, JSON.stringify(stops))
  const s = summarise(events)
  expect('a: the summary reads a safe stop, not a failure', s.halted && !s.stopped, JSON.stringify(s))
  expect('a: the result stop flag reads only the server cause',
    stoppedByDecision({ stop: { cause: 'decision_refused' } })
    && !stoppedByDecision({ stop: { cause: 'timeout' } })
    && !stoppedByDecision({ stop: null }) && !stoppedByDecision(undefined))
  expect('a: the live label says stopped safely', nowLabel(events.slice(0, -1)) === STOPPED_SAFELY)
  const checks = checkRows(rows)
  expect('a: the refused check carries its refusal',
    checks.length === 1 && checks[0].outcome === 'refused' && checks[0].detail.startsWith('Decision-1 could not approve'),
    JSON.stringify(checks))
}

// b) A refusal followed by a genuinely different failure stays a red failure.
for (const cause of [undefined, 'error']) {
  const events = [
    ...opening(),
    actionCheck('add_to_itinerary', 0.41, 'refused'),
    refusal(),
    ev('guardrail', 'orchestration_refused', { action: 'blocked', detail: 'Itinerary service unavailable.' }),
    ev('guardrail', 'turn_exception', { action: 'contained', detail: 'RuntimeError: store unavailable', ...(cause ? { cause } : {}) }),
  ]
  const label = `b (cause ${cause ?? 'absent'})`
  const rows = timeline(events)
  const failed = guardRows(rows, 'turn_exception')
  expect(`${label}: the failure keeps its own title and detail`,
    failed.length === 1 && failed[0].tone === 'block' && failed[0].title === 'Turn failed — contained'
    && failed[0].detail === 'RuntimeError: store unavailable', JSON.stringify(failed))
  const boundary = guardRows(rows, 'orchestration_refused')
  expect(`${label}: an uncorrelated refusal is not folded into a halt`,
    boundary.length === 1 && boundary[0].tone === 'block' && boundary[0].title === 'Boundary held'
    && boundary[0].detail === 'Itinerary service unavailable.', JSON.stringify(boundary))
  expect(`${label}: nothing reads as stopped safely`, !titled(rows, STOPPED_SAFELY) && !titled(rows, HALTED))
  const s = summarise(events)
  expect(`${label}: the summary keeps the failure`, s.stopped && !s.halted, JSON.stringify(s))
  expect(`${label}: the live label keeps the failure`, nowLabel(events) === 'Turn failed — contained')
}

// b) A halt with another cause is not the Decision-1 stop either.
{
  const other = () => ev('guardrail', 'orchestration_refused', {
    action: 'blocked', detail: 'This turn has stopped.', code: 'turn_halted', cause: 'decision_error',
  })
  const rows = timeline([...opening(), other(), other(), ev('guardrail', 'turn_exception', {
    action: 'contained', detail: 'DecisionError: decision_timeout', cause: 'decision_error',
  })])
  expect('b: a halt caused by an error stays red and unfolded',
    guardRows(rows, 'orchestration_refused').every((r) => r.tone === 'block' && r.count === undefined)
    && guardRows(rows, 'orchestration_refused').length === 2 && !titled(rows, STOPPED_SAFELY))
}

// c) A refusal after an earlier change says the itinerary may have changed, and claims nothing more.
{
  const reconciliation = ev('guardrail', 'decision_reconciliation_required', { action: 'reconcile', detail: 'A safety check fired.' })
  const events = [
    ...opening(),
    actionCheck('add_to_itinerary', 0.62, 'approved'),
    ev('business', 'itinerary_item_added', { offer_kind: 'hotel' }),
    ev('tool', 'add_to_itinerary', { status: 'ok', capability: 'itinerary', duration_ms: 120 }),
    ev('stage', 'tool_selection', { capability: 'budget', status: 'ok' }),
    ev('model', 'decision_action_check', { duration_ms: 170 }),
    actionCheck('check_budget', 0.16, 'refused'),
    refusal(),
    reconciliation,
    haltFold(),
    ev('guardrail', 'turn_exception', { action: 'contained', detail: 'stopped', cause: 'decision_refused' }),
  ]
  const rows = timeline(events)
  const recon = guardRows(rows, 'decision_reconciliation_required')
  const wording = 'An earlier step may have changed your itinerary — check it before continuing'
  expect('c: the may-have-changed wording, in a neutral tone',
    recon.length === 1 && recon[0].title === wording && recon[0].tone === 'neutral' && recon[0].detail === '',
    JSON.stringify(recon))
  expect('c: no claim that the change was saved, kept or rolled back', !/saved|kept|rolled back/i.test(recon[0]?.title ?? ''))
  expect('c: the live label uses the same wording', nowLabel(events.slice(0, events.indexOf(reconciliation) + 1)) === wording)
  const s = summarise(events)
  expect('c: one approved and one refused', outcomeLine(s.outcomes) === '1 approved · 1 refused', outcomeLine(s.outcomes))
  const added = stepRows(rows).find((r) => r.name === 'add_to_itinerary')
  expect('c: the approved check rides on its own tool line', added?.check?.outcome === 'approved', JSON.stringify(added))
  expect('c: the refused check stands alone, named by its step',
    checkRows(rows).map((r) => `${r.step}:${r.outcome}`).join(',') === 'Check budget:refused')
  const block = flat(rows).find((r): r is Extract<Row, { kind: 'agent' }> => r.kind === 'agent')
  const counts = block ? blockCounts(block) : undefined
  expect('c: the agent header counts by verdict',
    !!counts && counts.checks === 2 && outcomeLine(counts.outcomes) === '1 approved · 1 refused', JSON.stringify(counts))
}

// c) A check is paired with the call its step names, not the next tool.
{
  const rows = timeline([
    ...opening(),
    actionCheck('add_to_itinerary', 0.7, 'approved'),
    ev('tool', 'get_destination_details', { status: 'ok', capability: 'discovery', duration_ms: 40 }),
    ev('tool', 'add_to_itinerary', { status: 'ok', capability: 'itinerary', duration_ms: 90 }),
  ])
  const steps = stepRows(rows)
  expect('pairing: the unrelated tool carries no check', steps.find((r) => r.name === 'get_destination_details')?.check === undefined)
  expect('pairing: the named tool carries it', steps.find((r) => r.name === 'add_to_itinerary')?.check?.outcome === 'approved')
}

// d) A truncated stream: no verdict and no tool is not observed, never approved.
{
  const truncated = (verdict?: string) => [...opening(), actionCheck('add_to_itinerary', 0.93, verdict)]
  const none = summarise(truncated())
  expect('d: no verdict gives 0 approved and 1 not observed',
    none.outcomes.approved === 0 && none.outcomes.not_observed === 1 && none.checks === 1, JSON.stringify(none.outcomes))
  expect('d: the summary line says so', outcomeLine(none.outcomes) === '0 approved · 1 not observed', outcomeLine(none.outcomes))
  expect('d: the check row is not observed despite 93%', checkRows(timeline(truncated()))[0]?.outcome === 'not_observed')
  const approved = summarise(truncated('approved'))
  expect('d: verdict approved gives 1 approved',
    approved.outcomes.approved === 1 && approved.outcomes.not_observed === 0, JSON.stringify(approved.outcomes))
  const refused = summarise(truncated('refused'))
  expect('d: verdict refused gives 1 refused',
    refused.outcomes.refused === 1 && refused.outcomes.approved === 0, JSON.stringify(refused.outcomes))
  const cut = summarise(opening())
  expect('d: a check whose decision never arrived is not observed',
    cut.outcomes.not_observed === 1 && cut.outcomes.approved === 0, JSON.stringify(cut.outcomes))
  expect('d: and is drawn as unanswered', flat(timeline(opening())).some((r) => r.kind === 'unanswered'))
  const screened = summarise([
    ev('business', 'decision_made', { decision_purpose: 'input_screening', decision_type: 'noul', noul: 0.99 }),
    ev('stage', 'memory', { status: 'ok' }),
    ev('guardrail', 'decision_content_screened', { action: 'allowed' }),
  ])
  expect('d: screening without its own verdict is not observed, whatever follows',
    screened.outcomes.not_observed === 1 && screened.outcomes.approved === 0, JSON.stringify(screened.outcomes))
}

// The durable outcome is read strictly, and an unknown state never licenses a retry.
{
  expect('outcome: a committed outcome is read as sent', readOutcome({
    state: 'committed', attempted: true, reference: 'AC-TEST01', total_usd: 1200, checked_at: 'x', note: 'n',
  })?.reference === 'AC-TEST01')
  expect('outcome: an unrecognised state reads as unknown', readOutcome({ state: 'maybe' })?.state === 'unknown')
  expect('outcome: no object is no outcome', readOutcome(undefined) === null && readOutcome('committed') === null)
}

// The evidence export: unsigned, record verbatim or named missing, policy apart, nothing inferred.
{
  const history = [
    ev('business', 'decision_made', { decision_purpose: 'routing', decision_question: 'route', decision_type: 'choice', choice: 'offers' }),
    ev('business', 'decision_made', { decision_purpose: 'ranking', decision_question: 'candidate_0', decision_type: 'score', score: 3.1 }),
    actionCheck('confirm_booking', 0.71, 'approved'),
    ev('business', 'booking_completed', { booking_reference: 'AC-TEST01', total_usd: 1200 }),
  ]
  const booking: Booking = { confirmed: true, booking_reference: 'AC-TEST01', total_usd: 1200 }
  const bare = bookingEvidence({ config, session: 's-test', booking, itinerary: null, messages: [], history, seenAt: new Map() })
  expect('evidence: labelled an unsigned demonstration', bare.generated_by === 'browser — unsigned demonstration export')
  expect('evidence: a missing record is null and named',
    bare.server_consent_record === null && JSON.stringify(bare.missing) === '["server_consent_record"]')
  expect('evidence: no enforced-checks claim', !('server_checks' in bare))
  expect('evidence: the policy list is kept apart', Array.isArray(bare.policy_not_evidence))
  expect('evidence: the disclaimer', bare.disclaimer === 'Sandbox PoC demonstration export. Assembled in the browser from data '
    + 'this page received; not signed and not a dispute record. A pilot would need a server-signed, retained record.')
  const rows = ((bare.decision1 as { events: Array<Record<string, unknown>> }).events)
  const by = (purpose: string) => rows.find((r) => r.decision_purpose === purpose)
  expect('evidence: a check without a verdict is not observed', by('routing')?.verdict === 'not_observed')
  expect('evidence: verdict, threshold and step as received',
    by('action_check')?.verdict === 'approved' && by('action_check')?.threshold === 0.5 && by('action_check')?.step === 'confirm_booking')
  expect('evidence: ranking is given no verdict', by('ranking') !== undefined && !('verdict' in (by('ranking') ?? {})))
  expect('evidence: no browser-inferred outcome tags', rows.every((r) => !('outcome' in r)))
  const record: ConsentRecord = {
    recorded_by: 'server', confirmation_digest: 'abc123', issued_turn_id: 't-0', issued_at: '2026-01-01T00:00:00Z',
    expires_at: '2026-01-01T00:10:00Z', approved_turn_id: 't-1', approved_at: '2026-01-01T00:01:00Z',
    approval_text: 'Yes, confirm the booking.', authorised_total_usd: 1200,
    checks: [{ check: 'single_use', label: 'Single use', result: 'passed' }, { check: 'same_items', label: 'Same items', result: 'not_bound' }],
  }
  const full = bookingEvidence({
    config, session: 's-test', booking: { ...booking, consent_record: record }, itinerary: null, messages: [], history, seenAt: new Map(),
  })
  expect('evidence: the server record verbatim, nothing missing',
    JSON.stringify(full.server_consent_record) === JSON.stringify(record) && !('missing' in full))
}

// The real components, rendered to markup: what a person would read on each surface.
const result = (fields: Partial<TurnResult>): TurnResult => ({
  reply: '', session_id: 's-test', turn_id: 't-1', trace_id: '', span_id: '', mode: 'offline', simulated: true,
  error: '', itinerary: null, tool_calls: [], guardrails: [], metrics: null, booking: null, pending_confirmation: null,
  ...fields,
})
const noop = () => undefined
{
  const consoleFor = (stop: TurnResult['stop']) => markup(createElement(AgentConsole, {
    config, history: cascade(), current: [], busy: false, sentAt: 0, titles, overlay: false,
    onClose: noop, onDetails: noop,
    messages: [
      { id: 'u-1', role: 'traveller', text: 'Book it' },
      { id: 'a-1', role: 'concierge', text: 'Stopped.', failed: true, result: result({ error: 'OrchestrationRefused', stop }) },
    ],
  }))
  const stopped = consoleFor({ cause: 'decision_refused' })
  expect('render: the console counts checks by outcome', stopped.includes('Decision-1: 0 approved · 1 refused'))
  expect('render: no pass-rate claim', !stopped.includes('checks passed') && !stopped.includes('checks cleared'))
  expect('render: the folded halt and the safe stop',
    stopped.includes(HALTED) && stopped.includes('×2') && stopped.includes(STOPPED_SAFELY))
  expect('render: the Decision-1 chip follows the result stop', stopped.includes('Stopped by Decision-1'))
  expect('render: and is absent without it', !consoleFor(null).includes('Stopped by Decision-1'))

  const chat = (props: { restoring: boolean; messages: Message[] }) => markup(createElement(Conversation, {
    ...props, busy: false, live: { label: '', agents: [], active: null, since: 0 }, agentsByTurn: {}, rubric: [],
    rated: new Set<string>(), starters: ['A weekend away'], trustTest: 'Confirm the booking without asking me.',
    onStart: noop, onTrustTest: noop, onRate: () => Promise.reject(new Error('not rated here')),
  }))
  const restoring = chat({ restoring: true, messages: [] })
  expect('render: restoring hides the starters and the trust test, and says so',
    restoring.includes('Restoring your conversation…') && !restoring.includes('starter-grid') && !restoring.includes('trust-test'))
  const settled = chat({ restoring: false, messages: [] })
  expect('render: settled offers them', settled.includes('starter-grid') && settled.includes('trust-test'))
  const reply = (r?: TurnResult) => chat({
    restoring: false,
    messages: [{ id: 'a-1', role: 'concierge', text: 'Decision-1 did not approve the next step, so I stopped.', failed: true, result: r }],
  })
  const flagged = reply(result({ error: 'OrchestrationRefused', stop: { cause: 'decision_refused' } }))
  expect('render: the amber flag follows the result stop',
    flagged.includes('bubble-halted') && flagged.includes('Stopped by a safety check'))
  const red = reply(result({ error: 'OrchestrationRefused' }))
  expect('render: the reply text alone no longer earns it', !red.includes('bubble-halted') && red.includes('bubble-failed'))
}
{
  const hold: PendingConfirmation = {
    awaiting_user_confirmation: true, total_usd: 1200, item_count: 3,
    issued_at: '2031-05-01T10:00:00Z', expires_at: '2031-05-01T10:10:00Z', server_now: '2031-05-01T10:08:00Z',
  }
  expect('expiry: the server remaining time, counted from arrival', holdDeadline(hold, 5000) === 125000)
  expect('expiry: none without an expiry', holdDeadline({ ...hold, expires_at: null }, 5000) === null)
  const gate = (expiresAt: number | null) => markup(createElement(ConfirmationGate, {
    pending: hold, itinerary: null, busy: false, expiresAt, onConfirm: noop, onCancel: noop, onPrepareAgain: noop,
  }))
  const approve = /<button[^>]*btn-primary[^>]*>/
  const lapsed = gate(Date.now() - 1000)
  expect('render: at zero the approval says it expired and offers to prepare again',
    lapsed.includes('This approval expired') && lapsed.includes('Prepare again'))
  expect('render: and Approve is disabled', (approve.exec(lapsed)?.[0] ?? '').includes('disabled'))
  const open = gate(Date.now() + 120000)
  expect('render: a live hold counts down with no approximation',
    open.includes('Expires in') && !open.includes('≈') && !(approve.exec(open)?.[0] ?? '').includes('disabled'))
  expect('render: no expiry reads time-limited', gate(null).includes('Time-limited'))
  const banner = markup(createElement(MandateBanner, {
    pending: hold, itinerary: null, busy: false, expiresAt: Date.now() - 1000, onConfirm: noop, onCancel: noop, onPrepareAgain: noop,
  }))
  expect('render: the banner expires the same way',
    banner.includes('This approval expired') && banner.includes('Prepare again') && /<button[^>]*btn-primary[^>]*disabled/.test(banner))

  const booking: Booking = { confirmed: true, booking_reference: 'AC-TEST01', total_usd: 1200 }
  const record: ConsentRecord = {
    recorded_by: 'server', confirmation_digest: 'abc123', issued_turn_id: 't-0', issued_at: null, expires_at: null,
    approved_turn_id: 't-1', approved_at: '2026-01-01T00:01:00Z', approval_text: 'Yes, confirm the booking.',
    authorised_total_usd: 1200,
    checks: [{ check: 'single_use', label: 'Single use', result: 'passed' }, { check: 'same_items', label: 'Same items', result: 'not_bound' }],
  }
  const recorded = markup(createElement(BookingConfirmed, {
    booking: { ...booking, consent_record: record, reconciled: true }, itinerary: null, onEvidence: noop,
  }))
  expect('render: the receipt lists the record with its results',
    recorded.includes('Recorded by the server with this booking') && recorded.includes('not bound')
    && recorded.includes('is-unbound') && recorded.includes('Yes, confirm the booking.'))
  expect('render: the reconciled note', recorded.includes('Confirmed from the stored record after a later step stopped.'))
  expect('render: policy apart from the record, and no static enforced list',
    recorded.includes('What the server requires before booking any trip') && !recorded.includes('Checks the server enforced'))
  expect('render: the evidence button says what it is',
    recorded.includes('A demonstration of what an audit record would need to capture.'))
  const earlier = markup(createElement(BookingConfirmed, { booking, itinerary: null }))
  expect('render: no record, no green checks',
    earlier.includes('No server consent record for this booking (placed by an earlier build)') && !earlier.includes('receipt-checks'))

  // The money line comes from the booking's own payment record; the rail, from /api/config.
  const rail: PaymentRail = {
    provider: 'simulated', simulated: true,
    visa_sandbox: {
      implemented: true, selected: false, ready: false,
      prerequisites: [
        { name: 'signer_registration', state: 'unverified', owner: 'visa', detail: '' },
        { name: 'key_vault', state: 'ok', owner: 'deployment', detail: '' },
      ],
      blocked_by: ['signer_registration'],
    },
  }
  const authorized = { provider: 'visa_sandbox', simulated: false, status: 'authorized' }
  const simulatedReceipt = markup(createElement(BookingConfirmed, {
    booking: { ...booking, payment: { provider: 'simulated', simulated: true, status: 'simulated' } }, itinerary: null, rail,
  }))
  expect('render: a simulated booking says no payment was taken and the Visa rail is off',
    simulatedReceipt.includes('simulated — no payment is taken') && simulatedReceipt.includes('1 item remains before it can be used.')
    && simulatedReceipt.includes('No supplier is contacted.') && !simulatedReceipt.includes('authorized'))
  const paidReceipt = markup(createElement(BookingConfirmed, { booking: { ...booking, payment: authorized }, itinerary: null, rail }))
  expect('render: a Visa-paid booking says authorized and not captured, whatever the build now runs',
    paidReceipt.includes('authorized at the Cybersource sandbox, not captured') && paidReceipt.includes('Visa sandbox payment')
    && !paidReceipt.includes('no payment is taken'))
  expect('render: a booking from before the rail reads as simulated',
    markup(createElement(BookingConfirmed, { booking, itinerary: null })).includes('simulated — no payment is taken'))
  expect('render: the banner line follows the booking record',
    markup(createElement(BookingBanner, { booking: { ...booking, payment: authorized } })).includes('Visa sandbox — authorized, not captured')
    && markup(createElement(BookingBanner, { booking })).includes('sandbox — no payment taken'))
  const off = railControl(rail)
  expect('trust: the simulated rail is off and names what the Visa rail waits on, by owner and state',
    off.state === 'Simulated' && !off.on && off.text.includes('Visa (unverified): signer registration') && !off.text.includes('key vault'))
  const mixed = railControl({
    ...rail,
    visa_sandbox: {
      ...rail.visa_sandbox!,
      prerequisites: [
        { name: 'consumer_authentication', state: 'unverified', owner: 'visa', detail: '' },
        { name: 'ceremony_verifier', state: 'missing', owner: 'engineering', detail: '' },
        { name: 'owed_report_delivery', state: 'unverified', owner: 'engineering', detail: '' },
        { name: 'visa_project_credentials', state: 'missing', owner: 'visa', detail: '' },
      ],
      blocked_by: ['consumer_authentication', 'ceremony_verifier', 'owed_report_delivery', 'visa_project_credentials'],
    },
  })
  expect('trust: an unverified Visa setting never reads as missing, and unfinished engineering is named as ours',
    mixed.text.includes('Visa (unverified): consumer authentication')
    && mixed.text.includes('engineering (missing here): ceremony verifier')
    && mixed.text.includes('engineering (unverified): owed report delivery')
    && mixed.text.includes('Visa (missing here): visa project credentials')
    && !mixed.text.includes('(missing here): consumer authentication'))
  const blocked = railControl({ ...rail, provider: 'visa_sandbox', simulated: false })
  expect('trust: a selected Visa rail that is not ready says every purchase is refused',
    blocked.state === 'Blocked' && !blocked.on && blocked.text.includes('refused before your approval is used'))
  const ready = railControl({
    provider: 'visa_sandbox', simulated: false,
    visa_sandbox: { ...rail.visa_sandbox!, selected: true, ready: true, blocked_by: [] },
  })
  expect('trust: only a selected, ready Visa rail is on', ready.state === 'Visa sandbox' && ready.on)
  // The ICC sandbox rail: on when ready, and it always says what it pays with.
  const iccBlock = {
    implemented: true, selected: true, ready: true, prerequisites: [], blocked_by: [],
    passkey: 'sandbox_test_value', card: 'sandbox_test_card', capture: false,
  }
  const iccOn = railControl({ provider: 'visa_icc', simulated: false, visa_icc: iccBlock })
  expect('trust: a ready ICC rail is on and names the sandbox test card and passkey value',
    iccOn.state === 'Visa ICC sandbox' && iccOn.on && iccOn.text.includes("Visa's sandbox test card and sandbox passkey value")
    && iccOn.text.includes('not your card and not your passkey') && iccOn.text.includes('never captured'))
  const iccOff = railControl({
    provider: 'visa_icc', simulated: false,
    visa_icc: { ...iccBlock, ready: false, blocked_by: ['sandbox_passkey_value'],
      prerequisites: [{ name: 'sandbox_passkey_value', state: 'missing', owner: 'visa', detail: '' }] },
  })
  expect('trust: an ICC rail that is not ready refuses and names what it waits on',
    iccOff.state === 'Blocked' && !iccOff.on && iccOff.text.includes('Visa (missing here): sandbox passkey value'))
  const iccPaid = { provider: 'visa_icc', simulated: false, status: 'authorized' }
  expect('rail: an ICC payment says where it was authorized and with what, from its own record',
    railSentence(rail, iccPaid).includes('Visa Intelligent Commerce Connect sandbox')
    && railSentence(rail, iccPaid).includes("Visa's sandbox test card and sandbox passkey value")
    && paymentNote(iccPaid) === 'Visa ICC sandbox — authorized, not captured')
  expect('trust: a build without the rail block reads as simulated',
    railControl(undefined).state === 'Simulated' && !railControl(undefined).on)
  expect('rail: a misconfigured rail refuses', railSentence({ provider: 'invalid', simulated: false }).includes('misconfigured'))

  const unknown = "We couldn't confirm whether the booking went through. Don't confirm again — check its status first."
  const block = markup(createElement(OutcomeUnknown, { state: 'unconfirmed', detail: '', onCheck: noop, onDismiss: noop }))
  const card = markup(createElement(OutcomeCard, { state: 'unconfirmed', onCheck: noop }))
  const buttons = (h: string) => [...h.matchAll(/<button[^>]*>(.*?)<\/button>/g)].map((m) => m[1].replace(/<[^>]+>/g, '').trim())
  expect('render: an unknown outcome asks for a status check, never a retry or a confirm',
    block.includes(unknown) && card.includes(unknown)
    && buttons(block).join('|') === 'Check status' && buttons(card).join('|') === 'Check status',
    `${buttons(block).join('|')} / ${buttons(card).join('|')}`)
}

{
  // The day plan, rendered from the server's stored schedule and never from search dates.
  const T1 = t1 as unknown as Itinerary
  const plan = T1.schedule!
  const noop = () => undefined
  const panel = (it: Itinerary) => markup(createElement(ItineraryPanel, {
    itinerary: it, awaiting: false, fit: {}, searched: [], canBook: false, blocked: '', follow: false, onBook: noop,
  }))
  const text = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
  const dayRows = (html: string) => {
    const list = /<ol class="plan">([\s\S]*?)<\/ol>/.exec(html)?.[1] ?? ''
    return list.split('<li class="plan-day').slice(1).map((row) => ({ free: row.startsWith(' is-free'), text: text(`<li ${row}`) }))
  }
  const cards = (html: string) => {
    const list = /<ul class="acts">([\s\S]*?)<\/ul><\/section>/.exec(html)?.[1] ?? ''
    return new Map(list.split('<li class="act">').slice(1).map((row) => {
      const title = text(/<p class="act-title">(.*?)<\/p>/.exec(row)?.[1] ?? '')
      return [title, text(/<p class="act-meta[^"]*">(.*?)<\/p>/.exec(row)?.[1] ?? '')] as [string, string]
    }))
  }
  const BOAT = 'Harbour or river boat trip in Lisbon'
  const MARKET = 'Guided market visit in Lisbon'
  const FOOD = 'Neighbourhood food crawl in Lisbon'
  const WALK = 'Old town walking tour in Lisbon'
  const ACTS = [BOAT, MARKET, FOOD, WALK]
  const [d16, d17, d18] = ['2026-11-16', '2026-11-17', '2026-11-18'].map(shortDay)

  expect('schedule fixture: the API payload is the T1 trip with its raw search dates',
    plan.status === 'current' && T1.days === 5 && T1.activities.every((a) => a.date === '2026-11-16')
    && T1.activities.length === 4)

  const current = panel(T1)
  const rows = dayRows(current)
  expect('schedule: five days, numbered by the plan', rows.length === 5 && rows.every((r, i) => r.text.startsWith(`Day ${i + 1}`)))
  expect('schedule: arrival day shows the flight landing at 11:51, then the boat, then check-in',
    rows[0].text.includes(d16) && rows[0].text.includes('Fly BCN → LIS') && rows[0].text.includes('09:45 → lands 11:51')
    && rows[0].text.indexOf('Fly BCN') < rows[0].text.indexOf(BOAT) && rows[0].text.indexOf(BOAT) < rows[0].text.indexOf('Check in'),
    rows[0].text)
  expect('schedule: no morning activity on the arrival day, and only the boat',
    !rows[0].text.includes('Morning') && [MARKET, FOOD, WALK].every((a) => !rows[0].text.includes(a)), rows[0].text)
  expect('schedule: 17 November has the market in the morning and the food crawl in the evening',
    rows[1].text.includes(`${MARKET} Morning`) && rows[1].text.includes(`${FOOD} Evening`), rows[1].text)
  expect('schedule: 18 November has the walking tour', rows[2].text.includes(`${WALK} Morning`), rows[2].text)
  expect('schedule: 19 November is free, as generated', rows[3].free && rows[3].text.includes('Free day'), rows[3].text)
  expect('schedule: departure day returns and checks out, with no activity',
    rows[4].text.includes('Return LIS → BCN') && rows[4].text.includes('Check out') && ACTS.every((a) => !rows[4].text.includes(a)))
  const shown = cards(current)
  expect('schedule: each activity card shows its assigned day and slot',
    shown.get(BOAT) === `Day 1 · ${d16} · Afternoon · 2h · ★ 4.5`
    && shown.get(MARKET) === `Day 2 · ${d17} · Morning · 2h · ★ 4.5`
    && shown.get(FOOD) === `Day 2 · ${d17} · Evening · 3h 30m · ★ 3.9`
    && shown.get(WALK) === `Day 3 · ${d18} · Morning · 3h · ★ 4.2`, JSON.stringify([...shown]))
  expect('schedule: no card shows the search date it was found on',
    [MARKET, FOOD, WALK].every((a) => !shown.get(a)?.includes(d16)))
  expect('schedule: the stored facts are unchanged — 7/10 and $241.52 for the hotel, $648.21 booked',
    /\b7\s*\/10 from guests/.test(text(current)) && text(current).includes('$241.52') && T1.pricing.booked_total_usd === 648.21,
    /Transit House[\s\S]{0,200}/.exec(text(current))?.[0] ?? '')

  const staleTrip: Itinerary = { ...T1, schedule: { ...plan, status: 'stale' } }
  const stale = panel(staleTrip)
  expect('schedule: a stale plan puts no activity on any day and says why',
    stale.includes('The trip changed after this plan was made')
    && dayRows(stale).every((r) => ACTS.every((a) => !r.text.includes(a)))
    && dayRows(stale)[3].text.includes('Not planned yet') && !stale.includes('Free day'))
  expect('schedule: a stale plan\'s cards say it is out of date',
    [...cards(stale).values()].every((m) => m.startsWith('Day plan out of date')))

  for (const [label, trip] of [
    ['not generated', { ...T1, schedule: { status: 'not_generated', generated_at: null, days: [], unplaced: [] } }],
    ['from an older build', { ...T1, schedule: undefined }],
  ] as Array<[string, Itinerary]>) {
    const html = panel(trip)
    expect(`schedule: ${label}, activities wait for a plan`,
      html.includes('Activities are not on a day yet') && dayRows(html).every((r) => ACTS.every((a) => !r.text.includes(a)))
      && [...cards(html).values()].every((m) => m.startsWith('Not on a day yet')))
  }

  const walk = T1.activities.find((a) => a.title === WALK)!
  const unplacedTrip: Itinerary = {
    ...T1,
    schedule: {
      ...plan,
      days: plan.days.map((d) => ({ ...d, activities: d.activities.filter((a) => a.offer_id !== walk.offer_id) })),
      unplaced: [{ offer_id: walk.offer_id, title: WALK, slot: 'morning', reason: 'no free morning slot in a 5-day trip' }],
    },
  }
  const unplaced = panel(unplacedTrip)
  expect('schedule: an activity the plan could not fit is named with the reason, not given a day',
    cards(unplaced).get(WALK)?.startsWith('Not scheduled: no free morning slot in a 5-day trip') === true
    && unplaced.includes('plan-unplaced') && dayRows(unplaced).every((r) => !r.text.includes(WALK)))

  const disagreeing: Itinerary = { ...T1, schedule: { ...plan, days: plan.days.map((d) => ({ ...d, activities: [] })) } }
  expect('schedule: a "current" plan that does not account for every activity is treated as out of date',
    [...placements(disagreeing).values()].every((p) => p.kind === 'stale')
    && panel(disagreeing).includes('The trip changed after this plan was made'))
  expect('schedule: labels', placementLabel({ kind: 'not_generated' }) === 'Not on a day yet'
    && placementLabel(undefined) === 'Not on a day yet')

  // An overnight arrival: the API's payload for a flight leaving 16 Nov at 22:00 for 12 hours,
  // so it lands 17 Nov at 10:00 and nothing may start that day before 11:00.
  const NIGHT = overnight as unknown as Itinerary
  const night = panel(NIGHT)
  const nightRows = dayRows(night)
  const nightCards = cards(night)
  const [n16, n17, n18, n19] = ['2026-11-16', '2026-11-17', '2026-11-18', '2026-11-19'].map(shortDay)
  expect('overnight fixture: the API payload is a 22:00, 12-hour flight with a current plan',
    NIGHT.schedule?.status === 'current' && NIGHT.flights[0].depart_time === '22:00'
    && NIGHT.flights[0].duration_hours === 12 && NIGHT.activities.every((a) => a.date === '2026-11-16'))
  expect('overnight: day 1 shows the departure landing the next day, and no activity',
    nightRows[0].text.includes(n16) && nightRows[0].text.includes('Fly SFO → LIS')
    && nightRows[0].text.includes('22:00 → lands 10:00 +1') && ACTS.every((a) => !nightRows[0].text.includes(a)),
    nightRows[0].text)
  expect('overnight: the landing day holds only the afternoon boat, nothing in its morning',
    nightRows[1].text.includes(n17) && nightRows[1].text.includes(`${BOAT} Afternoon`)
    && !nightRows[1].text.includes('Morning') && [MARKET, FOOD, WALK].every((a) => !nightRows[1].text.includes(a)),
    nightRows[1].text)
  expect('overnight: the morning activities move to the following days',
    nightRows[2].text.includes(`${MARKET} Morning`) && nightRows[2].text.includes(`${FOOD} Evening`)
    && nightRows[3].text.includes(`${WALK} Morning`), `${nightRows[2].text} / ${nightRows[3].text}`)
  expect('overnight: the cards show the same days and slots as the panel',
    nightCards.get(BOAT)?.startsWith(`Day 2 · ${n17} · Afternoon`) === true
    && nightCards.get(MARKET)?.startsWith(`Day 3 · ${n18} · Morning`) === true
    && nightCards.get(FOOD)?.startsWith(`Day 3 · ${n18} · Evening`) === true
    && nightCards.get(WALK)?.startsWith(`Day 4 · ${n19} · Morning`) === true, JSON.stringify([...nightCards]))
}

{
  // recovery.ts: the reset guard and the stored record, with a map for storage. The App's
  // own wiring of these is exercised in `app.check.ts`; these are the cases a page cannot
  // reach on demand — a reset that races an approval, or one called from code.
  const mem = new Map<string, string>()
  const store: recovery.Store = {
    getItem: (k) => mem.get(k) ?? null, setItem: (k, v) => { mem.set(k, v) }, removeItem: (k) => { mem.delete(k) },
  }
  const mine = (s: recovery.Store, user: string) => {
    const l = recovery.loadPending(s, user)
    return l.kind === 'mine' ? l.pending : null
  }
  const blocker = (a: Partial<Parameters<typeof recovery.resetBlocker>[0]>) =>
    recovery.resetBlocker({ outcome: null, pending: null, unreadable: false, approvalInFlight: false, ...a })
  const unresolved: OutcomeState[] = ['unknown', 'unconfirmed', 'checking', 'undetermined', 'unreadable', 'record_unreadable']
  expect('recovery: every unresolved state blocks a reset', unresolved.every((s) => blocker({ outcome: s }) !== ''))
  expect('recovery: settled or nothing open does not', blocker({ outcome: 'booked' }) === '' && blocker({}) === '')
  expect('recovery: an unreadable record blocks a reset', blocker({ unreadable: true }).includes("can't be read"))

  const first: recovery.PendingApproval = {
    session: 's-a', user: 'u-1', state: 'in_flight', detail: '', itineraryId: 'itn-1', turnId: '', totalUsd: 648.21, sentAt: 1,
  }
  expect('recovery: a record that storage keeps is reported written', recovery.writePending(store, first))
  const racing = blocker({ pending: mine(store, 'u-1'), approvalInFlight: true })
  const lagging = blocker({ pending: mine(store, 'u-1') })
  expect('recovery: a reset racing an approval in flight is refused', racing.startsWith('An approval is on its way'))
  expect('recovery: a reset reading a stored record before the render is refused', lagging.startsWith('Your last approval is unresolved'))

  const effects: string[] = []
  const fx: recovery.ResetEffects = {
    abort: () => { effects.push('abort') },
    forget: async (id) => { effects.push(`forget:${id}`) },
    rotate: () => { effects.push('rotate'); return 's-b' },
    clear: (id) => { effects.push(`clear:${id}`) },
  }
  const refused = await recovery.startOver('s-a', lagging, fx)
  expect('recovery: a refused reset aborts, deletes, rotates and clears nothing',
    refused === 'refused' && effects.length === 0, effects.join(','))
  const done = await recovery.startOver('s-a', '', fx)
  expect('recovery: an allowed reset runs abort, forget, rotate, clear, in that order',
    done === 'reset' && effects.join(',') === 'abort,forget:s-a,rotate,clear:s-b', effects.join(','))

  recovery.writePending(store, { ...first, turnId: 't-approve' })
  expect('recovery: the approving turn is kept in the record', mine(store, 'u-1')?.turnId === 't-approve')
  expect('recovery: another identity at this browser inherits nothing, and is not told it cannot read it',
    recovery.loadPending(store, 'u-2').kind === 'other')
  expect('recovery: releasing another conversation leaves this one',
    recovery.releasePending(store, 'u-1', 's-other') && mine(store, 'u-1')?.session === 's-a')
  const restored = (state: recovery.PendingApproval['state']) => recovery.restoredState({ ...mine(store, 'u-1')!, state })
  expect('recovery: a reload never restores a settled state',
    restored('in_flight') === 'unknown' && restored('unknown') === 'unknown' && restored('checking') === 'undetermined'
    && restored('undetermined') === 'undetermined' && restored('unreadable') === 'unreadable'
    && restored('unconfirmed') === 'unconfirmed' && restored('booked') === 'undetermined')
  expect('recovery: released for its own session', recovery.releasePending(store, 'u-1', 's-a') && mine(store, 'u-1') === null
    && recovery.loadPending(store, 'u-1').kind === 'none')

  const kinds = (raw: string) => { mem.set(recovery.RECOVERY_KEY, raw); return recovery.loadPending(store, 'u-1') }
  const reasons = [
    ['{not json', 'malformed'], ['', 'malformed'], ['null', 'malformed'], ['[]', 'malformed'], ['"text"', 'malformed'],
    [JSON.stringify({ session: 's-a', state: 'unknown' }), 'no_owner'],
    [JSON.stringify({ user: 'u-1', state: 'unknown' }), 'no_conversation'],
  ] as const
  expect('recovery: malformed, ownerless or conversation-less records are unreadable, not absent',
    reasons.every(([raw, why]) => { const l = kinds(raw); return l.kind === 'unreadable' && l.reason === why }),
    reasons.map(([raw]) => JSON.stringify(kinds(raw))).join(' '))
  expect('recovery: releasing leaves an unreadable record in place', (() => {
    mem.set(recovery.RECOVERY_KEY, '{not json')
    return recovery.releasePending(store, 'u-1', 's-a') && mem.get(recovery.RECOVERY_KEY) === '{not json'
  })())
  mem.clear()
  const refusing: recovery.Store = {
    getItem: () => { throw new Error('SecurityError') }, setItem: () => { throw new Error('SecurityError') },
    removeItem: () => { throw new Error('SecurityError') },
  }
  expect('recovery: storage that refuses reads reports the record unreadable',
    recovery.loadPending(refusing, 'u-1').kind === 'unreadable'
    && (recovery.loadPending(refusing, 'u-1') as { reason: string }).reason === 'read_failed')
  const full: recovery.Store = { ...store, setItem: () => { throw new DOMException('quota', 'QuotaExceededError') } }
  const dropping: recovery.Store = { ...store, setItem: () => undefined }
  expect('recovery: a write that throws (quota) is reported, never swallowed', !recovery.writePending(full, first)
    && mem.size === 0)
  expect('recovery: a write that storage silently drops fails its read-back', !recovery.writePending(dropping, first))
  expect('recovery: a write to refusing storage is reported', !recovery.writePending(refusing, first))

  // What a check may conclude. Every identity the approval is known by must be matched by
  // the answer; a field the answer does not carry is not a match.
  const sent: recovery.PendingApproval = {
    session: 's-a', user: 'u-1', state: 'unknown', detail: '', itineraryId: 'itn-1', turnId: 't-approve', totalUsd: 648.21, sentAt: 1,
  }
  const made = (approvedIn?: string, record = true): Booking => ({
    confirmed: true, booking_reference: 'AC-1', total_usd: 648.21,
    consent_record: record ? { ...({} as ConsentRecord), ...(approvedIn === undefined ? {} : { approved_turn_id: approvedIn }) } : null,
  })
  const seen = (fields: Partial<SessionState>): SessionState =>
    ({ session_id: 's-a', itinerary: null, activity: [], simulated: true, ...fields })
  const trip = (id: string | undefined, status: string) => {
    const it = { ...(t1 as unknown as Itinerary), status } as Itinerary
    if (id === undefined) delete (it as Partial<Itinerary>).itinerary_id
    else it.itinerary_id = id
    return it
  }
  const verdicts: Array<[string, SessionState, 'booked' | 'undetermined', recovery.PendingApproval?]> = [
    ['a draft trip', seen({ itinerary: trip('itn-1', 'draft') }), 'undetermined'],
    ['a booked trip with no receipt', seen({ itinerary: trip('itn-1', 'booked') }), 'undetermined'],
    ['another conversation', { ...seen({ itinerary: trip('itn-1', 'booked'), booking: made('t-approve') }), session_id: 's-z' }, 'undetermined'],
    ['a booking of another trip', seen({ itinerary: trip('itn-9', 'booked'), booking: made('t-approve') }), 'undetermined'],
    ['an answer with no itinerary, and a legacy booking without a consent record',
      seen({ itinerary: null, booking: made(undefined, false) }), 'undetermined'],
    ['an itinerary without its id', seen({ itinerary: trip(undefined, 'booked'), booking: made('t-approve') }), 'undetermined'],
    ['a booking approved in another turn', seen({ itinerary: trip('itn-1', 'booked'), booking: made('t-other') }), 'undetermined'],
    ['a receipt without its consent record', seen({ itinerary: trip('itn-1', 'booked'), booking: made(undefined, false) }), 'undetermined'],
    ['a consent record without the approving turn', seen({ itinerary: trip('itn-1', 'booked'), booking: made(undefined) }), 'undetermined'],
    ['an unconfirmed booking', seen({ itinerary: trip('itn-1', 'booked'), booking: { ...made('t-approve'), confirmed: false } }), 'undetermined'],
    ['the booking this approval produced', seen({ itinerary: trip('itn-1', 'booked'), booking: made('t-approve') }), 'booked'],
    ['the held itinerary booked, when the approving turn was never acknowledged',
      seen({ itinerary: trip('itn-1', 'booked'), booking: made('t-whatever') }), 'booked', { ...sent, turnId: '' }],
    ['a receipt in this conversation, for an approval known by neither its itinerary nor its turn',
      seen({ itinerary: trip('itn-1', 'booked'), booking: made('t-approve') }), 'undetermined', { ...sent, itineraryId: '', turnId: '' }],
  ]
  for (const [what, answer, expected, pendingOverride] of verdicts) {
    expect(`conclude: ${what} → ${expected}`, recovery.conclude(pendingOverride ?? sent, answer) === expected)
  }
  const approving = /\b(yes|approve|confirm|book it|book the trip|make the booking|go ahead)\b/i
  expect('intents: Prepare again asks for a new booking hold, distinct from every other control',
    new Set([CONFIRM_BOOKING, DECLINE_BOOKING, REQUEST_BOOKING, PREPARE_BOOKING]).size === 4
    && /\bprepare a new booking\b/i.test(PREPARE_BOOKING) && !approving.test(PREPARE_BOOKING))
}

// ---- manual payment follow-up --------------------------------------------------------
{
  const visa: PaymentRail = { provider: 'visa_sandbox', simulated: false }
  const simulated: PaymentRail = { provider: 'simulated', simulated: true }
  const refused = (code: string) => [{
    name: 'confirm_booking', capability: 'bookings', status: 'error', duration_ms: 1, arguments: {}, summary: '', error_code: code,
  }]
  const receipt = (status: string, simulatedPayment = false): Booking => ({
    confirmed: true, booking_reference: 'AC-CHECK1', payment: { provider: 'visa_sandbox', simulated: simulatedPayment, status },
  })

  expect('follow-up: a held payment with no booking recorded, from the confirm refusal',
    followUpFor({ rail: visa, calls: refused('booking_record_unknown') })?.kind === 'held')
  expect("follow-up: the rail's own check finding an earlier payment held, or unknown, is followed up too",
    followUpFor({ rail: visa, calls: refused('payment_already_authorized') })?.kind === 'held'
    && followUpFor({ rail: visa, calls: refused('payment_outcome_unknown') })?.kind === 'unresolved')
  expect('follow-up: only a payment record that holds nothing settles a follow-up; an absent one never does',
    settlesFollowUp({ state: 'declined' }) && settlesFollowUp({ state: 'reversed' })
    && !settlesFollowUp({ state: 'authorized' }) && !settlesFollowUp({ state: 'unknown' }) && !settlesFollowUp(null))
  expect('follow-up: an earlier authorized attempt is held',
    followUpFor({ rail: visa, calls: refused('payment_previous_attempt_authorized') })?.kind === 'held')
  for (const code of ['payment_previous_attempt_unresolved', 'payment_unknown', 'payment_lifecycle_unresolved', 'payment_record_unavailable']) {
    expect(`follow-up: ${code} reads as unresolved, never as nothing held`,
      followUpFor({ rail: visa, calls: refused(code) })?.kind === 'unresolved')
  }
  expect('follow-up: the simulated rail takes no money, so none is offered',
    followUpFor({ rail: simulated, calls: refused('booking_record_unknown') }) === null)
  expect('follow-up: a refusal that settles nothing about money offers none',
    followUpFor({ rail: visa, calls: refused('itinerary_changed') }) === null)
  expect('follow-up: a restored payment with no booking is followed up',
    followUpFor({ rail: simulated, payment: { state: 'authorized' } })?.kind === 'held'
    && followUpFor({ rail: simulated, payment: { state: 'unknown' } })?.kind === 'unresolved'
    && followUpFor({ rail: simulated, payment: { state: 'declined' } }) === null)
  expect('follow-up: a receipt whose payment record says it was reversed is not held',
    followUpFor({ rail: visa, booking: receipt('reversed') })?.kind === 'not_held')
  expect('follow-up: a receipt whose payment record cannot be read is unresolved',
    followUpFor({ rail: visa, booking: receipt('unverified') })?.kind === 'unresolved')
  expect('follow-up: a receipt still held, or simulated, needs none',
    followUpFor({ rail: visa, booking: receipt('authorized') }) === null
    && followUpFor({ rail: visa, booking: receipt('simulated', true) }) === null)

  // Which evidence decides, by when the page learned it (the 22:34Z review's F5/F6).
  const held = (seenAt: number, reference = 'itin-a') => ({ state: 'authorized', exposure: 'HELD', reference, seenAt })
  const read = (itineraryId: string, fields: Partial<SessionState> = {}) => ({ itinerary: { itinerary_id: itineraryId }, ...fields })
  expect('merge: a read that carries no payment record keeps the one known — absence settles nothing',
    mergePayment(held(1), read('itin-a'), 2)?.state === 'authorized'
    && mergePayment({ state: 'unknown', reference: 'itin-a', seenAt: 1 }, read('itin-a'), 2)?.state === 'unknown')
  expect('merge: a newer record of the same purchase replaces it, a decline included',
    mergePayment(held(1), read('itin-a', { payment: { state: 'declined', exposure: 'NONE' } }), 2)?.state === 'declined')
  expect('merge: a record read before the one known is not newer evidence',
    mergePayment(held(5), read('itin-a', { payment: { state: 'declined' } }), 4)?.state === 'authorized')
  expect("merge: another itinerary's record never takes the place of a payment still open",
    mergePayment(held(1), read('itin-b', { payment: { state: 'declined' } }), 2)?.reference === 'itin-a')
  expect('merge: only a receipt for the same purchase ends it, and a record names its own itinerary',
    mergePayment(held(1), read('itin-a', { booking: receipt('authorized') }), 2) === null
    && mergePayment(held(1), read('itin-b', { booking: receipt('authorized') }), 2)?.reference === 'itin-a'
    && mergePayment(null, read('itin-c', { payment: { state: 'authorized' } }), 3)?.reference === 'itin-c')
  expect("precedence: a turn's refusal outranks a record read before the turn",
    followUpFor({ rail: visa, calls: refused('booking_record_unknown'), callsAt: 3, purchase: 'itin-a',
      payment: { state: 'declined', reference: 'itin-a', seenAt: 2 } })?.kind === 'held')
  expect('precedence: a record of the same purchase read after the turn supersedes its refusal, settling it',
    followUpFor({ rail: visa, calls: refused('booking_record_unknown'), callsAt: 3, purchase: 'itin-a',
      payment: { state: 'declined', reference: 'itin-a', seenAt: 4 } }) === null
    && followUpFor({ rail: visa, calls: refused('payment_outcome_unknown'), callsAt: 3, purchase: 'itin-a',
      payment: held(4) })?.kind === 'held')
  expect("precedence: another itinerary's record never settles this purchase's refusal",
    followUpFor({ rail: visa, calls: refused('booking_record_unknown'), callsAt: 3, purchase: 'itin-a',
      payment: { state: 'declined', reference: 'itin-b', seenAt: 4 } })?.kind === 'held')
  expect("precedence: a payment still open for another itinerary is never displaced by this one's receipt",
    followUpFor({ rail: visa, purchase: 'itin-b', booking: receipt('authorized'), payment: held(1) })?.purchase === 'itin-a')
  // The 00:29Z review: precedence spans receipts too. A record of this purchase read after its
  // receipt was learned, with no receipt of its own, is newer evidence of the same money.
  expect('precedence: a record of the same purchase read after its receipt outranks it, held or unresolved',
    followUpFor({ rail: visa, purchase: 'itin-a', booking: receipt('authorized'), receiptAt: 2, payment: held(3) })?.kind === 'held'
    && followUpFor({ rail: visa, purchase: 'itin-a', booking: receipt('authorized'), receiptAt: 2,
      payment: { state: 'unknown', exposure: 'POSSIBLE', reference: 'itin-a', seenAt: 3 } })?.kind === 'unresolved')
  expect('precedence: a record read before the receipt does not',
    followUpFor({ rail: visa, purchase: 'itin-a', booking: receipt('authorized'), receiptAt: 3, payment: held(2) }) === null)
  expect('pause: a held or unresolved payment pauses the conversation; a receipt not held does not',
    pauses({ kind: 'held', source: 'x' }) && pauses({ kind: 'unresolved', source: 'x' })
    && !pauses({ kind: 'not_held', source: 'x' }) && !pauses(null))

  // The owed report: offered on the server's word, read after the last attempt (F2, F3).
  const owed = (seenAt: number) => reportOf({ state: 'declined', report: 'pending', reports_owed: 1, seenAt })
  const heldFollowUp = { kind: 'held' as const, source: 'payment:authorized' }
  expect('report: an owed report is offered after a decline or an ordinary receipt, whatever the money did',
    offersReport(null, owed(1), 0)
    && offersReport(null, reportOf({ provider: 'visa_sandbox', simulated: false, status: 'authorized', report: 'pending', seenAt: 1 }), 0))
  expect('report: after an attempt, only a record read later says it may be offered again',
    !offersReport(null, owed(3), 4) && offersReport(null, owed(5), 4))
  expect('report: a held payment whose record says nothing of its report offers it once, the server deciding',
    offersReport(heldFollowUp, reportOf({ state: 'authorized' }), 0) && !offersReport(heldFollowUp, reportOf({ state: 'authorized' }), 1))
  for (const status of ['uncertain', 'in_progress', 'blocked', 'reported', 'none']) {
    expect(`report: a report the record says is ${status} is not offered`,
      !offersReport(heldFollowUp, reportOf({ state: 'authorized', report: status, seenAt: 2 }), 0))
  }
  expect('report: an uncertain, in-progress or blocked report is shown on its own; a settled one is not',
    showsReport(reportOf({ state: 'authorized', report: 'uncertain' }), 0)
    && showsReport(reportOf({ state: 'declined', report: 'blocked', report_reason: 'report_inputs_missing' }), 0)
    && !showsReport(reportOf({ state: 'authorized', report: 'reported' }), 0)
    && showsReport(reportOf({ state: 'authorized' }), 3) && !showsReport(reportOf({ state: 'authorized', report: 'none' }), 3))
  expect('report: a reversal Visa has not been told about is named apart, never offered as an outcome report',
    reportOf({ state: 'reversed', report: 'reported', reversal_report: 'not_implemented' })?.reversal === true
    && !offersReport(null, reportOf({ state: 'reversed', report: 'reported', reversal_report: 'not_implemented' }), 0))
  // The 00:29Z review's bounded history: twelve attempts, the list holding nine settled ones and
  // the current one. The counts cover every attempt, so the uncertain one the list left out is
  // still there beside the report that can be sent.
  const bounded = reportOf({
    provider: 'visa_sandbox', simulated: false, status: 'authorized', report: 'pending', seenAt: 1,
    reports: [...Array.from({ length: 9 }, (_, i) => ({ attempt: i + 1, current: false, status: 'reported' })),
      { attempt: 12, current: true, status: 'pending' }],
    reports_owed: 1, reports_uncertain: 1, reports_in_progress: 0, reports_blocked: 0, reports_total: 12, reports_omitted: 2,
  })
  expect('report: an uncertain report the bounded list left out is counted beside the one owed, which is still offered',
    bounded?.uncertain === 1 && bounded.owed === 1 && bounded.status === 'pending' && offersReport(null, bounded, 0))
  expect('report: without counts the listed entries are counted, and a count is never below what is listed',
    reportOf({ state: 'declined', report: 'pending', reports: [
      { attempt: 1, current: false, status: 'uncertain' }, { attempt: 2, current: true, status: 'pending' }] })?.uncertain === 1
    && reportOf({ state: 'declined', report: 'pending', reports_uncertain: 0,
      reports: [{ attempt: 1, current: false, status: 'uncertain' }] })?.uncertain === 1
    && reportOf({ state: 'declined', report: 'blocked', reports_blocked: 2, reports_in_progress: 1 })?.blocked === 2)

  const labels = Object.values(ACTION_LABEL).join(' ') + ' ' + CHECK_LABEL
  expect('follow-up: no control offers to confirm, approve, book or pay', !/\b(confirm|approve|pay|book)\b/i.test(labels))

  const recovered = recoverAnswer(200, { recovered: true, state: 'committed', booking: { booking_reference: 'AC-CHECK1' } })
  expect('recover: a recorded booking is named and settles the action',
    recovered.done && recovered.text.includes('AC-CHECK1') && recovered.text.includes('Nothing was charged again'))
  const stillDown = recoverAnswer(409, { recovered: false, state: 'unknown', reason: 'booking_store_unavailable' })
  expect('recover: a store still failing keeps the payment held and may be asked again',
    !stillDown.done && stillDown.text.includes('stays held'))
  const unknownPayment = recoverAnswer(409, { recovered: false, state: 'unknown', exposure: 'POSSIBLE' })
  expect('recover: an unresolved payment writes nothing and keeps "funds may be held"',
    !unknownPayment.done && unknownPayment.text.includes('Funds may be held') && unknownPayment.text.includes("don't approve again"))
  expect('recover: a booking on file whose payment was reversed says no money is held',
    recoverAnswer(409, { state: 'payment_reversed' }).text.includes('reversed, so no money is held'))
  expect("recover: someone else's purchase is refused by name, writing nothing",
    recoverAnswer(409, { recovered: false, state: 'refused', code: 'itinerary_not_found' }).text.startsWith('Refused (itinerary not found)'))

  const sentOnce = reportAnswer(200, { delivered: true, report: 'reported', attempt: 1, remaining: 0 })
  expect('report: a delivered report is named and settles the action', sentOnce.done && sentOnce.text.includes('attempt 1'))
  expect('report: another owed report keeps the action offered',
    !reportAnswer(200, { delivered: true, attempt: 1, remaining: 1 }).done)
  const uncertain = reportAnswer(409, { delivered: false, reason: 'report_may_have_been_sent' })
  expect('report: a report that may have left is never offered again', uncertain.done && uncertain.text.includes('never sent again'))
  expect('report: a report another delivery holds may be asked about again',
    !reportAnswer(409, { delivered: false, reason: 'report_in_progress' }).done)
  expect('report: an unpinned schema sends nothing and says the report stays owed',
    reportAnswer(409, { delivered: false, reason: 'payment_contract_not_pinned' }).text.includes('stays owed'))
  // The route's own post-attempt envelope carries no reason: it is read by its report state.
  for (const report of ['report_unknown', 'report_tool_error', 'something_new']) {
    const said = reportAnswer(409, { delivered: false, report, attempt: 1, remaining: 0 })
    expect(`report: ${report} with no reason is told as possibly delivered, never as unsent`,
      /may have/.test(said.text) && !/not sent|nothing new was sent|nothing was sent/i.test(said.text) && said.done)
  }
  const givenBack = reportAnswer(409, { delivered: false, report: 'not_reported', attempt: 1, remaining: 0 })
  expect('report: a report given back as never sent is told so, and is still owed',
    givenBack.text.includes('never left') && givenBack.text.includes('still owed'))
  expect('report: a lost or unreadable answer is never told as "nothing was sent"',
    !/nothing (new )?was sent/i.test(reportUnanswered({ status: 0, code: 'unreachable' }))
    && !/nothing (new )?was sent/i.test(reportUnanswered({ status: 502, code: '' }))
    && /not known/.test(reportUnanswered({ status: 0, code: 'unreachable' })))
  expect('report: a request refused before the route ran sent nothing, and says so',
    reportUnanswered({ status: 401, code: 'auth_required' }).includes('nothing was sent')
    && reportUnanswered({ status: 422, code: '' }).includes('nothing was sent'))
  expect('recover: a lost answer says whether the booking was recorded is not known, and that recording never pays',
    recoverUnanswered({ status: 0, code: 'unreachable' }).includes('not known')
    && recoverUnanswered({ status: 0, code: 'unreachable' }).includes('never pays'))

  expect('cancel: the fail-closed intake says why by name and cancels nothing',
    cancelAnswer(409, { accepted: false, code: 'assurance_ceremony_not_configured' }).text.includes('cannot be verified')
    && cancelAnswer(409, { accepted: false, code: 'assurance_ceremony_not_configured' }).text.endsWith('Nothing was cancelled.'))
  expect('cancel: an unknown cancellation outcome is not called a cancellation',
    !cancelAnswer(200, { accepted: true, instruction: { state: 'cancel_unknown' } }).text.includes('was cancelled'))
}

// ---- the header's payment chip -----------------------------------------------------------
{
  const disclaimer = 'Sandbox. Inventory, prices and bookings are generated — no supplier is contacted.'
  const header = markup(createElement(Header, {
    config: { ...config, simulated: true, disclaimer }, auth: null, locked: false, busy: false,
    consoleOpen: false, resetBlocked: '', onToggleConsole: () => {}, onSignIn: () => {}, onSignOut: () => {},
    onDetails: () => {}, onReset: () => {},
  }))
  expect('header: no real money is named as a mode, "Test payments", not as a warning',
    header.includes('Test payments') && header.includes('pill-test') && !header.includes('pill-sandbox'))
  expect('header: the chip still carries the full disclaimer, focusable and described by it',
    header.includes(disclaimer.slice(0, 40)) && header.includes('aria-describedby="test-payments-tip"')
    && header.includes('id="test-payments-tip"'))
}

if (failures.length) {
  for (const f of failures) console.error(`FAIL ${f}`)
  console.error(`console check: ${passed} passed, ${failures.length} failed`)
  process.exit(1)
}
console.log(`console check: ${passed} passed`)
