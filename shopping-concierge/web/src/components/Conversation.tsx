import { useEffect, useRef } from 'react'
import type { FeedbackMetric, FeedbackReceipt, Message } from '../types'
import { Markdown } from './Markdown'
import { FeedbackBar } from './FeedbackBar'

interface Props {
  messages: Message[]
  busy: boolean
  currentStage: string
  rubric: FeedbackMetric[]
  rated: Set<string>
  starters: string[]
  onStart: (text: string) => void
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
 * The turn's timing, tool count and cost moved to *Details*. What it has never shown,
 * and still does not, is the model's intermediate reasoning — the brief rules that out,
 * and the server enforces it by never sending it, but the component is written to the
 * same rule so the two cannot drift apart if the payload ever grows a field.
 */
export function Conversation({
  messages, busy, currentStage, rubric, rated, starters, onStart, onRate,
}: Props) {
  const end = useRef<HTMLDivElement>(null)

  // Follow the tail as the turn progresses. `block: 'end'` rather than `scrollIntoView`
  // on the message itself, so a long reply lands with its *last* line visible.
  useEffect(() => {
    end.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, busy, currentStage])

  // Every other panel explains itself when it has nothing to show; this one did not, and
  // it is both the tallest panel and the first thing anyone sees. On load the page read
  // as half a screen of white next to three panels of helpful text. Say what to type and
  // what the other panels will do with it, then get out of the way the moment a real
  // message exists.
  //
  // The starters live here rather than above the composer, which is where they began.
  // On a desktop the difference is cosmetic. On a 390px phone the panels stack, this one
  // is `flex: 1`, and the single longest thing on the page was therefore an empty box —
  // which pushed the only tappable suggestions below the fold, so the first screen of a
  // conversational app offered nothing to do. Putting them in the empty state fills the
  // space that caused the problem with the content that fixes it.
  if (messages.length === 0) {
    return (
      <div className="panel-body flush conversation-empty" style={{ flex: 1 }}>
        <div className="starters">
          <p className="starters-lead">
            Tell the concierge what you're shopping for — add a budget, a brand or what
            you need it to do, and matches and your cart fill in beside it as the agent
            works.
          </p>
          {starters.length > 0 && (
            <>
              <p className="starters-label" id="starters-label">Or start with one of these</p>
              <ul className="starter-list" aria-labelledby="starters-label">
                {starters.map((s) => (
                  <li key={s}>
                    <button className="starter" disabled={busy} onClick={() => onStart(s)}>
                      {s}
                    </button>
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className="panel-body flush" style={{ flex: 1 }}>
      <div className="messages">
        {messages.map((m) => (
          <div key={m.id}>
            <div className={`msg msg-${m.role}`}>
              <div className={`avatar avatar-${m.role}`} aria-hidden="true">
                {m.role === 'shopper' ? 'You' : 'SC'}
              </div>
              <div className={`bubble bubble-${m.role}${m.failed ? ' bubble-failed' : ''}`}>
                {m.pending ? (
                  <span className="thinking" aria-label={currentStage || 'Working'}>
                    <span /><span /><span />
                  </span>
                ) : m.role === 'concierge' ? (
                  // Only the concierge's own words are formatted. What the shopper typed
                  // is rendered verbatim: their asterisks are asterisks, and echoing
                  // input back through a formatter is how a UI ends up disagreeing with
                  // itself about what was actually said.
                  <Markdown text={m.text} />
                ) : (
                  m.text
                )}
              </div>
            </div>

            {m.pending && currentStage && (
              <div className="msg-meta">
                <span className="chip">
                  <span className="dot dot-warn dot-pulse" />
                  {currentStage}
                </span>
              </div>
            )}

            {/*
              The timing, tool-count, token and cost chips that used to sit here are in
              *Details* now. Under one answer they are interesting; under every answer in
              a conversation they are a second, competing narrative running down the page
              — and it is the developer's narrative, not the shopper's. What replaces
              them is nothing: the rating control below is the only thing a shopper is
              being asked for, and it reads as a question now rather than as the last
              item in a row of instrumentation.
            */}

            {/*
              Only on a turn that actually completed, and never on one that failed.
              Asking somebody whether a crash met their needs collects a thumbs-down
              that says nothing the error already said, and it pollutes the regression
              dataset with turns whose defect is already known.
            */}
            {m.result && !m.pending && !m.failed && m.result.turn_id && rubric.length > 0 && (
              <FeedbackBar
                turnId={m.result.turn_id}
                rubric={rubric}
                rated={rated}
                onSubmit={onRate}
              />
            )}
          </div>
        ))}
        <div ref={end} />
      </div>
    </div>
  )
}

