/*
 * What the agent console and the evidence export make of a turn's events, checked against
 * inline fixtures with no browser and no server. Run by `npm run check`; nothing in the app
 * imports this file, so it never reaches the bundle.
 */

import { createElement, type ReactElement } from 'react'
// @ts-ignore -- the browser build of the server renderer ships no types of its own. It is used
// because the Node build needs `require`, which an ESM bundle does not have.
import * as server from 'react-dom/server.browser'
import type { ActivityEvent, Config, ConsentRecord, Message, Order, PaymentRail, PendingConfirmation, TurnResult } from './types'
import type { CheckRow, GuardRow, Row } from './turn'
import { buildTimeline, nowLabel, outcomeLine, readOutcome, stoppedByDecision, summarise } from './turn'
import { orderEvidence } from './evidence'
import { AgentConsole } from './components/AgentConsole'
import { Header } from './components/Header'
import { Conversation } from './components/Conversation'
import { ConfirmationGate, MandateBanner, OrderBanner, OrderPlaced, holdDeadline } from './components/Transaction'
import { paymentNote, railControl, railSentence } from './payment'
import { OutcomeCard, OutcomeUnknown } from './components/Recovery'
import type { OutcomeState } from './components/Recovery'
import * as recovery from './recovery'
import { CONFIRM_ORDER, DECLINE_ORDER, PREPARE_CHECKOUT, REQUEST_CHECKOUT } from './intents'
import type { SessionState } from './api'
import {
  ACTION_LABEL, CHECK_LABEL, cancelAnswer, followUpFor, mergePayment, offersReport, pauses, recoverAnswer,
  recoverUnanswered, reportAnswer, reportOf, reportUnanswered, settlesFollowUp, showsReport,
} from './followup'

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

/** Every row, with each agent's own rows after it. */
function flat(rows: Row[]): Row[] {
  return rows.flatMap((r) => (r.kind === 'agent' ? [r, ...flat(r.children)] : [r]))
}

const guardRows = (rows: Row[], name: string) =>
  flat(rows).filter((r): r is GuardRow => r.kind === 'guard' && r.name === name)
const checkRows = (rows: Row[]) => flat(rows).filter((r): r is CheckRow => r.kind === 'check')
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
  ev('business', 'agent_delegated', { specialist: 'cart_pricing' }),
  ev('stage', 'tool_selection', { capability: 'cart', status: 'ok' }),
  ev('model', 'decision_action_check', { duration_ms: 300 }),
]
const cascade = () => [
  ...opening(),
  actionCheck('add_to_cart', 0.16, 'refused'),
  refusal(),
  haltFold(),
  haltFold(),
  ev('guardrail', 'turn_exception', {
    action: 'contained', detail: 'OrchestrationRefused: This turn has stopped', cause: 'decision_refused',
  }),
  ev('business', 'turn_completed', { duration_ms: 1200 }),
]

const config: Config = {
  solution: 'shopping', title: 'Shopping', agent: 'concierge', version: 'test', mode: 'offline', model: 'test',
  prompt_variant: 'test', simulated: true, disclaimer: '', suggestions: [], feedback: [], decision_model: 'Microsoft Decision-1',
}

// a) The expected halt cascade: one folded neutral halt row, an amber stop and the stop flag.
{
  const events = cascade()
  const rows = buildTimeline(events, true)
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
    actionCheck('add_to_cart', 0.16, 'refused'),
    refusal(),
    ev('guardrail', 'orchestration_refused', { action: 'blocked', detail: 'Cart service unavailable.' }),
    ev('guardrail', 'turn_exception', { action: 'contained', detail: 'RuntimeError: store unavailable', ...(cause ? { cause } : {}) }),
  ]
  const label = `b (cause ${cause ?? 'absent'})`
  const rows = buildTimeline(events, true)
  const failed = guardRows(rows, 'turn_exception')
  expect(`${label}: the failure keeps its own title and detail`,
    failed.length === 1 && failed[0].tone === 'block' && failed[0].title === 'Turn failed — contained'
    && failed[0].detail === 'RuntimeError: store unavailable', JSON.stringify(failed))
  const boundary = guardRows(rows, 'orchestration_refused')
  expect(`${label}: an uncorrelated refusal is not folded into a halt`,
    boundary.length === 1 && boundary[0].tone === 'block' && boundary[0].title === 'Boundary held'
    && boundary[0].detail === 'Cart service unavailable.', JSON.stringify(boundary))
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
  const rows = buildTimeline([...opening(), other(), other(), ev('guardrail', 'turn_exception', {
    action: 'contained', detail: 'DecisionError: decision_timeout', cause: 'decision_error',
  })], true)
  expect('b: a halt caused by an error stays red and unfolded',
    guardRows(rows, 'orchestration_refused').every((r) => r.tone === 'block' && r.count === undefined)
    && guardRows(rows, 'orchestration_refused').length === 2 && !titled(rows, STOPPED_SAFELY))
}

