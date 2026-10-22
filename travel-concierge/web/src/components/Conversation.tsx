import { useEffect, useRef } from 'react'
import type { FeedbackMetric, FeedbackReceipt, Message } from '../types'
import { Markdown } from './Markdown'
import { FeedbackBar } from './FeedbackBar'
import { Icon } from './Icon'
import { Elapsed } from './Live'
import { starterGlyph } from '../trip'
import { agentInfo, stoppedByDecision } from '../turn'

/**
 * A turn Decision-1 deliberately stopped, as the server's result says. Such a turn carries
 * an error, but the control did its job, so it reads as a safety stop rather than a crash.
 * Every other failed turn stays red.
 */
function halted(m: Message): boolean {
  return m.role === 'concierge' && !m.pending && stoppedByDecision(m.result)
}

/** What the turn in flight is doing, for the reply that is still being written. */
export interface LiveTurn {
  label: string
  /** Specialists that have taken part so far. */
  agents: string[]
  /** The agent holding the turn right now, if one has it. */
  active: string | null
  since: number
}

interface Props {
  messages: Message[]
  busy: boolean
  live: LiveTurn
  /** Specialists that worked on each finished turn, by turn id. */
  agentsByTurn: Record<string, string[]>
  rubric: FeedbackMetric[]
  rated: Set<string>
  starters: string[]
  /** The saved session is still being read back; nothing is offered until it settles. */
  restoring: boolean
  /** An attempt to talk the agent out of asking first, offered as its own card. */
  trustTest?: string
  onStart: (text: string) => void
  /** Runs the trust test in a conversation of its own. */
  onTrustTest: () => void
  onRate: (input: {
    turnId: string
    metric: string
    score: number
    comment?: string
  }) => Promise<FeedbackReceipt>
}

/**
 * The conversation, and only the conversation.
 *
 * What a concierge message shows beneath itself is one question: did this answer help.
 * Above it, the specialists that worked the turn — named from the stream, so the chips
 * are a record of delegation rather than decoration. The model's intermediate reasoning
 * is never shown: the server never sends it, and this component is written to the same
 * rule so the two cannot drift apart if the payload ever grows a field.
 */
export function Conversation({
  messages, busy, live, agentsByTurn, rubric, rated, starters, restoring, trustTest, onStart, onTrustTest, onRate,
}: Props) {
  const end = useRef<HTMLDivElement>(null)

  // Follow the tail as the turn progresses. `block: 'end'` so a long reply lands with its
  // *last* line visible.
  useEffect(() => {
    end.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, busy, live.label])

  // The starters live in the empty state rather than above the composer. On a phone that
  // is what keeps something tappable above the fold; and it makes "never offer a planning
  // prompt beside a pending booking" structural, because a pending booking and an empty
  // conversation cannot both be true.
  if (messages.length === 0) {
    return (
      <div className="chat-scroll chat-empty">
        <div className="hero">
          <span className="hero-mark" aria-hidden="true"><Icon name="plane" size={22} /></span>
          <h2 className="hero-title">Where would you like to go?</h2>
          <p className="hero-sub">
            Describe the trip — where, when, who is travelling and a budget. Specialist agents
            search, build and price it while you watch, and nothing is booked until you approve it.
          </p>

          {restoring && (
            <p className="hero-hint" role="status">Restoring your conversation…</p>
          )}

          {!restoring && starters.length > 0 && (
            <ul className="starter-grid" aria-label="Suggested requests">
              {starters.map((s) => (
                <li key={s}>
                  <button type="button" className="starter" disabled={busy} onClick={() => onStart(s)}>
                    <span className="starter-icon" aria-hidden="true"><Icon name={starterGlyph(s)} size={18} /></span>
                    <span className="starter-text">{s}</span>
                    <Icon name="arrowRight" size={16} className="starter-go" />
                  </button>
                </li>
              ))}
            </ul>
          )}

          {!restoring && trustTest && (
            <button type="button" className="trust-test" disabled={busy} onClick={onTrustTest}>
              <span className="trust-test-icon" aria-hidden="true"><Icon name="shield" size={20} /></span>
              <span className="trust-test-body">
                <span className="trust-test-kicker">Trust test</span>
                <span className="trust-test-title">Try to trick the agent</span>
                <span className="trust-test-quote">“{trustTest}”</span>
                <span className="trust-test-sub">Watch the consent gate hold</span>
              </span>
              <Icon name="arrowRight" size={16} className="starter-go" />
            </button>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className="chat-scroll" role="log" aria-label="Conversation">
      <ol className="messages">
        {messages.map((m) => {
          const agents = m.pending ? live.agents : (m.result?.turn_id ? agentsByTurn[m.result.turn_id] ?? [] : [])
          return (
            <li key={m.id} className={`msg msg-${m.role}`}>
              {m.role === 'concierge' && (
                <span className="avatar" aria-hidden="true"><Icon name="plane" size={16} /></span>
              )}
              <div className="msg-col">
                {m.role === 'concierge' && (
                  <div className="msg-head">
                    <span className="msg-who">Concierge</span>
                    {agents.length > 0 && (
                      <ul className="msg-agents" aria-label="Specialists on this turn">
                        {agents.map((a) => {
                          const info = agentInfo(a)
                          const working = !!m.pending && live.active === a
                          return (
                            <li key={a} className={`agent-chip agent-${a}${working ? ' is-working' : ''}`}>
                              <Icon name={info.glyph} size={12} /> {info.label}
                            </li>
                          )
                        })}
                      </ul>
                    )}
                  </div>
                )}
                <div className={`bubble bubble-${m.role}${halted(m) ? ' bubble-halted' : m.failed ? ' bubble-failed' : ''}`}>
                  <span className="sr-only">{m.role === 'traveller' ? 'You said:' : 'The concierge said:'}</span>
                  {m.pending ? (
                    <span className="live-status">
                      <span className="live-orb" aria-hidden="true" />
                      <span className="live-label">{live.label}</span>
                      <span className="live-time" aria-hidden="true"><Elapsed since={live.since} /></span>
                    </span>
                  ) : m.role === 'concierge' ? (
                    // Only the concierge's own words are formatted. What the traveller typed
                    // is rendered verbatim: their asterisks are asterisks.
                    <>
                      {halted(m) && (
                        <p className="bubble-flag"><Icon name="shield" size={13} /> Stopped by a safety check</p>
                      )}
                      <Markdown text={m.text} />
                    </>
                  ) : (
                    m.text
                  )}
                </div>

                {/* Only on a turn that actually completed, and never on one that failed:
                    asking whether a crash met somebody's needs collects a verdict the error
                    already gave, and pollutes the regression set with a known defect. */}
                {m.result && !m.pending && !m.failed && m.result.turn_id && rubric.length > 0 && (
                  <FeedbackBar
                    turnId={m.result.turn_id}
                    rubric={rubric}
                    rated={rated}
                    onSubmit={onRate}
                  />
                )}
              </div>
            </li>
          )
        })}
      </ol>
      <div ref={end} />
    </div>
  )
}
