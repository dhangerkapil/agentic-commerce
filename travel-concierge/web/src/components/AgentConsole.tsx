import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import type { ActivityEvent, Config, Message, TurnResult } from '../types'
import type { IconName } from './Icon'
import { Icon } from './Icon'
import { Elapsed } from './Live'
import { cost as costOf, humanise, int, money, ms, prob, secs } from '../format'
import { prefersReducedMotion } from '../hooks'
import { railControl } from '../payment'
import { offerName } from '../trip'
import type {
  AgentRow, Bar, CheckRow, Grade, GuardRow, Outcome, RouteRow, Row, Score, ScreenRow, Step, StepCheck, TurnEvents,
  TurnSummary,
} from '../turn'
import {
  CHECK_BAR, SPECIALISTS, agentInfo, blockCounts, buildTimeline, groupTurns, latestTurnId, nowLabel, outcomeLine,
  stoppedByDecision, summarise,
} from '../turn'

interface Props {
  config: Config
  /** Every event this page has seen, across turns. */
  history: ActivityEvent[]
  /** The turn in flight, or the restored session. Cleared when a turn is sent. */
  current: ActivityEvent[]
  busy: boolean
  /** When the turn in flight was sent, for its clock. */
  sentAt: number
  messages: Message[]
  /** Offer titles by id, to name ranked candidates and itinerary changes. */
  titles: Map<string, string>
  /** Rendered as a slide-over, which needs its own way to close. */
  overlay: boolean
  onClose: () => void
  onDetails: () => void
}

/**
 * What the agents are doing, drawn from the events the server streams.
 *
 * The same allow-listed activity the raw feed in *Details* prints, read for meaning: who
 * the turn was handed to, which tools each specialist ran, what Decision-1 scored and
 * where the server's controls held. Nothing here is the model's reasoning — the stream
 * never carries it — and nothing is inferred that the stream does not say.
 */
export function AgentConsole({
  config, history, current, busy, sentAt, messages, titles, overlay, onClose, onDetails,
}: Props) {
  const multiAgent = !!config.multi_agent
  const groups = useMemo(
    () => groupTurns(history).filter((g) => g.events.some((e) => e.kind !== 'feedback')),
    [history],
  )
  const liveId = busy ? latestTurnId(current) : null
  const starting = busy && liveId === null
  const latest = starting ? null : groups[groups.length - 1]?.id ?? null
  const index = useMemo(() => byTurn(messages), [messages])

  const [opened, setOpened] = useState<Record<string, boolean>>({})
  // Condensed by default: the names and states fit beside the turn flow at 900px tall,
  // and "Explain" opens the one-line account of each.
  const [trustOpen, setTrustOpen] = useState(false)

  // Follow the newest row, unless the reader has scrolled up to look at an older one.
  // Not before the first turn, when the top of the console is the part worth reading.
  const scroller = useRef<HTMLDivElement>(null)
  const stick = useRef(true)
  const following = groups.length > 0 || busy
  useEffect(() => {
    const node = scroller.current
    if (!node || !stick.current || !following) return
    node.scrollTo({ top: node.scrollHeight, behavior: prefersReducedMotion() ? 'auto' : 'smooth' })
  }, [history.length, busy, following])

  const empty = groups.length === 0 && !busy

  return (
    <div
      className="console"
      onKeyDown={(e) => {
        if (overlay && e.key === 'Escape') onClose()
      }}
    >
      <div className="column-head">
        <span className="column-icon" aria-hidden="true"><Icon name="pulse" size={16} /></span>
        <h2 id="console-title">Agent console</h2>
        <span className={`live-chip${busy ? ' is-live' : ''}`}>
          <span className="live-dot" aria-hidden="true" />
          {busy ? 'Working' : 'Idle'}
        </span>
        <div className="spacer" />
        <button type="button" className="text-btn" onClick={onDetails} title="The raw event stream, ids and costs">
          Raw events
        </button>
        {overlay && (
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close the agent console">
            <Icon name="x" size={16} />
          </button>
        )}
      </div>

      <div
        className="console-scroll"
        ref={scroller}
        onScroll={(e) => {
          const n = e.currentTarget
          stick.current = n.scrollHeight - n.scrollTop - n.clientHeight < 80
        }}
      >
        <TrustControls config={config} open={trustOpen} onToggle={() => setTrustOpen((o) => !o)} />

        {empty ? (
          <HowItRuns config={config} />
        ) : (
          <ol className="turns" aria-label="Turns">
            {groups.map((g, i) => {
              const isLatest = g.id === latest
              const open = opened[g.id] ?? isLatest
              return (
                <TurnCard
                  key={g.id || `turn-${i}`}
                  n={i + 1}
                  turn={g}
                  live={busy && g.id === liveId}
                  open={open}
                  onToggle={() => setOpened((o) => ({ ...o, [g.id]: !open }))}
                  prompt={index.prompts.get(g.id) ?? (busy && g.id === liveId ? index.lastPrompt : '')}
                  result={index.results.get(g.id)}
                  multiAgent={multiAgent}
                  decisions={!!config.decision_model}
                  titles={titles}
                  sentAt={sentAt}
                />
              )
            })}
            {starting && (
              <li className="turn is-open is-live">
                <div className="turn-head is-static">
                  <span className="turn-badge is-live">{groups.length + 1}</span>
                  <span className="turn-head-text">
                    <span className="turn-prompt">{index.lastPrompt ? `“${index.lastPrompt}”` : 'New turn'}</span>
                  </span>
                  <span className="turn-head-meta"><Elapsed since={sentAt} /></span>
                </div>
                <div className="turn-body">
                  <ol className="tl">
                    <NowRow label={multiAgent ? 'Sending to the coordinator' : 'Sending to the concierge'} />
                  </ol>
                </div>
              </li>
            )}
          </ol>
        )}
      </div>
    </div>
  )
}

