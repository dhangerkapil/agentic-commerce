import type { AuthInfo } from '../api'
import type { Config } from '../types'
import { Icon } from './Icon'

interface Props {
  config: Config
  /** What the server said about signing in here. Null when it could not be asked. */
  auth: AuthInfo | null
  /** True while a refusal is in the way that signing in would clear. */
  locked: boolean
  busy: boolean
  cartCount: number
  /** Whether the agent console slide-over is open, on screens too narrow to dock it. */
  consoleOpen: boolean
  /** Why *New conversation* is unavailable, or `''`: an unresolved approval holds it. */
  resetBlocked: string
  onToggleConsole: () => void
  onSignIn: () => void
  onSignOut: () => void
  onDetails: () => void
  onReset: () => void
}

/**
 * The app bar: what this is, how it is running, and the few controls that are not part
 * of the conversation.
 *
 * The pills state facts about the build — live or offline, how many agents, whether
 * Decision-1 is on — and never a deployment, model version or prompt variant: those are
 * the presenter's details and live behind *Details*. The test-payments chip is the one fact
 * every shopper is owed before they start: no real money moves. It is worded as a mode
 * rather than a warning, and carries the full disclaimer, what is generated and where the
 * approved total goes, on hover and on keyboard focus rather than in a banner.
 */
export function Header({
  config, auth, locked, busy, cartCount, consoleOpen, resetBlocked, onToggleConsole, onSignIn, onSignOut, onDetails, onReset,
}: Props) {
  // Whose cart this is, in the one place somebody looks to check. The id is shown only
  // when there is no name, and never the raw subject when a name exists.
  const who = auth?.display_name || auth?.user_id || ''
  const signedIn = !!auth?.signed_in && !locked
  // An always-reachable way back in. The gate can be dismissed, and a shopper who
  // dismisses it must not be left on a screen with no door.
  const offerSignIn = !!auth?.browser_sign_in && !signedIn
  const live = config.mode === 'live'

  return (
    <header className="appbar">
      <div className="brand">
        <div className="brand-tile" aria-hidden="true">
          <Icon name="cart" size={20} strokeWidth={2} />
          {cartCount > 0 && <span className="brand-badge">{cartCount}</span>}
        </div>
        <div className="brand-text">
          <h1>{config.title || 'Shopping Concierge'}</h1>
          <p>Trusted agentic commerce on Microsoft Foundry</p>
        </div>
        {cartCount > 0 && <span className="sr-only">{cartCount} in your cart</span>}
      </div>

      <ul className="pills" aria-label="How this build runs">
        <li className={`pill ${live ? 'pill-live' : 'pill-offline'}`}>
          <span className="pill-dot" aria-hidden="true" />
          {live ? 'Live' : 'Offline'}
        </li>
        {config.multi_agent && (
          <li className="pill pill-agents" title="A coordinator and four specialists">
            <Icon name="hub" size={14} /> 5 agents
          </li>
        )}
        {config.decision_model && (
          <li className="pill pill-d1" title="Numeric routing, ranking and action checks">
            <Icon name="decision" size={14} /> Decision-1
          </li>
        )}
        {config.simulated && (
          <li className="pill pill-test">
            <span
              className="tip"
              tabIndex={0}
              aria-describedby="test-payments-tip"
              onKeyDown={(e) => { if (e.key === 'Escape') e.currentTarget.blur() }}
            >
              <Icon name="card" size={14} /> Test payments
              <span role="tooltip" id="test-payments-tip" className="tip-body">{config.disclaimer}</span>
            </span>
          </li>
        )}
      </ul>

      <div className="appbar-actions">
        <button
          type="button"
          className="bar-btn bar-console"
          onClick={onToggleConsole}
          aria-expanded={consoleOpen}
          aria-controls="pane-agents"
        >
          <Icon name="pulse" size={16} />
          <span>Agent console</span>
          {busy && <span className="bar-live" aria-hidden="true" />}
        </button>
        <button
          type="button"
          className="bar-btn"
          onClick={onDetails}
          title="How this session runs, what it cost, and the ids to find it in the trace"
        >
          <Icon name="list" size={16} />
          <span>Details</span>
        </button>
        <button
          type="button"
          className="bar-btn"
          onClick={onReset}
          disabled={busy || !!resetBlocked}
          title={resetBlocked || 'Start a new conversation. Your orders are kept.'}
        >
          <Icon name="compose" size={16} />
          <span>New conversation</span>
        </button>

        {signedIn && who && (
          <span className="bar-who" title="The account this cart belongs to">
            <Icon name="user" size={14} /> {who}
          </span>
        )}
        {signedIn && !!auth?.sign_out_url && (
          <button type="button" className="bar-btn" onClick={onSignOut} title="Sign out and clear this tab's conversation">
            <span>Sign out</span>
          </button>
        )}
        {offerSignIn && (
          <button type="button" className="bar-btn bar-btn-primary" onClick={onSignIn}>
            <span>Sign in</span>
          </button>
        )}
      </div>
    </header>
  )
}