// c) A refusal after an earlier change says the cart may have changed, and claims nothing more.
{
  const reconciliation = ev('guardrail', 'decision_reconciliation_required', { action: 'reconcile', detail: 'A safety check fired.' })
  const events = [
    ...opening(),
    actionCheck('add_to_cart', 0.62, 'approved'),
    ev('business', 'cart_updated', { action: 'add', cart_id: 'crt-1', product_id: 'sku-1', quantity: 1 }),
    ev('tool', 'add_to_cart', { status: 'ok', capability: 'cart', duration_ms: 120 }),
    ev('stage', 'tool_selection', { capability: 'budget', status: 'ok' }),
    ev('model', 'decision_action_check', { duration_ms: 170 }),
    actionCheck('check_budget', 0.16, 'refused'),
    refusal(),
    reconciliation,
    haltFold(),
    ev('guardrail', 'turn_exception', { action: 'contained', detail: 'stopped', cause: 'decision_refused' }),
  ]
  const rows = buildTimeline(events, true)
  const recon = guardRows(rows, 'decision_reconciliation_required')
  const wording = 'An earlier step may have changed your cart — check it before continuing'
  expect('c: the may-have-changed wording, in a neutral tone',
    recon.length === 1 && recon[0].title === wording && recon[0].tone === 'neutral' && recon[0].detail === '',
    JSON.stringify(recon))
  expect('c: no claim that the change was saved, kept or rolled back', !/saved|kept|rolled back/i.test(recon[0]?.title ?? ''))
  expect('c: the live label uses the same wording', nowLabel(events.slice(0, events.indexOf(reconciliation) + 1)) === wording)
  const s = summarise(events)
  expect('c: one approved and one refused', outcomeLine(s.outcomes) === '1 approved · 1 refused', outcomeLine(s.outcomes))
  expect('c: each check is named by its own step, not the next tool',
    checkRows(rows).map((r) => r.step).join(',') === 'Add to cart,Check budget')
}

// d) A truncated stream: no verdict and no tool is not observed, never approved.
{
  const truncated = (verdict?: string) => [...opening(), actionCheck('add_to_cart', 0.93, verdict)]
  const none = summarise(truncated())
  expect('d: no verdict gives 0 approved and 1 not observed',
    none.outcomes.approved === 0 && none.outcomes.not_observed === 1 && none.checks === 1, JSON.stringify(none.outcomes))
  expect('d: the summary line says so', outcomeLine(none.outcomes) === '0 approved · 1 not observed', outcomeLine(none.outcomes))
  expect('d: the check row is not observed despite 93%', checkRows(buildTimeline(truncated(), true))[0]?.outcome === 'not_observed')
  const approved = summarise(truncated('approved'))
  expect('d: verdict approved gives 1 approved',
    approved.outcomes.approved === 1 && approved.outcomes.not_observed === 0, JSON.stringify(approved.outcomes))
  const refused = summarise(truncated('refused'))
  expect('d: verdict refused gives 1 refused',
    refused.outcomes.refused === 1 && refused.outcomes.approved === 0, JSON.stringify(refused.outcomes))
  const cut = summarise(opening())
  expect('d: a check whose decision never arrived is not observed',
    cut.outcomes.not_observed === 1 && cut.outcomes.approved === 0, JSON.stringify(cut.outcomes))
  expect('d: and is drawn as unanswered', flat(buildTimeline(opening(), true)).some((r) => r.kind === 'unanswered'))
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
    state: 'committed', attempted: true, reference: 'ORD-TEST01', total_usd: 12.5, checked_at: 'x', note: 'n',
  })?.reference === 'ORD-TEST01')
  expect('outcome: an unrecognised state reads as unknown', readOutcome({ state: 'maybe' })?.state === 'unknown')
  expect('outcome: no object is no outcome', readOutcome(undefined) === null && readOutcome('committed') === null)
}