/** Traveller words and finished results, keyed by the turn they belong to. */
function byTurn(messages: Message[]) {
  const prompts = new Map<string, string>()
  const results = new Map<string, TurnResult>()
  let lastPrompt = ''
  for (const m of messages) {
    if (m.role === 'traveller') lastPrompt = m.text
    else if (m.result?.turn_id) {
      prompts.set(m.result.turn_id, lastPrompt)
      results.set(m.result.turn_id, m.result)
    }
  }
  return { prompts, results, lastPrompt }
}

// ---- trust controls -------------------------------------------------------------------

interface Control {
  key: string
  glyph: IconName
  name: string
  state: string
  on: boolean
  text: string
}

/** Capability statements that hold for this build, filtered by what it is configured to run. */
function controls(config: Config): Control[] {
  const limit = config.spend_limit_usd
  const out: Control[] = [
    {
      key: 'consent', glyph: 'lock', name: 'Consent gate', state: 'Enforced', on: true,
      text: 'Books only on your approval, in a later turn and in your own words — single use, bound to this exact itinerary and total.',
    },
    {
      key: 'limit', glyph: 'shield', name: 'Spend limit',
      state: limit ? `${money(limit)} / booking` : 'Enforced', on: true,
      text: limit
        ? `The server refuses any booking above ${money(limit)}, whatever the agent was told.`
        : 'The server refuses any booking above its per-booking ceiling, whatever the agent was told.',
    },
  ]
  if (config.decision_model) {
    out.push({
      key: 'decision', glyph: 'decision', name: 'Decision-1 checks', state: 'On', on: true,
      text: 'Numeric routing, candidate ranking and an action check before each itinerary, budget or booking step.',
    })
  }
  if (config.multi_agent) {
    out.push({
      key: 'tools', glyph: 'box', name: 'Tool boundaries', state: 'Enforced', on: true,
      text: 'Each specialist can call only its own tools; the coordinator holds none of theirs.',
    })
  }
  const rail = railControl(config.payments)
  out.push({ key: 'rail', glyph: 'card', name: 'Payment rail', ...rail })
  return out
}

