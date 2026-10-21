import type { AuthInfo } from '../api'
import type { Config } from '../types'

interface Props {
  config: Config
  /** What the server said about signing in here. Null when it could not be asked. */
  auth: AuthInfo | null
  /** True while a refusal is in the way that signing in would clear. */
  locked: boolean
  busy: boolean
  cartCount: number
  onSignIn: () => void
  onSignOut: () => void
  onDetails: () => void
  onReset: () => void
}

/**
 * What the shopper needs to know before they type, and nothing else.
 *
 * This used to carry four chips: the execution mode, the planner behind it, the prompt
 * variant under test, and a separate "Simulated" badge — above a full-width banner that
 * said the same thing as the badge in a longer sentence. Every one of them was true and
 * none of them was addressed to the person buying something. "prompt: optimized" in
 * particular is the name of an experiment, and putting it on a customer's screen tells
 * them only that they are inside one.
 *
 * What survives is the single fact a shopper is entitled to before they start: nothing
 * here is a real order. The rest moved behind *Details*, where the mode still qualifies
 * every number — a latency of 6ms and a token count of zero are correct offline and
 * would be a defect live, and that distinction is kept, next to the figures it governs
 * rather than floating above the conversation.
 */
export function Header({
  config, auth, locked, busy, cartCount, onSignIn, onSignOut, onDetails, onReset,
}: Props) {
  // Whose cart this is, in the one place somebody looks to check. The id is shown only
  // when there is no name, and never the raw subject when a name exists: "signed in as
  // 4f2c…" is not an answer to the question anybody is asking.
  const who = auth?.display_name || auth?.user_id || ''
  const signedIn = !!auth?.signed_in && !locked
  // An always-reachable way back in. The gate can be dismissed, and a shopper who
  // dismisses it must not be left on a screen with no door.
  const offerSignIn = !!auth?.browser_sign_in && !signedIn

  return (
    <header className="header">
      <div className="brand">
        <div className="brand-mark" aria-hidden="true">
          <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
            <path d="M3 4h2.2l2 12.2a1.6 1.6 0 0 0 1.6 1.3h8.9a1.6 1.6 0 0 0 1.6-1.3L21 8H6.1" />
            <circle cx="9.5" cy="20.5" r="1.3" />
            <circle cx="17.5" cy="20.5" r="1.3" />
          </svg>
          {cartCount > 0 && <span className="brand-badge" aria-label={`${cartCount} in cart`}>{cartCount}</span>}
        </div>
        <div className="brand-text">
          <h1>{config.title}</h1>
          <p>Agentic commerce on Microsoft Foundry</p>
        </div>
      </div>

      <div className="header-spacer" />

      <div className="header-actions">
        {config.simulated && (
          <span className="chip chip-sim" title={config.disclaimer}>
            Demo data
          </span>
        )}

        <button className="btn btn-quiet" onClick={onDetails} title="How this session runs, what it cost, and the ids to find it in the trace">
          Details
        </button>
        <button className="btn btn-quiet" onClick={onReset} disabled={busy} title="Start a new conversation. Your orders are kept.">
          New conversation
        </button>

        {signedIn && who && (
          <span className="chip chip-who" title="The account this cart belongs to">
            {who}
          </span>
        )}
        {signedIn && !!auth?.sign_out_url && (
          <button className="btn btn-quiet" onClick={onSignOut} title="Sign out and clear this tab's conversation">
            Sign out
          </button>
        )}
        {offerSignIn && (
          <button className="btn" onClick={onSignIn}>
            Sign in
          </button>
        )}
      </div>
    </header>
  )
}