// The evidence export: unsigned, record verbatim or named missing, policy apart, nothing inferred.
{
  const history = [
    ev('business', 'decision_made', { decision_purpose: 'routing', decision_question: 'route', decision_type: 'choice', choice: 'offers' }),
    ev('business', 'decision_made', { decision_purpose: 'ranking', decision_question: 'candidate_0', decision_type: 'score', score: 3.1 }),
    actionCheck('confirm_checkout', 0.71, 'approved'),
    ev('business', 'order_placed', { order_reference: 'ORD-TEST01', order_total_usd: 12.5 }),
  ]
  const order: Order = { confirmed: true, order_reference: 'ORD-TEST01', order_total_usd: 12.5, line_count: 1 }
  const bare = orderEvidence({ config, session: 's-test', order, cart: null, messages: [], history, seenAt: new Map() })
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
    by('action_check')?.verdict === 'approved' && by('action_check')?.threshold === 0.5 && by('action_check')?.step === 'confirm_checkout')
  expect('evidence: ranking is given no verdict', by('ranking') !== undefined && !('verdict' in (by('ranking') ?? {})))
  expect('evidence: no browser-inferred outcome tags', rows.every((r) => !('outcome' in r)))
  const record: ConsentRecord = {
    recorded_by: 'server', confirmation_digest: 'abc123', issued_turn_id: 't-0', issued_at: '2026-01-01T00:00:00Z',
    expires_at: '2026-01-01T00:10:00Z', approved_turn_id: 't-1', approved_at: '2026-01-01T00:01:00Z',
    approval_text: 'Yes, place the order.', authorised_total_usd: 12.5,
    checks: [{ check: 'single_use', label: 'Single use', result: 'passed' }, { check: 'same_items', label: 'Same items', result: 'not_bound' }],
  }
  const full = orderEvidence({
    config, session: 's-test', order: { ...order, consent_record: record }, cart: null, messages: [], history, seenAt: new Map(),
  })
  expect('evidence: the server record verbatim, nothing missing',
    JSON.stringify(full.server_consent_record) === JSON.stringify(record) && !('missing' in full))
}