function TrustControls({ config, open, onToggle }: { config: Config; open: boolean; onToggle: () => void }) {
  const items = controls(config)
  return (
    <section className={`trust${open ? ' is-open' : ''}`} aria-labelledby="trust-title">
      <div className="trust-head">
        <h3 className="console-h" id="trust-title">
          <Icon name="shieldCheck" size={15} /> Trust controls
        </h3>
        <span className="trust-count">{items.filter((c) => c.on).length} active</span>
        <div className="spacer" />
        <button type="button" className="text-btn" aria-expanded={open} aria-controls="trust-list" onClick={onToggle}>
          {open ? 'Less' : 'Explain'}
        </button>
      </div>
      <ul className="trust-list" id="trust-list">
        {items.map((c) => (
          <li key={c.key} className={`trust-item${c.on ? ' is-on' : ' is-off'}`}>
            <span className="trust-icon" aria-hidden="true"><Icon name={c.glyph} size={15} /></span>
            <span className="trust-name">{c.name}</span>
            <span className="trust-state">{c.state}</span>
            {open && <span className="trust-text">{c.text}</span>}
          </li>
        ))}
      </ul>
    </section>
  )
}

// ---- before the first turn ----------------------------------------------------------

function HowItRuns({ config }: { config: Config }) {
  const multi = !!config.multi_agent
  const decisions = !!config.decision_model
  return (
    <section className="flow" aria-labelledby="flow-title">
      <h3 className="console-h" id="flow-title">How a turn runs</h3>
      <ol className="flow-steps">
        <FlowStep glyph="user" title="You" text="Describe the trip in your own words." />
        {multi ? (
          <FlowStep glyph="hub" title="Coordinator" text="Plans the turn and writes the reply." />
        ) : (
          <FlowStep glyph="sparkle" title="Concierge" text="One agent plans the trip and calls the tools." />
        )}
        {decisions && (
          <FlowStep glyph="route" tone="d1" title="Decision-1 route" text="Scores which specialist goes first." />
        )}
        {multi && (
          <FlowStep
            glyph="bolt"
            title="Specialists"
            text={decisions
              ? 'Each holds only its own tools. Decision-1 checks each change before it runs.'
              : 'Each holds only its own tools.'}
          >
            <ul className="flow-agents">
              {SPECIALISTS.map((k) => {
                const a = agentInfo(k)
                return (
                  <li key={k} className={`agent-chip agent-${k}`}>
                    <Icon name={a.glyph} size={13} /> {a.label}
                  </li>
                )
              })}
            </ul>
          </FlowStep>
        )}
        <FlowStep glyph="lock" tone="pend" title="Consent gate" text="You approve the exact itinerary and total in a later message." />
        <FlowStep
          glyph="ticket" tone="pass" title="Booking"
          text={config.payments && !config.payments.simulated
            ? 'Paid on the Visa sandbox rail once you have authenticated with Visa — authorized, never captured.'
            : 'A sandbox booking — no payment is taken.'}
        />
      </ol>
    </section>
  )
}

function FlowStep({
  glyph, title, text, tone, children,
}: { glyph: IconName; title: string; text: string; tone?: string; children?: ReactNode }) {
  return (
    <li className={`flow-step${tone ? ` tone-${tone}` : ''}`}>
      <span className="flow-node" aria-hidden="true"><Icon name={glyph} size={16} /></span>
      <div className="flow-text">
        <strong>{title}</strong>
        <span>{text}</span>
        {children}
      </div>
    </li>
  )
}

// ---- one turn -------------------------------------------------------------------------

