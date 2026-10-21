import { useEffect, useRef, type ReactNode } from 'react'
import type { AuthInfo } from '../api'
import type { AuthFailure } from '../auth'
import { canSignIn } from '../auth'
import { useDialog } from '../dialog'

interface Props {
  kind: AuthFailure
  /** The server's own sentence. Shown, not paraphrased — but never on its own. */
  detail: string
  auth: AuthInfo | null
  onSignIn: () => void
  onRetry: () => void
  /**
   * Leave the refused session behind and start one this caller owns.
   *
   * Distinct from `onRetry` on purpose. Retrying a 403 asks for the same thing that was
   * just refused and gets the same answer, which is how *Back to my own trips* became a
   * button that did nothing but reopen itself.
   */
  onOwn: () => void
  /**
   * Rendered over a working app rather than instead of one. Set when the session ran
   * out mid-conversation: the trip on screen is still the traveller's, so this covers
   * it rather than replacing it, and dismissing leaves everything where it was.
   */
  overlay?: boolean
  onDismiss?: () => void
}

/**
 * What a person sees when the API will not answer, and what they can do about it.
 *
 * This replaces a screen that said "Cannot reach the API" over the server's raw 401 and
 * then advised starting a local Python process. Every word of that was addressed to a
 * developer and it was shown to customers, who had no local Python, no dev proxy, and
 * no way to sign in — the one thing that would have fixed it. The deployed app was
 * reachable, authenticating correctly, and completely unusable.
 *
 * So the six states below exist as six, not one. The useful distinction is not the
 * status code; it is whether there is something the reader can do:
 *
 *   - `anonymous` and `expired` have an action, and it is the same action with a
 *     different promise attached — one starts, the other resumes.
 *   - `denied` has an action that is not signing in again as the same person.
 *   - `unavailable` is worth retrying; the other two are not, and do not offer it.
 *
 * The server's sentence is kept, under *Technical detail*. It is the thing an operator
 * asks for first and the thing a customer should not have to read, which is exactly
 * what a closed `<details>` is for.
 */
export function AuthGate({
  kind, detail, auth, onSignIn, onRetry, onOwn, overlay = false, onDismiss,
}: Props) {
  const copy = COPY[kind]
  const offerSignIn = canSignIn(kind, auth)
  const first = useRef<HTMLButtonElement>(null)

  // Focus the thing to do, not the panel. On the full-screen form there is no dialog
  // trap to place focus for us, and a keyboard user otherwise starts at the top of the
  // document with the one button on screen several tabs away.
  useEffect(() => {
    if (!overlay) first.current?.focus()
  }, [overlay])

  const actions = (
    <div className="auth-gate-actions">
      {offerSignIn && (
        <button className="btn" ref={first} onClick={onSignIn}>
          {kind === 'expired' ? 'Sign in again' : 'Sign in'}
        </button>
      )}
      {/* Never rendered beside the sign-in button — `canSignIn` is true only for the
          two kinds signing in actually fixes — so `first` is unambiguous. */}
      {kind === 'unavailable' && (
        <button className="btn" ref={first} onClick={onRetry}>Try again</button>
      )}
      {/* Not `onRetry`: asking again for the session that was just refused returns the
          same 403 and puts this panel straight back up. This starts a session belonging
          to whoever is signed in, and deliberately sends nothing at all about the other
          one on the way — a reset aimed at an id that is not yours is still an attempt
          to destroy somebody else's conversation. */}
      {kind === 'denied' && (
        <button className="btn" ref={first} onClick={onOwn}>Back to my own trips</button>
      )}
      {overlay && onDismiss && (
        <button className="btn btn-quiet" onClick={onDismiss}>
          Keep reading
        </button>
      )}
    </div>
  )

  const body = (
    <>
      <h1 className="auth-gate-title" id="auth-gate-title">{copy.title}</h1>
      <p className="auth-gate-body">{copy.body}</p>
      {actions}
      {detail && (
        <details className="auth-gate-detail">
          <summary>Technical detail</summary>
          <p>{detail}</p>
          {auth && (
            <p className="auth-gate-meta">
              Identity mode: {auth.mode}
              {auth.identity_verified ? ' (callers are verified)' : ' (callers are not verified)'}
            </p>
          )}
        </details>
      )}
      {import.meta.env.DEV && (
        <p className="auth-gate-dev">
          Running from the dev server: the API is a separate process. Start it with
          {' '}<code>python -m travel_concierge.api</code>, or check that the Vite proxy
          points at the right port.
        </p>
      )}
    </>
  )

  if (!overlay) {
    return (
      <div className="boot">
        <section className="auth-gate" role="alert" aria-labelledby="auth-gate-title">
          {body}
        </section>
      </div>
    )
  }
  return <GateDialog onClose={onDismiss ?? onRetry}>{body}</GateDialog>
}

/**
 * The same panel, over the app.
 *
 * Split out because `useDialog` must not run on the full-screen form: there is nothing
 * behind it to make inert and nothing to give focus back to, and hooks cannot be called
 * conditionally.
 */
function GateDialog({ onClose, children }: { onClose: () => void; children: ReactNode }) {
  const { panel, scrim } = useDialog(onClose)
  return (
    <>
      <div className="drawer-scrim" ref={scrim} onClick={onClose} />
      <section
        className="auth-gate auth-gate-over"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="auth-gate-title"
        tabIndex={-1}
        ref={panel}
      >
        {children}
      </section>
    </>
  )
}

const COPY: Record<AuthFailure, { title: string; body: string }> = {
  anonymous: {
    title: 'Sign in to plan a trip',
    body:
      'Every itinerary here belongs to the traveller who made it, so the concierge '
      + 'needs to know who you are before it can start one.',
  },
  // Says what the server actually holds, which is the trip and not the conversation.
  // The previous wording — "nothing has been lost … exactly as you left it" — promised
  // a restoration no part of this system performs: signing in is a full-page navigation,
  // the transcript only ever existed in the tab, and a confirmation waiting for an
  // answer is produced by a turn and never stored. People came back to an empty panel
  // having been told, in the same breath, that they would not.
  expired: {
    title: 'Your sign-in has expired',
    body:
      'Your trip is saved against your account and will be here when you get back. '
      + 'Signing in reloads the page, so the conversation itself starts fresh.',
  },
  denied: {
    title: 'That trip belongs to a different account',
    body:
      'You are signed in, but this itinerary was saved by somebody else, so it is not '
      + 'yours to open. Signing in again as you will not change that.',
  },
  // This is the state the app selects when `/api/auth` itself could not be read, which
  // is precisely when it has no idea whether the sign-in is fine. It used to say so
  // anyway, and to add that nothing had been booked — a claim about a server that had
  // just declined to say anything at all.
  unavailable: {
    title: 'The concierge is not answering',
    body:
      'The service did not respond, so there is nothing to read here and nothing this '
      + 'page can tell you about the state of your trip. This is usually brief.',
  },
  misconfigured: {
    title: 'This deployment cannot identify callers',
    body:
      'The service is running but is not configured to work out who anybody is, so it '
      + 'is refusing every request rather than guessing. No sign-in will help; an '
      + 'operator has to correct the configuration.',
  },
  'no-browser-sign-in': {
    title: 'This deployment expects an access token',
    body:
      'It is configured to accept a token issued to a client application rather than a '
      + 'sign-in completed in a browser, and a browser has no way to obtain one here. '
      + 'Use a client that holds a token, or ask an operator to enable browser sign-in.',
  },
}
