import { useState } from 'react'
import type { FeedbackMetric, FeedbackReceipt } from '../types'

interface Props {
  turnId: string
  /** The rubric the server served. Never hard-coded here — see `FeedbackMetric`. */
  rubric: FeedbackMetric[]
  /** `"<turn_id>:<metric>"` keys already rated, so a reload repaints instead of re-asking. */
  rated: Set<string>
  onSubmit: (input: {
    turnId: string
    metric: string
    score: number
    comment?: string
  }) => Promise<FeedbackReceipt>
}

/**
 * The feedback control, under one concierge reply.
 *
 * This is the point where a human judgement enters the system, and almost every design
 * decision here is about making that judgement cheap to give and honest once given.
 *
 * Thumbs are one click and commit immediately, because a control that demands a reason
 * before it will accept a verdict collects opinions only from people with time — which
 * is a biased sample of exactly the population whose opinion matters. The comment box
 * appears *after* a thumbs-down, optional, already recorded: the rating is safe whether
 * or not anybody finishes typing.
 *
 * Nothing here decides what a score means. The scale, the bounds and the passing
 * threshold all arrive from the server, which is the same definition it validates
 * against and writes into the trace annotation.
 */
export function FeedbackBar({ turnId, rubric, rated, onSubmit }: Props) {
  const turnMetric = rubric.find((m) => m.scope === 'turn')
  const sessionMetric = rubric.find((m) => m.scope === 'session')

  const [receipt, setReceipt] = useState<FeedbackReceipt | null>(null)
  const [comment, setComment] = useState('')
  const [commentSent, setCommentSent] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [expanded, setExpanded] = useState(false)

  if (!turnMetric) return null

  // A turn already rated in an earlier page load. The server is the memory here; this
  // component holds none across a reload, which is why the state is read rather than
  // assumed.
  const alreadyRated = rated.has(`${turnId}:${turnMetric.name}`)
  const verdict = receipt?.label ?? (alreadyRated ? 'recorded' : '')

  async function rate(metric: string, score: number, text?: string) {
    setBusy(true)
    setError('')
    try {
      const r = await onSubmit({ turnId, metric, score, comment: text })
      if (metric === turnMetric!.name) setReceipt(r)
      return r
    } catch (err) {
      setError((err as Error)?.message?.slice(0, 160) ?? 'could not record that')
      return null
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="feedback">
      {!verdict ? (
        <>
          <span className="feedback-q">{turnMetric.question}</span>
          <button
            type="button"
            className="feedback-btn"
            disabled={busy}
            aria-label="Yes, that helped"
            title="Yes, that helped"
            onClick={() => void rate(turnMetric.name, turnMetric.max)}
          >
            <ThumbUp />
          </button>
          <button
            type="button"
            className="feedback-btn"
            disabled={busy}
            aria-label="No, that missed"
            title="No, that missed"
            onClick={() => void rate(turnMetric.name, turnMetric.min)}
          >
            <ThumbDown />
          </button>
        </>
      ) : (
        <span className={`chip ${verdict === 'fail' ? 'chip-warn' : 'chip-ok'}`}>
          {verdict === 'fail' ? 'Marked as missed' : 'Marked as helpful'}
          {receipt && !receipt.correlated && (
            // Said plainly rather than hidden. The score counted; what was lost is the
            // jump from the portal to this turn's trace, and an operator reading the
            // annotation later needs to know which of the two they are looking at.
            <span className="feedback-note" title="The turn had aged out of the live window before this arrived, so the annotation is not attached to its trace.">
              {' '}· not trace-linked
            </span>
          )}
        </span>
      )}

      {receipt?.label === 'fail' && !commentSent && (
        <div className="feedback-comment">
          <label htmlFor={`fb-${turnId}`} className="feedback-q">
            What went wrong? (optional)
          </label>
          <textarea
            id={`fb-${turnId}`}
            rows={2}
            maxLength={1000}
            value={comment}
            placeholder="It suggested hotels outside my budget…"
            onChange={(e) => setComment(e.target.value)}
          />
          <div className="feedback-actions">
            <button
              type="button"
              className="btn btn-sm"
              disabled={busy || !comment.trim()}
              onClick={async () => {
                // Re-submitted as a second annotation rather than an edit. Foundry
                // appends annotations and keeps the history; a comment arriving after a
                // verdict is a *later* judgement by the same person, and rewriting the
                // first one would quietly destroy the sequence.
                const r = await rate(turnMetric.name, turnMetric.min, comment.trim())
                if (r) setCommentSent(true)
              }}
            >
              Send
            </button>
            <button type="button" className="btn btn-sm btn-quiet" onClick={() => setCommentSent(true)}>
              Skip
            </button>
          </div>
        </div>
      )}

      {commentSent && <span className="feedback-note">Thanks — that is on the trace.</span>}

      {sessionMetric && verdict && (
        <>
          <button
            type="button"
            className="feedback-more"
            onClick={() => setExpanded((v) => !v)}
            aria-expanded={expanded}
          >
            {expanded ? 'Hide' : 'Rate the trip plan'}
          </button>
          {expanded && (
            <Stars
              metric={sessionMetric}
              disabled={busy}
              onPick={(score) => void rate(sessionMetric.name, score)}
            />
          )}
        </>
      )}

      {error && <span className="feedback-error">{error}</span>}
    </div>
  )
}

/**
 * A whole-number scale, rendered from the server's own bounds.
 *
 * `min`..`max` rather than a literal five, because the scale is configuration. The
 * server rejects fractional scores on an ordinal scale, so there are no half stars —
 * a control that let someone express 3.5 and then refused to record it would be worse
 * than one that never offered it.
 */
function Stars({
  metric, disabled, onPick,
}: { metric: FeedbackMetric; disabled: boolean; onPick: (score: number) => void }) {
  const [hover, setHover] = useState(0)
  const [picked, setPicked] = useState(0)
  const values: number[] = []
  for (let v = metric.min; v <= metric.max; v += 1) values.push(v)

  if (picked) {
    return (
      <span className="feedback-note">
        {picked} of {metric.max} — recorded.
      </span>
    )
  }

  return (
    <span className="stars" role="group" aria-label={metric.question}>
      <span className="feedback-q">{metric.question}</span>
      {values.map((v) => (
        <button
          key={v}
          type="button"
          className={`star${(hover || 0) >= v ? ' star-lit' : ''}`}
          disabled={disabled}
          aria-label={`${v} of ${metric.max}`}
          onMouseEnter={() => setHover(v)}
          onMouseLeave={() => setHover(0)}
          onClick={() => {
            setPicked(v)
            onPick(v)
          }}
        >
          ★
        </button>
      ))}
    </span>
  )
}

function ThumbUp() {
  return (
    <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="currentColor">
      <path d="M6.3 14H4V6.6h2.3l2.9-5A1.4 1.4 0 0 1 11.6 3l-.7 3.2h2.6a1.4 1.4 0 0 1 1.4 1.7l-1 4.4A1.9 1.9 0 0 1 12 14H6.3ZM1 6.6h2V14H1a.6.6 0 0 1-.6-.6V7.2A.6.6 0 0 1 1 6.6Z" />
    </svg>
  )
}

function ThumbDown() {
  return (
    <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="currentColor">
      <path d="M9.7 2H12a1.9 1.9 0 0 1 1.9 1.5l1 4.4A1.4 1.4 0 0 1 13.5 9.6h-2.6l.7 3.2a1.4 1.4 0 0 1-2.4 1.2l-2.9-5H4V2h5.7ZM1 2h2v7.4H1a.6.6 0 0 1-.6-.6V2.6A.6.6 0 0 1 1 2Z" />
    </svg>
  )
}