function TurnCard({
  n, turn, live, open, onToggle, prompt, result, multiAgent, decisions, titles, sentAt,
}: {
  n: number
  turn: TurnEvents
  live: boolean
  open: boolean
  onToggle: () => void
  prompt: string
  result?: TurnResult
  multiAgent: boolean
  decisions: boolean
  titles: Map<string, string>
  sentAt: number
}) {
  const rows = useMemo(() => buildTimeline(turn.events, multiAgent, titles), [turn.events, multiAgent, titles])
  const s = useMemo(() => summarise(turn.events), [turn.events])
  // Read off the turn's own result, never inferred from the order of its events.
  const safeStop = stoppedByDecision(result)
  // Only a finished turn knows which agent block was its last.
  const lastAgent = live ? -1 : rows.map((r) => r.kind).lastIndexOf('agent')
  const duration = s.durationMs ?? result?.metrics?.duration_ms
  const bodyId = `turn-body-${n}`
  const state = live
    ? 'is-live'
    : s.stopped ? 'is-block' : s.halted || safeStop ? 'is-pend' : s.booked ? 'is-pass' : s.mandates ? 'is-pend' : ''
  const path = s.specialists.length
    ? s.specialists.map((k) => agentInfo(k).label).join(' → ')
    : multiAgent ? 'Coordinator' : 'Concierge'

  return (
    <li className={`turn${open ? ' is-open' : ''}${live ? ' is-live' : ''}`}>
      <button type="button" className="turn-head" aria-expanded={open} aria-controls={bodyId} onClick={onToggle}>
        <span className={`turn-badge ${state}`}>{n}</span>
        <span className="turn-head-text">
          <span className="turn-prompt">{prompt ? `“${prompt}”` : 'Earlier in this session'}</span>
          {!open && (
            <span className="turn-line">
              {path} · {s.tools} tool{s.tools === 1 ? '' : 's'}
              {s.mandates > 0 ? ' · mandate' : ''}
              {s.booked ? ' · booked' : ''}
              {safeStop ? ' · stopped by Decision-1' : ''}
            </span>
          )}
        </span>
        <span className="turn-head-meta">
          {live ? <Elapsed since={sentAt} /> : duration !== undefined ? secs(duration) : ''}
        </span>
        <Icon name="chevronDown" size={16} className="turn-chev" />
      </button>

      {open && (
        <div className="turn-body" id={bodyId}>
          <Summary s={s} multiAgent={multiAgent} safeStop={safeStop} />
          <ol className="tl">
            {rows.map((r, i) => <TopRow key={r.key} row={r} titles={titles} final={i === lastAgent} />)}
            {live && <NowRow label={nowLabel(turn.events)} />}
          </ol>
          {!live && (s.completed
            ? <Footer s={s} result={result} decisions={decisions} />
            : <p className="turn-note">This turn did not report completing.</p>)}
        </div>
      )}
    </li>
  )
}

function Summary({ s, multiAgent, safeStop }: { s: TurnSummary; multiAgent: boolean; safeStop: boolean }) {
  const agents = multiAgent ? s.specialists.length + 1 : 1
  return (
    <ul className="sum" aria-label="Turn summary">
      <li><Icon name="hub" size={13} /> {agents} agent{agents === 1 ? '' : 's'}</li>
      <li className={s.failedTools ? 'is-block' : ''}>
        <Icon name="bolt" size={13} /> {s.tools} tool{s.tools === 1 ? '' : 's'}
        {s.failedTools ? ` · ${s.failedTools} failed` : ''}
      </li>
      {s.checks > 0 && (
        <li
          className={s.outcomes.approved === s.checks ? 'is-pass' : 'is-pend'}
          title="Counted from the verdict the server recorded on each check. Not observed: no verdict arrived."
        >
          <Icon name="decision" size={13} /> Decision-1: {outcomeLine(s.outcomes)}
        </li>
      )}
      {s.mandates > 0 && (
        <li className="is-pend"><Icon name="lock" size={13} /> {s.mandates} mandate{s.mandates === 1 ? '' : 's'}</li>
      )}
      {s.booked && <li className="is-pass"><Icon name="checkCircle" size={13} /> Booked</li>}
      {safeStop && <li className="is-pend"><Icon name="shield" size={13} /> Stopped by Decision-1</li>}
      {s.stopped && <li className="is-block"><Icon name="ban" size={13} /> Stopped</li>}
    </ul>
  )
}

