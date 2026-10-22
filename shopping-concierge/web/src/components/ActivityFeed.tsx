import { useEffect, useRef } from 'react'
import type { ActivityEvent } from '../types'
import { clock, humanise, ms, money, int } from '../format'

interface Props {
  events: ActivityEvent[]
  busy: boolean
}

/**
 * What the agent is doing, as it does it.
 *
 * This is the panel the whole streaming endpoint exists for. It is deliberately *not* a
 * token stream: what scrolls past is observable work — stages entered, tools called with
 * their arguments, guardrails firing, business events recorded — because that is the
 * part of an agentic system that is worth watching and the part that can be shown
 * without exposing the model's private reasoning.
 */
export function ActivityFeed({ events, busy }: Props) {
  const body = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const node = body.current
    if (node) node.scrollTo({ top: node.scrollHeight, behavior: 'smooth' })
  }, [events.length])

  return (
    <section className="panel grow col-activity-panel">
      <div className="panel-head">
        <h2>Agent activity</h2>
        <div className="spacer" />
        <span className="chip chip-mono">
          <span className={`dot ${busy ? 'dot-warn dot-pulse' : 'dot-idle'}`} />
          {events.length}
        </span>
      </div>

      <div className="panel-body flush" style={{ flex: 1 }} ref={body}>
        {events.length === 0 ? (
          <p className="empty">
            Send a message and the agent's plan, tool calls and safety checks appear here
            in real time.
          </p>
        ) : (
          <div className="feed">
            {events.map((e, i) => (
              <Row key={`${e.turn_id ?? ''}-${i}`} e={e} />
            ))}
          </div>
        )}
      </div>
    </section>
  )
}