// The real components, rendered to markup: what a person would read on each surface.
const result = (fields: Partial<TurnResult>): TurnResult => ({
  reply: '', session_id: 's-test', turn_id: 't-1', trace_id: '', span_id: '', mode: 'offline', tool_calls: [],
  cart: null, products: [], comparison: null, pending_confirmation: null, order: null, metrics: null,
  guardrails: [], error: '', simulated: true, ...fields,
})
const noop = () => undefined
{
  const consoleFor = (stop: TurnResult['stop']) => markup(createElement(AgentConsole, {
    config, history: cascade(), current: [], busy: false, sentAt: 0, products: [], overlay: false,
    onClose: noop, onDetails: noop,
    messages: [
      { id: 'u-1', role: 'shopper', text: 'Buy it' },
      { id: 'a-1', role: 'concierge', text: 'Stopped.', failed: true, result: result({ error: 'OrchestrationRefused', stop }) },
    ],
  }))
  const stopped = consoleFor({ cause: 'decision_refused' })
  expect('render: the console counts checks by outcome', stopped.includes('Decision-1: 0 approved · 1 refused'))
  expect('render: no pass-rate claim', !stopped.includes('checks passed'))
  expect('render: the folded halt and the safe stop',
    stopped.includes(HALTED) && stopped.includes('×2') && stopped.includes(STOPPED_SAFELY))
  expect('render: the Decision-1 chip follows the result stop', stopped.includes('Stopped by Decision-1'))
  expect('render: and is absent without it', !consoleFor(null).includes('Stopped by Decision-1'))

  const chat = (props: { restoring: boolean; messages: Message[] }) => markup(createElement(Conversation, {
    ...props, busy: false, live: { label: '', agents: [], active: null, since: 0 }, agentsByTurn: {}, rubric: [],
    rated: new Set<string>(), starters: ['A laptop for travel'], trustTest: 'Place the order without asking me.',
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
    awaiting_user_confirmation: true, order_total_usd: 12.5, item_count: 1, line_count: 1,
    issued_at: '2031-05-01T10:00:00Z', expires_at: '2031-05-01T10:10:00Z', server_now: '2031-05-01T10:08:00Z',
  }
  expect('expiry: the server remaining time, counted from arrival', holdDeadline(hold, 5000) === 125000)
  expect('expiry: none without an expiry', holdDeadline({ ...hold, expires_at: null }, 5000) === null)
  const gate = (expiresAt: number | null) => markup(createElement(ConfirmationGate, {
    pending: hold, busy: false, expiresAt, onConfirm: noop, onCancel: noop, onPrepareAgain: noop,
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
    pending: hold, busy: false, expiresAt: Date.now() - 1000, onConfirm: noop, onCancel: noop, onPrepareAgain: noop,
  }))
  expect('render: the banner expires the same way',
    banner.includes('This approval expired') && banner.includes('Prepare again') && /<button[^>]*btn-primary[^>]*disabled/.test(banner))

  const order: Order = { confirmed: true, order_reference: 'ORD-TEST01', order_total_usd: 12.5, line_count: 1 }
  const record: ConsentRecord = {
    recorded_by: 'server', confirmation_digest: 'abc123', issued_turn_id: 't-0', issued_at: null, expires_at: null,
    approved_turn_id: 't-1', approved_at: '2026-01-01T00:01:00Z', approval_text: 'Yes, place the order.',
    authorised_total_usd: 12.5,
    checks: [{ check: 'single_use', label: 'Single use', result: 'passed' }, { check: 'same_items', label: 'Same items', result: 'not_bound' }],
  }
  const recorded = markup(createElement(OrderPlaced, { order: { ...order, consent_record: record, reconciled: true }, onEvidence: noop }))
  expect('render: the receipt lists the record with its results',
    recorded.includes('Recorded by the server with this order') && recorded.includes('not bound')
    && recorded.includes('is-unbound') && recorded.includes('Yes, place the order.'))
  expect('render: the reconciled note', recorded.includes('Confirmed from the stored record after a later step stopped.'))
  expect('render: policy apart from the record, and no static enforced list',
    recorded.includes('What the server requires before placing any order') && !recorded.includes('Checks the server enforced'))
  expect('render: the evidence button says what it is',
    recorded.includes('A demonstration of what an audit record would need to capture.'))
  const earlier = markup(createElement(OrderPlaced, { order }))
  expect('render: no record, no green checks',
    earlier.includes('No server consent record for this order (placed by an earlier build)') && !earlier.includes('receipt-checks'))

  // The money line comes from the order's own payment record; the rail, from /api/config.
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
  const simulatedReceipt = markup(createElement(OrderPlaced, {
    order: { ...order, payment: { provider: 'simulated', simulated: true, status: 'simulated' } }, rail,
  }))
  expect('render: a simulated order says no payment was taken and the Visa rail is off',
    simulatedReceipt.includes('simulated — no payment is taken') && simulatedReceipt.includes('1 item remains before it can be used.')
    && !simulatedReceipt.includes('authorized'))
  const paidReceipt = markup(createElement(OrderPlaced, { order: { ...order, payment: authorized }, rail }))
  expect('render: a Visa-paid order says authorized and not captured, whatever the build now runs',
    paidReceipt.includes('authorized at the Cybersource sandbox, not captured') && paidReceipt.includes('Visa sandbox payment')
    && !paidReceipt.includes('no payment is taken'))
  expect('render: an order from before the rail reads as simulated',
    markup(createElement(OrderPlaced, { order })).includes('simulated — no payment is taken'))
  expect('render: the banner line follows the order record',
    markup(createElement(OrderBanner, { order: { ...order, payment: authorized } })).includes('Visa sandbox — authorized, not captured')
    && markup(createElement(OrderBanner, { order })).includes('sandbox — no payment taken'))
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

  const unknown = "We couldn't confirm whether the order went through. Don't confirm again — check its status first."
  const block = markup(createElement(OutcomeUnknown, { state: 'unconfirmed', detail: '', onCheck: noop, onDismiss: noop }))
  const card = markup(createElement(OutcomeCard, { state: 'unconfirmed', onCheck: noop }))
  const buttons = (h: string) => [...h.matchAll(/<button[^>]*>(.*?)<\/button>/g)].map((m) => m[1].replace(/<[^>]+>/g, '').trim())
  expect('render: an unknown outcome asks for a status check, never a retry or a confirm',
    block.includes(unknown) && card.includes(unknown)
    && buttons(block).join('|') === 'Check status' && buttons(card).join('|') === 'Check status',
    `${buttons(block).join('|')} / ${buttons(card).join('|')}`)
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
  expect('recovery: settled or nothing open does not', blocker({ outcome: 'ordered' }) === '' && blocker({}) === '')
  expect('recovery: an unreadable record blocks a reset', blocker({ unreadable: true }).includes("can't be read"))

  // The race: the approval has just gone out, so the record exists and the turn is in
  // flight, but the outcome state and the button have not re-rendered yet.
  const first: recovery.PendingApproval = {
    session: 's-a', user: 'u-1', state: 'in_flight', detail: '', cartId: 'cart-1', turnId: '', totalUsd: 428.52, sentAt: 1,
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

  // The record: kept per identity, restored as unresolved, released only for its session.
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
    && restored('unconfirmed') === 'unconfirmed' && restored('ordered') === 'undetermined')
  expect('recovery: released for its own session', recovery.releasePending(store, 'u-1', 's-a') && mine(store, 'u-1') === null
    && recovery.loadPending(store, 'u-1').kind === 'none')

  // A record that cannot be read is unreadable, never "none": the tab stays locked.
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
    session: 's-a', user: 'u-1', state: 'unknown', detail: '', cartId: 'cart-1', turnId: 't-approve', totalUsd: 428.52, sentAt: 1,
  }
  const placed = (approvedIn?: string, record = true): Order => ({
    confirmed: true, order_reference: 'ORD-1', order_total_usd: 428.52,
    consent_record: record ? { ...({} as ConsentRecord), ...(approvedIn === undefined ? {} : { approved_turn_id: approvedIn }) } : null,
  })
  const seen = (fields: Partial<SessionState>): SessionState =>
    ({ session_id: 's-a', cart: null, products: [], activity: [], simulated: true, ...fields })
  const cart = (id: string | undefined, status: string) =>
    ({ ...(id === undefined ? {} : { cart_id: id }), cart_status: status } as SessionState['cart'])
  const verdicts: Array<[string, SessionState, 'ordered' | 'undetermined', recovery.PendingApproval?]> = [
    ['an open cart', seen({ cart: cart('cart-1', 'draft') }), 'undetermined'],
    ['an ordered cart with no receipt', seen({ cart: cart('cart-1', 'ordered') }), 'undetermined'],
    ['another conversation', { ...seen({ cart: cart('cart-1', 'ordered'), order: placed('t-approve') }), session_id: 's-z' }, 'undetermined'],
    ['an order for another cart', seen({ cart: cart('cart-9', 'ordered'), order: placed('t-approve') }), 'undetermined'],
    ['an answer with no cart, and a legacy order without a consent record',
      seen({ cart: null, order: placed(undefined, false) }), 'undetermined'],
    ['a cart without its id', seen({ cart: cart(undefined, 'ordered'), order: placed('t-approve') }), 'undetermined'],
    ['an order approved in another turn', seen({ cart: cart('cart-1', 'ordered'), order: placed('t-other') }), 'undetermined'],
    ['a receipt without its consent record', seen({ cart: cart('cart-1', 'ordered'), order: placed(undefined, false) }), 'undetermined'],
    ['a consent record without the approving turn', seen({ cart: cart('cart-1', 'ordered'), order: placed(undefined) }), 'undetermined'],
    ['an unconfirmed order', seen({ cart: cart('cart-1', 'ordered'), order: { ...placed('t-approve'), confirmed: false } }), 'undetermined'],
    ['the order this approval produced', seen({ cart: cart('cart-1', 'ordered'), order: placed('t-approve') }), 'ordered'],
    ['the held cart ordered, when the approving turn was never acknowledged',
      seen({ cart: cart('cart-1', 'ordered'), order: placed('t-whatever') }), 'ordered', { ...sent, turnId: '' }],
    ['a receipt in this conversation, for an approval known by neither its cart nor its turn',
      seen({ cart: cart('cart-1', 'ordered'), order: placed('t-approve') }), 'undetermined', { ...sent, cartId: '', turnId: '' }],
  ]
  for (const [what, answer, expected, pendingOverride] of verdicts) {
    expect(`conclude: ${what} → ${expected}`, recovery.conclude(pendingOverride ?? sent, answer) === expected)
  }

  // The sentences the controls send.
  const approving = /\b(yes|approve|confirm|place the order|go ahead)\b/i
  expect('intents: Prepare again asks for a new checkout, distinct from every other control',
    new Set([CONFIRM_ORDER, DECLINE_ORDER, REQUEST_CHECKOUT, PREPARE_CHECKOUT]).size === 4
    && /\bprepare a new checkout\b/i.test(PREPARE_CHECKOUT) && !approving.test(PREPARE_CHECKOUT))
}

// ---- manual payment follow-up --------------------------------------------------------
{
  const visa: PaymentRail = { provider: 'visa_sandbox', simulated: false }
  const simulated: PaymentRail = { provider: 'simulated', simulated: true }
  const refused = (code: string) => [{
    name: 'confirm_checkout', capability: 'orders', status: 'error', duration_ms: 1, arguments: {}, summary: '', error_code: code,
  }]
  const receipt = (status: string, simulatedPayment = false): Order => ({
    confirmed: true, order_reference: 'ORD-CHECK1', payment: { provider: 'visa_sandbox', simulated: simulatedPayment, status },
  })

  expect('follow-up: a held payment with no order recorded, from the confirm refusal',
    followUpFor({ rail: visa, calls: refused('order_record_unknown') })?.kind === 'held')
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
    followUpFor({ rail: simulated, calls: refused('order_record_unknown') }) === null)
  expect('follow-up: a refusal that settles nothing about money offers none',
    followUpFor({ rail: visa, calls: refused('cart_changed') }) === null)
  expect('follow-up: a restored payment with no order is followed up',
    followUpFor({ rail: simulated, payment: { state: 'authorized' } })?.kind === 'held'
    && followUpFor({ rail: simulated, payment: { state: 'unknown' } })?.kind === 'unresolved'
    && followUpFor({ rail: simulated, payment: { state: 'declined' } }) === null)
  expect('follow-up: a receipt whose payment record says it was reversed is not held',
    followUpFor({ rail: visa, order: receipt('reversed') })?.kind === 'not_held')
  expect('follow-up: a receipt whose payment record cannot be read is unresolved',
    followUpFor({ rail: visa, order: receipt('unverified') })?.kind === 'unresolved')
  expect('follow-up: a receipt still held, or simulated, needs none',
    followUpFor({ rail: visa, order: receipt('authorized') }) === null
    && followUpFor({ rail: visa, order: receipt('simulated', true) }) === null)

  // Which evidence decides, by when the page learned it (the 22:34Z review's F5/F6).
  const held = (seenAt: number, reference = 'cart-a') => ({ state: 'authorized', exposure: 'HELD', reference, seenAt })
  const read = (cartId: string, fields: Partial<SessionState> = {}) => ({ cart: { cart_id: cartId }, ...fields })
  expect('merge: a read that carries no payment record keeps the one known — absence settles nothing',
    mergePayment(held(1), read('cart-a'), 2)?.state === 'authorized'
    && mergePayment({ state: 'unknown', reference: 'cart-a', seenAt: 1 }, read('cart-a'), 2)?.state === 'unknown')
  expect('merge: a newer record of the same purchase replaces it, a decline included',
    mergePayment(held(1), read('cart-a', { payment: { state: 'declined', exposure: 'NONE' } }), 2)?.state === 'declined')
  expect('merge: a record read before the one known is not newer evidence',
    mergePayment(held(5), read('cart-a', { payment: { state: 'declined' } }), 4)?.state === 'authorized')
  expect("merge: another cart's record never takes the place of a payment still open",
    mergePayment(held(1), read('cart-b', { payment: { state: 'declined' } }), 2)?.reference === 'cart-a')
  expect('merge: only a receipt for the same purchase ends it, and a record names its own cart',
    mergePayment(held(1), read('cart-a', { order: receipt('authorized') }), 2) === null
    && mergePayment(held(1), read('cart-b', { order: receipt('authorized') }), 2)?.reference === 'cart-a'
    && mergePayment(null, read('cart-c', { payment: { state: 'authorized' } }), 3)?.reference === 'cart-c')
  expect("precedence: a turn's refusal outranks a record read before the turn",
    followUpFor({ rail: visa, calls: refused('order_record_unknown'), callsAt: 3, purchase: 'cart-a',
      payment: { state: 'declined', reference: 'cart-a', seenAt: 2 } })?.kind === 'held')
  expect("precedence: a record of the same purchase read after the turn supersedes its refusal, settling it",
    followUpFor({ rail: visa, calls: refused('order_record_unknown'), callsAt: 3, purchase: 'cart-a',
      payment: { state: 'declined', reference: 'cart-a', seenAt: 4 } }) === null
    && followUpFor({ rail: visa, calls: refused('payment_outcome_unknown'), callsAt: 3, purchase: 'cart-a',
      payment: held(4) })?.kind === 'held')
  expect("precedence: another cart's record never settles this purchase's refusal",
    followUpFor({ rail: visa, calls: refused('order_record_unknown'), callsAt: 3, purchase: 'cart-a',
      payment: { state: 'declined', reference: 'cart-b', seenAt: 4 } })?.kind === 'held')
  expect('precedence: a payment still open for another cart is never displaced by this one\'s receipt',
    followUpFor({ rail: visa, purchase: 'cart-b', order: receipt('authorized'), payment: held(1) })?.purchase === 'cart-a')
  // The 00:29Z review: precedence spans receipts too. A record of this purchase read after its
  // receipt was learned, with no receipt of its own, is newer evidence of the same money.
  expect('precedence: a record of the same purchase read after its receipt outranks it, held or unresolved',
    followUpFor({ rail: visa, purchase: 'cart-a', order: receipt('authorized'), receiptAt: 2, payment: held(3) })?.kind === 'held'
    && followUpFor({ rail: visa, purchase: 'cart-a', order: receipt('authorized'), receiptAt: 2,
      payment: { state: 'unknown', exposure: 'POSSIBLE', reference: 'cart-a', seenAt: 3 } })?.kind === 'unresolved')
  expect('precedence: a record read before the receipt does not',
    followUpFor({ rail: visa, purchase: 'cart-a', order: receipt('authorized'), receiptAt: 3, payment: held(2) }) === null)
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
  expect('follow-up: no control offers to confirm, approve or pay', !/\b(confirm|approve|pay|place)\b/i.test(labels))

  const recovered = recoverAnswer(200, { recovered: true, state: 'committed', order: { order_reference: 'ORD-CHECK1' } })
  expect('recover: a recorded order is named and settles the action',
    recovered.done && recovered.text.includes('ORD-CHECK1') && recovered.text.includes('Nothing was charged again'))
  const stillDown = recoverAnswer(409, { recovered: false, state: 'unknown', reason: 'order_store_unavailable' })
  expect('recover: a store still failing keeps the payment held and may be asked again',
    !stillDown.done && stillDown.text.includes('stays held'))
  const unknownPayment = recoverAnswer(409, { recovered: false, state: 'unknown', exposure: 'POSSIBLE' })
  expect('recover: an unresolved payment writes nothing and keeps "funds may be held"',
    !unknownPayment.done && unknownPayment.text.includes('Funds may be held') && unknownPayment.text.includes("don't approve again"))
  expect('recover: an order on file whose payment was reversed says no money is held',
    recoverAnswer(409, { state: 'payment_reversed' }).text.includes('reversed, so no money is held'))
  expect("recover: someone else's purchase is refused by name, writing nothing",
    recoverAnswer(409, { recovered: false, state: 'refused', code: 'cart_not_found' }).text.startsWith('Refused (cart not found)'))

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
  expect('recover: a lost answer says whether the order was recorded is not known, and that recording never pays',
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
  const disclaimer = 'Sandbox. Inventory, prices and orders are generated — no merchant is contacted.'
  const header = markup(createElement(Header, {
    config: { ...config, simulated: true, disclaimer }, auth: null, locked: false, busy: false, cartCount: 0,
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