function Footer({ s, result, decisions }: { s: TurnSummary; result?: TurnResult; decisions: boolean }) {
  const duration = s.durationMs ?? result?.metrics?.duration_ms
  const tokens = s.tokens ?? result?.metrics?.total_tokens
  const spend = result?.metrics?.cost_usd_estimated
  return (
    <dl className="turn-foot">
      <div><dt>Duration</dt><dd>{secs(duration)}</dd></div>
      <div><dt>Tools</dt><dd>{s.tools}</dd></div>
      {(decisions || s.decisionCalls > 0) && <div><dt>Decision-1</dt><dd>{s.decisionCalls} call{s.decisionCalls === 1 ? '' : 's'}</dd></div>}
      <div><dt>Tokens</dt><dd>{tokens ? int(tokens) : '—'}</dd></div>
      <div title="Estimated from published token prices; not a billed amount">
        <dt>Est. cost</dt><dd>{spend ? `~${costOf(spend)}` : '—'}</dd>
      </div>
    </dl>
  )
}

function NowRow({ label }: { label: string }) {
  return (
    <li className="tl-row tl-now">
      <span className="tl-node" aria-hidden="true"><span className="live-dot" /></span>
      <div className="tl-body">
        <p className="tl-title">{label}…</p>
      </div>
    </li>
  )
}

// ---- rows -----------------------------------------------------------------------------

const TONE_GLYPH: Record<string, IconName> = { pass: 'shieldCheck', pend: 'alert', block: 'ban', info: 'info', neutral: 'info' }

/** A guard row's title, with the number of events folded into it when there are several. */
function guardTitle(row: GuardRow): ReactNode {
  return (row.count ?? 1) > 1
    ? <>{row.title} <span className="guard-count num">×{row.count}</span></>
    : row.title
}

function TopRow({ row, titles, final = false }: { row: Row; titles: Map<string, string>; final?: boolean }) {
  switch (row.kind) {
    case 'route':
      return (
        <Item tone={row.outcome === 'not_observed' ? 'neutral' : 'd1'} glyph="route" title={routeTitle(row)}>
          <Bars bars={row.options} choice={row.choice} />
          <p className="tl-meta">{routeMeta(row)}</p>
        </Item>
      )
    case 'agent':
      return <AgentBlock row={row} titles={titles} final={final} />
    case 'mandate':
      return (
        <Item tone="pend" glyph="lock" title="Booking mandate issued — waiting for you"
          meta={[row.total !== undefined ? money(row.total, true) : '', row.items ? `${row.items} item${row.items === 1 ? '' : 's'}` : '', row.detail]
            .filter(Boolean).join(' · ')}
        />
      )
    case 'booked':
      return (
        <Item tone="pass" glyph="checkCircle" title="Booking confirmed"
          meta={[row.reference ?? '', row.total !== undefined ? money(row.total, true) : '', 'sandbox booking']
            .filter(Boolean).join(' · ')}
        />
      )
    case 'memory':
      return (
        <Item tone="mem" glyph="memory"
          title={row.op === 'lookup' ? 'Checked long-term memory' : row.op === 'update' ? 'Saved to long-term memory' : humanise(row.op)}
          meta={[memoryStatus(row.op, row.status), row.ms !== undefined ? ms(row.ms) : ''].filter(Boolean).join(' · ')}
        />
      )
    case 'feedback':
      return (
        <Item tone="pass" glyph="checkCircle"
          title={row.label === 'fail' ? 'You marked this answer as missed' : 'You rated this answer'}
          meta={row.scale === 'boolean' || row.score === undefined
            ? 'Annotated onto the turn’s trace'
            : `Score ${row.score} · annotated onto the turn’s trace`}
        />
      )
    case 'screen':
      return (
        <Item tone={SCREEN_TONE[row.outcome]} glyph="decision"
          title={`Decision-1 screened ${row.subject}`}
          meta={screenMeta(row)}
        />
      )
    case 'quality':
      return (
        <Item tone={qualityTone(row.grades)} glyph="decision" title="Decision-1 assessed the reply"
          meta={row.grades.map(gradeText).join(' · ')}
        />
      )
    case 'unanswered':
      return (
        <Item tone="neutral" glyph="decision"
          title={`Decision-1 ${CALL_NAME[row.call] ?? 'check'} — no answer arrived`}
          meta="Not observed: counted as neither approved nor refused."
        />
      )
    case 'guard':
      return <Item tone={row.tone} glyph={row.glyph ?? TONE_GLYPH[row.tone]} title={guardTitle(row)} meta={row.detail} />
    default:
      // A step, ranking or check with no agent holding the turn.
      return (
        <Item tone="d1" glyph={row.kind === 'step' ? 'bolt' : 'decision'} title={row.kind === 'step' ? 'Tools' : 'Decision-1'}>
          <div className="tl-children"><Children rows={[row]} titles={titles} /></div>
        </Item>
      )
  }
}