function Row({ e }: { e: ActivityEvent }) {
  const bad = e.status === 'error' || !!e.error_code
  const cls = bad
    ? 'feed-row-error'
    : e.kind === 'guardrail'
      ? 'feed-row-guardrail'
      : e.kind === 'stage'
        ? 'feed-row-stage'
        : e.kind === 'feedback'
          ? 'feed-row-feedback'
          : ''

  return (
    <div className={`feed-row ${cls}`}>
      <div className="feed-icon" aria-hidden="true">{icon(e, bad)}</div>
      <div className="feed-main">
        <div className={`feed-name ${e.kind === 'tool' ? 'mono' : ''}`}>
          {e.kind === 'tool' ? e.name : humanise(e.name)}
          {e.kind === 'stage' && <span style={{ color: 'var(--ink-3)', fontWeight: 400 }}> stage</span>}
        </div>
        {detail(e) && <div className="feed-detail">{detail(e)}</div>}
        {e.name === 'decision_made' && e.probabilities && (
          <details className="feed-detail">
            <summary>Decision probabilities</summary>
            <ul aria-label="Decision probability distribution">
              {Object.entries(e.probabilities).map(([option, probability]) => (
                <li key={option}>
                  {e.decision_type === 'score'
                    ? `${e.decision_purpose === 'response_quality' ? 'Quality' : 'Fit'} level ${option}`
                    : humanise(option)}
                  {' '}
                  <meter min={0} max={1} value={probability} aria-label={`${option} probability`} />
                  {' '}{(probability * 100).toFixed(1)}%
                  {e.choice === option ? ' (selected)' : ''}
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
      <div className="feed-time">
        {e.duration_ms !== undefined ? ms(e.duration_ms) : clock(e.ts)}
      </div>
    </div>
  )
}

function icon(e: ActivityEvent, bad: boolean): string {
  if (bad) return '✕'
  switch (e.kind) {
    case 'stage': return '▸'
    case 'tool': return '⚙'
    case 'guardrail': return '⛨'
    case 'business': return '◆'
    case 'model': return '✦'
    // A human judgement is a different *kind* of event from anything the agent did,
    // and the feed is read at a glance — so it gets its own mark rather than sharing
    // the business diamond.
    case 'feedback': return '☑'
    default: return '·'
  }
}

/**
 * One line describing the event.
 *
 * Built from the allow-listed fields only. `arguments` is redacted server-side and
 * re-scanned on the way out, so what lands here is safe to render; the truncation below
 * is about legibility, not safety.
 */
function detail(e: ActivityEvent): string {
  const bits: string[] = []

  if (e.name === 'decision_made') {
    // Always the model's name, never `e.model`: older builds put a deployment there.
    bits.push(`${humanise(e.decision_purpose ?? 'decision')} via Decision-1`)
    if (e.choice) bits.push(`selected ${e.choice}`)
    if (e.probability !== undefined) bits.push(`probability ${(e.probability * 100).toFixed(1)}%`)
    if (e.margin !== undefined) bits.push(`margin ${(e.margin * 100).toFixed(1)} points`)
    if (e.decision_type === 'score' && e.score !== undefined) {
      const scale = e.score_max === undefined ? '' : ` / ${e.score_max}`
      const quality = e.decision_purpose === 'response_quality'
      bits.push(`${e.candidate_id ?? humanise(e.decision_question ?? (quality ? 'quality' : 'candidate'))}: ${e.score.toFixed(2)}${scale} ${quality ? 'quality' : 'fit'}`)
    }
    if (e.noul !== undefined) {
      const screening = ['input_screening', 'tool_screening', 'response_quality'].includes(e.decision_purpose ?? '')
      bits.push(`${screening ? 'safe-use' : 'appropriate-action'} probability ${(e.noul * 100).toFixed(1)}%`)
    }
    if (e.usage_measured === false) bits.push('token usage unavailable')
    return bits.join(' · ')
  }
  if (e.name === 'agent_delegated' && e.specialist) return `Handed off to the ${humanise(e.specialist)} agent`

  if (e.kind === 'guardrail') {
    if (e.detail) bits.push(e.detail)
    else if (e.action) bits.push(humanise(e.action))
    return bits.join(' · ')
  }

  if (e.kind === 'feedback') {
    // The verdict and where it came from. Never the comment: it is not allow-listed
    // server-side, and a panel that renders whatever arrives would start showing it
    // the moment somebody widened the list for an unrelated reason.
    //
    // A thumb and a five-point rating are described differently on purpose. A 3 of 5
    // is a pass because it clears the threshold, but reading it back as "marked as
    // helpful" overstates what the person said — so a graded scale reports the score
    // and where it sits, and only a yes/no question gets a yes/no word.
    if (e.scale === 'boolean' || e.score === undefined) {
      bits.push(e.label === 'fail' ? 'marked as missed' : 'marked as helpful')
    } else {
      bits.push(`rated ${e.score}`)
      bits.push(e.label === 'fail' ? 'below the bar' : 'at or above the bar')
    }
    // Not `humanise` — this sits mid-sentence, and that helper capitalises for use as a
    // label, which reads as "by End user".
    bits.push(e.actor === 'automated' ? 'automated judge' : `by ${(e.source ?? 'end user').replace(/_/g, ' ')}`)
    if (e.correlated === false) bits.push('not trace-linked')
    return bits.join(' · ')
  }

  if (e.arguments && Object.keys(e.arguments).length) {
    const args = Object.entries(e.arguments)
      .filter(([, v]) => v !== null && v !== undefined && v !== '')
      .slice(0, 4)
      .map(([k, v]) => `${k}=${short(v)}`)
      .join(', ')
    if (args) bits.push(args)
  }

  if (e.products_returned !== undefined) bits.push(`${e.products_returned} products`)
  else if (e.count !== undefined) bits.push(`${e.count} result${e.count === 1 ? '' : 's'}`)

  if (e.quantity !== undefined) bits.push(`qty ${e.quantity}`)
  if (e.item_count !== undefined) bits.push(`${e.item_count} item${e.item_count === 1 ? '' : 's'}`)
  if (e.order_total_usd !== undefined) bits.push(money(e.order_total_usd))
  else if (e.total_usd !== undefined) bits.push(money(e.total_usd))
  if (e.saved_usd !== undefined) bits.push(`${money(e.saved_usd)} off`)
  if (e.within_budget !== undefined) bits.push(e.within_budget ? 'within budget' : 'over budget')
  if (e.over_by_usd !== undefined) bits.push(`${money(e.over_by_usd)} over`)
  if (e.can_fulfil !== undefined) bits.push(e.can_fulfil ? 'in stock' : 'not enough stock')
  if (e.order_reference) bits.push(`ref ${e.order_reference}`)
  if (e.code) bits.push(e.code)
  if (e.total_tokens !== undefined && e.total_tokens > 0) bits.push(`${int(e.total_tokens)} tokens`)
  if (e.error_code) bits.push(e.error_code)

  return bits.join(' · ')
}

function short(v: unknown): string {
  if (Array.isArray(v)) return v.length > 2 ? `[${v.length}]` : `[${v.join(', ')}]`
  if (typeof v === 'object') return '{…}'
  const s = String(v)
  return s.length > 28 ? `${s.slice(0, 27)}…` : s
}
