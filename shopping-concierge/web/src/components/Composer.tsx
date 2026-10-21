import { useEffect, useRef, useState } from 'react'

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
  onSend: (text: string) => void
  onStop: () => void
}

export function Composer({ busy, awaitingConfirmation, locked, onSend, onStop }: Props) {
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
    if (!busy && !locked) box.current?.focus()
  }, [busy, locked])

  function send() {
    const t = text.trim()
    if (!t || busy || locked) return
    onSend(t)
    setText('')
  }

  return (
    <div className="composer">
      {/*
        The starters used to sit here, behind an `!awaitingConfirmation` guard: they are
        browsing prompts — "show me laptops under $1,200" — and offering one beside a live
        "shall I place this order?" is an invitation to click by reflex and have the
        question answered by a change of subject. They are in the empty conversation panel
        now (see `Conversation` for why the position is not cosmetic), which makes that
        guard structural rather than conditional — a pending checkout and an empty
        conversation cannot both be true. The confirmation still has to be answered
        deliberately or not at all; `awaitingConfirmation` remains, because the placeholder
        below is the other half of saying so.
      */}
      <div className="composer-row">
        <label className="sr-only" htmlFor="composer-input">Message the shopping concierge</label>
        <textarea
          id="composer-input"
          ref={box}
          value={text}
          disabled={busy || locked}
          placeholder={
            // `locked` first. It and `awaitingConfirmation` can both be true — the
            // pending confirmation is still in `last` after the reply is lost — and in
            // that case inviting a "yes" is exactly the wrong thing to say.
            locked
              ? 'Paused until we know what happened to your last confirmation…'
              : awaitingConfirmation
                ? 'Reply "yes" to place the order, or tell me what to change…'
                : 'What are you shopping for? Add a budget, a brand or what you need it to do…'
          }
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            // Enter sends; Shift+Enter is a newline. A multi-line brief — "under $300",
            // "noise cancelling", "must last a 10 hour flight" on separate lines — is a
            // normal thing to type here, so the newline has to remain reachable.
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault()
              send()
            }
          }}
        />
        {/* The Stop title used to say the server stops the work. It says no such thing:
            this closes the connection, and work the planner has already dispatched
            carries on without anyone listening to it. */}
        {busy ? (
          <button className="btn btn-danger" onClick={onStop} title="Stop listening to this turn. Work the concierge has already started is not withdrawn.">
            Stop
          </button>
        ) : (
          <button
            className="btn"
            onClick={send}
            disabled={locked || !text.trim()}
            title={locked ? 'Paused until the outstanding confirmation is settled.' : undefined}
          >
            Send
          </button>
        )}
      </div>

      <p className="composer-hint">
        {locked
          ? 'Paused: a confirmation is outstanding and this page does not know what became of it. '
            + 'Use the check above — it only reads your cart back, and orders nothing.'
          : 'Enter to send · Shift+Enter for a new line · nothing is ordered without your explicit confirmation'}
      </p>
    </div>
  )
}