/**
 * One specialist's share of the turn: a header with its counts, then its work in order.
 * In a long planning turn this is what keeps the console readable — a reader scans the
 * headers to see who did what, and opens the lines only where it matters.
 */
function AgentBlock({ row, titles, final }: { row: AgentRow; titles: Map<string, string>; final: boolean }) {
  const a = agentInfo(row.agent)
  const c = blockCounts(row)
  const counts = [
    c.tools ? `${c.tools} tool${c.tools === 1 ? '' : 's'}` : '',
    c.checks ? `Decision-1: ${outcomeLine(c.outcomes)}` : '',
  ].filter(Boolean).join(' · ')
  return (
    <Item
      tone={`agent agent-${row.agent}`}
      glyph={a.glyph}
      title={<>{row.delegated ? <>Handed off to <strong>{a.label}</strong></> : <strong>{a.label}</strong>}{counts && <span className="tl-count">{counts}</span>}</>}
      meta={row.delegated || row.agent !== 'coordinator'
        ? a.role
        : final ? 'Took the turn back to finish it' : 'Took the turn back'}
    >
      {row.children.length > 0 && (
        <div className="tl-children"><Children rows={row.children} titles={titles} /></div>
      )}
    </Item>
  )
}

/** An agent's work, with consecutive tool lines kept together as one list. */
function Children({ rows, titles }: { rows: Row[]; titles: Map<string, string> }) {
  const out: ReactNode[] = []
  let steps: Step[] = []
  const flush = () => {
    if (!steps.length) return
    out.push(
      <ul className="steps" key={`s-${steps[0].key}`} aria-label="Tool calls">
        {steps.map((s) => <StepLine key={s.key} step={s} />)}
      </ul>,
    )
    steps = []
  }
  for (const r of rows) {
    if (r.kind === 'step') {
      steps.push(r)
      continue
    }
    flush()
    out.push(<ChildRow key={r.key} row={r} titles={titles} />)
  }
  flush()
  return <>{out}</>
}

function StepLine({ step }: { step: Step }) {
  const check = step.check
  return (
    <li className={`step${step.ok ? '' : ' is-bad'}`} title={step.error ? `Failed: ${step.error}` : undefined}>
      <Icon name={step.ok ? 'check' : 'x'} size={12} strokeWidth={2.4} />
      <span className="sr-only">{step.ok ? 'Succeeded:' : 'Failed:'}</span>
      <span className="step-name">{humanise(step.name)}{step.count > 1 ? ` ×${step.count}` : ''}</span>
      {step.detail && <span className="step-detail">{step.detail}</span>}
      {check && (
        <span className={`step-check${check.outcome === 'approved' ? '' : ' is-unknown'}`} title={stepCheckTitle(check)}>
          <Icon name="decision" size={11} />
          <span className="sr-only">Decision-1 action check </span>
          <span className="num">{check.p === undefined ? '—' : prob(check.p)}</span>
          {check.outcome === 'approved'
            ? <span className="sr-only">, approved</span>
            : <span> · {check.outcome === 'not_observed' ? 'not observed' : check.outcome}</span>}
        </span>
      )}
      <span className="step-ms num">{ms(step.ms)}</span>
    </li>
  )
}

