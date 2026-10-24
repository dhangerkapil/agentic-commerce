import { useEffect, useRef, useState } from 'react'
import { Icon } from './Icon'

interface Props {
  busy: boolean
  awaitingConfirmation: boolean
  /**
   * A confirmation is outstanding and this browser does not know what became of it.
   *
   * Nothing may be sent in that state — not a rephrased confirmation, and not a
   * question either, because the planner reads the words and this side cannot tell
   * which reading it will take. `App.send` refuses these too; disabling the controls is
   * the half that says so, rather than swallowing the message and looking broken.
   */
  locked: boolean
  /** Locked because this tab's record of an earlier approval can't be read, not because a known one is unresolved. */
  unreadable?: boolean
  /**
   * Locked over a payment held, or possibly held, with no order written for it: why, as a
   * clause (`followup.PAUSE`). Empty when the lock is about an approval instead.
   */
  pause?: string
  /** The saved session is still being read back, so nothing may be sent yet. */
  restoring: boolean
  onSend: (text: string) => void
  onStop: () => void
}

export function Composer({
  busy, awaitingConfirmation, locked, unreadable = false, pause = '', restoring, onSend, onStop,
}: Props) {
  const [text, setText] = useState('')
  const box = useRef<HTMLTextAreaElement>(null)

  // Grow with the message, up to the cap in the stylesheet. Reset to `auto` first or the
  // height only ever ratchets upwards as text is deleted.
  useEffect(() => {
    const el = box.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 168)}px`
  }, [text])

  // Not while locked: the one control that does anything then is the check in the block
  // above, and pulling focus down here would steer the shopper to the box that is
  // refusing them.
  useEffect(() => {
    if (!busy && !locked && !restoring) box.current?.focus()
  }, [busy, locked, restoring])

  function send() {
    const t = text.trim()
    if (!t || busy || locked || restoring) return
    onSend(t)
    setText('')
  }

  return (
    <div className="composer">
      {/*
        The starters are in the empty conversation panel, never here: offering "show me
        laptops under $1,200" beside a live "shall I place this order?" invites a reflex
        click that answers the question with a change of subject. `awaitingConfirmation`
        remains because the placeholder below is the other half of saying so.
      */}
      <div className={`composer-shell${locked ? ' is-locked' : ''}`}>
        <label className="sr-only" htmlFor="composer-input">Message the shopping concierge</label>
        <textarea
          id="composer-input"
          ref={box}
          value={text}
          rows={1}
          disabled={busy || locked || restoring}
          placeholder={
            // `locked` first. It and `awaitingConfirmation` can both be true — the
            // pending confirmation is still in `last` after the reply is lost — and in
            // that case inviting a "yes" is exactly the wrong thing to say.
            locked
              ? unreadable
                ? "Paused until this tab's approval record can be read…"
                : pause
                  ? 'Paused until this payment is settled…'
                  : 'Paused until we know what happened to your last confirmation…'
              : restoring
                ? 'Restoring your conversation…'
                : awaitingConfirmation
                  ? 'Reply "yes" to place the order, or tell me what to change…'
                  : 'What are you shopping for? Add a budget, a brand or what you need it to do…'
          }
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            // Enter sends; Shift+Enter is a newline. A multi-line brief is a normal thing
            // to type here, so the newline has to remain reachable.
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault()
              send()
            }
          }}
        />
        {/* Stop closes this browser's connection. Work the planner has already
            dispatched carries on without anyone listening to it, and the title says so. */}
        {busy ? (
          <button
            type="button"
            className="btn btn-danger composer-btn"
            onClick={onStop}
            title="Stop listening to this turn. Work the concierge has already started is not withdrawn."
          >
            <Icon name="stop" size={16} /> Stop
          </button>
        ) : (
          <button
            type="button"
            className="btn btn-primary composer-btn"
            onClick={send}
            disabled={locked || restoring || !text.trim()}
            title={locked
              ? unreadable
                ? "Paused until this tab's approval record can be read."
                : pause ? 'Paused until this payment is settled.' : 'Paused until the outstanding confirmation is settled.'
              : restoring ? 'Restoring your conversation…' : undefined}
          >
            <Icon name="send" size={16} /> Send
          </button>
        )}
      </div>

      <p className="composer-hint">
        {locked
          ? unreadable
            ? "Paused: this tab can't read its record of an earlier approval. "
              + 'Reading the record again, above, sends nothing.'
            : pause
              ? `Paused: ${pause}`
              : 'Paused: a confirmation is outstanding and this page does not know what became of it. '
                + 'Use the check above — it only reads your cart back, and orders nothing.'
          : <>
              <Icon name="lock" size={12} /> Nothing is ordered without your explicit approval
              <span className="composer-keys"> · Enter to send · Shift+Enter for a new line</span>
            </>}
      </p>
    </div>
  )
}
