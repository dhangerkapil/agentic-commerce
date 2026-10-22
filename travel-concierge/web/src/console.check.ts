/*
 * What the agent console and the evidence export make of a turn's events, checked against
 * inline fixtures with no browser and no server. Run by `npm run check`; nothing in the app
 * imports this file, so it never reaches the bundle.
 */

import { createElement, type ReactElement } from 'react'
// @ts-ignore -- the browser build of the server renderer ships no types of its own. It is used
// because the Node build needs `require`, which an ESM bundle does not have.
import * as server from 'react-dom/server.browser'
import type { ActivityEvent, Booking, Config, ConsentRecord, Message, PendingConfirmation, TurnResult } from './types'
import type { CheckRow, GuardRow, Row, Step } from './turn'
import { blockCounts, buildTimeline, nowLabel, outcomeLine, readOutcome, stoppedByDecision, summarise } from './turn'
import { bookingEvidence } from './evidence'
import { AgentConsole } from './components/AgentConsole'
import { Conversation } from './components/Conversation'
import { BookingConfirmed, ConfirmationGate, MandateBanner, holdDeadline } from './components/Transaction'
import { OutcomeCard, OutcomeUnknown } from './components/Recovery'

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

  const unknown = "We couldn't confirm whether the booking went through. Don't confirm again — check its status first."
  const block = markup(createElement(OutcomeUnknown, { state: 'unconfirmed', detail: '', onCheck: noop, onDismiss: noop }))
  const card = markup(createElement(OutcomeCard, { state: 'unconfirmed', onCheck: noop }))
  const buttons = (h: string) => [...h.matchAll(/<button[^>]*>(.*?)<\/button>/g)].map((m) => m[1].replace(/<[^>]+>/g, '').trim())
  expect('render: an unknown outcome asks for a status check, never a retry or a confirm',
    block.includes(unknown) && card.includes(unknown)
    && buttons(block).join('|') === 'Check status' && buttons(card).join('|') === 'Check status',
    `${buttons(block).join('|')} / ${buttons(card).join('|')}`)
}

if (failures.length) {
  for (const f of failures) console.error(`FAIL ${f}`)
  console.error(`console check: ${passed} passed, ${failures.length} failed`)
  process.exit(1)
}
console.log(`console check: ${passed} passed`)