function stepCheckTitle(c: StepCheck): string {
  return [
    `Decision-1 action check${c.p === undefined ? '' : `: ${prob(c.p)} approve`}`,
    c.outcome === 'approved' ? 'approved by the server' : c.outcome === 'not_observed' ? 'no verdict arrived' : c.outcome,
    c.threshold === undefined ? '' : `threshold ${prob(c.threshold)}`,
  ].filter(Boolean).join(' · ')
}

function ChildRow({ row, titles }: { row: Row; titles: Map<string, string> }) {
  switch (row.kind) {
    case 'rank':
      return <Ranking scores={row.scores} titles={titles} />
    case 'check':
      return <Check row={row} />
    case 'guard':
      return (
        <p className={`child-line tone-${row.tone}`}>
          <Icon name={row.glyph ?? TONE_GLYPH[row.tone]} size={14} />
          <span><strong>{guardTitle(row)}</strong>{row.detail ? ` — ${row.detail}` : ''}</span>
        </p>
      )
    case 'screen':
      return (
        <p className={`child-line tone-${SCREEN_TONE[row.outcome]}`}>
          <Icon name="decision" size={14} />
          <span>Decision-1 screened {row.subject} · {screenMeta(row)}</span>
        </p>
      )
    default:
      return <ol className="tl tl-nested"><TopRow row={row} titles={titles} /></ol>
  }
}

function Item({
  tone, glyph, title, meta, children,
}: { tone: string; glyph: IconName; title: ReactNode; meta?: string; children?: ReactNode }) {
  return (
    <li className={`tl-row tone-${tone}`}>
      <span className="tl-node" aria-hidden="true"><Icon name={glyph} size={14} /></span>
      <div className="tl-body">
        <p className="tl-title">{title}</p>
        {meta && <p className="tl-meta">{meta}</p>}
        {children}
      </div>
    </li>
  )
}

function routeTitle(row: RouteRow): ReactNode {
  if (row.outcome === 'abstained') return 'Decision-1 unsure — coordinator chose'
  if (row.outcome !== 'approved') return 'Decision-1 scored the routes'
  if (row.choice === 'coordinator') return <>Decision-1 kept it with the <strong>Coordinator</strong></>
  return <>Decision-1 routed to <strong>{agentInfo(row.choice).label}</strong></>
}

const ROUTE_WORD: Record<Outcome, string> = {
  approved: 'routed', abstained: 'abstained', refused: 'refused', flagged: 'flagged', not_observed: 'verdict not observed',
}

const pts = (n: number) => Math.round(n * 100)

function routeMeta(row: RouteRow): string {
  const bar = row.threshold === undefined
    ? ''
    : `server bar ${prob(row.threshold)}${row.marginThreshold === undefined ? '' : ` and ${pts(row.marginThreshold)} pts`}`
  return [row.margin === undefined ? '' : `margin ${pts(row.margin)} pts`, ROUTE_WORD[row.outcome], bar]
    .filter(Boolean).join(' · ')
}

const SCREEN_TONE: Record<Outcome, string> = {
  approved: 'd1', refused: 'block', flagged: 'pend', abstained: 'neutral', not_observed: 'neutral',
}

const SCREEN_WORD: Record<Outcome, string> = {
  approved: 'allowed', refused: 'held by the server', flagged: 'flagged — observed, not enforced',
  abstained: 'abstained', not_observed: 'verdict not observed',
}

function screenMeta(row: ScreenRow): string {
  return [
    row.p === undefined ? '' : `${prob(row.p)} safe`,
    SCREEN_WORD[row.outcome],
    row.threshold === undefined ? '' : `threshold ${prob(row.threshold)}`,
  ].filter(Boolean).join(' · ')
}

function qualityTone(grades: Grade[]): string {
  if (grades.some((g) => g.outcome === 'refused')) return 'block'
  if (grades.some((g) => g.outcome === 'flagged')) return 'pend'
  if (!grades.length || grades.some((g) => g.outcome === 'not_observed')) return 'neutral'
  return 'd1'
}

function gradeText(g: Grade): string {
  const word = g.outcome === 'not_observed'
    ? 'not observed'
    : g.outcome === 'approved'
      ? (g.type === 'safety' ? 'allowed' : 'met')
      : g.outcome === 'flagged'
        ? (g.type === 'safety' ? 'observed' : 'below')
        : g.outcome === 'refused' ? 'blocked' : g.outcome
  const value = g.type === 'safety'
    ? `${prob(g.value)} safe`
    : `${humanise(g.id)} ${g.value === undefined ? '—' : g.value.toFixed(1)}/${g.max ?? 4}`
  return `${value} (${word})`
}

/** The Decision-1 call each unanswered model event stands for. */
const CALL_NAME: Record<string, string> = {
  decision_routing: 'routing',
  decision_action_check: 'action check',
  decision_tool_screening: 'screening',
  decision_response_quality: 'reply assessment',
}

function memoryStatus(op: string, status?: string): string {
  if (!status) return ''
  if (status === 'ok') return op === 'lookup' ? 'found context' : 'saved'
  if (status === 'inconclusive') return 'nothing conclusive'
  if (status === 'error') return 'unavailable'
  return humanise(status)
}

function Bars({ bars, choice }: { bars: Bar[]; choice: string }) {
  return (
    <ul className="pbars">
      {bars.map((b) => (
        <li key={b.name} className={b.name === choice ? 'is-chosen' : ''}>
          <span className="pbar-label">{agentInfo(b.name).label}</span>
          <span className="pbar-track" aria-hidden="true">
            <span className="pbar-fill" style={{ width: `${Math.max(b.p * 100, 1.5)}%` }} />
          </span>
          <span className="pbar-val num">{prob(b.p)}</span>
        </li>
      ))}
    </ul>
  )
}

function Ranking({ scores, titles }: { scores: Score[]; titles: Map<string, string> }) {
  return (
    <div className="d1-box">
      <p className="d1-title">
        <Icon name="bars" size={14} /> Decision-1 ranked {scores.length} candidate{scores.length === 1 ? '' : 's'}
      </p>
      <ul className="sbars">
        {scores.map((s, i) => (
          <li key={s.id} className={i === 0 ? 'is-top' : ''}>
            <span className="sbar-label" title={s.id}>{offerName(s.id, titles)}</span>
            <span className="sbar-track" aria-hidden="true">
              <span className="sbar-fill" style={{ width: `${(s.score / s.max) * 100}%` }} />
            </span>
            <span className="sbar-val num">{s.score.toFixed(1)}<span className="sbar-max">/{s.max}</span></span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/**
 * One action check, by the verdict on its own event. The tick is the server's threshold when
 * the event carries one, and otherwise a labelled reading aid that decides nothing.
 */
function Check({ row }: { row: CheckRow }) {
  const { step, p, threshold, outcome, detail } = row
  const state = outcome === 'approved' ? 'is-pass' : outcome === 'refused' ? 'is-refused' : 'is-unknown'
  const mark = threshold ?? CHECK_BAR
  return (
    <div className={`d1-box check ${state}`}>
      <p className="d1-title">
        <Icon name="decision" size={14} />
        <span>Action check: <strong>{step}</strong></span>
        {p !== undefined && <span className="check-val num">{prob(p)} approve</span>}
      </p>
      {p !== undefined && (
        <div className="check-track" aria-hidden="true">
          <span className="check-fill" style={{ width: `${Math.max(p * 100, 1.5)}%` }} />
          <span className={`check-tick${threshold === undefined ? ' is-aid' : ''}`} style={{ left: `${mark * 100}%` }} />
        </div>
      )}
      <p className="check-note">
        {outcome === 'approved'
          ? <>Approved by the server{threshold === undefined ? '' : ` · threshold ${prob(threshold)}`}</>
          : outcome === 'refused'
            ? <><Icon name="ban" size={13} /> Refused by the server{threshold === undefined ? '' : ` · threshold ${prob(threshold)}`}{detail ? ` — ${detail}` : ''}</>
            : 'Not observed — no verdict arrived'}
        {threshold === undefined && p !== undefined && ` · the ${prob(CHECK_BAR)} mark is a reading aid`}
      </p>
    </div>
  )
}
