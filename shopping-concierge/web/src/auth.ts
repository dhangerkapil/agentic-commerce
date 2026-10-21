/**
 * Signing in, and telling apart the four different reasons a request can be refused.
 *
 * None of the sign-in happens here. The ingress in front of this container runs the
 * whole login and this module navigates to it; what this file actually owns is the
 * question the UI used to get wrong — *which* failure a 401 is, and therefore what a
 * person can do about it.
 *
 * The distinction the browser cannot make on its own is between never having signed in
 * and having been signed in until a moment ago. Both are a 401 with the same body. They
 * are a different sentence and, more importantly, a different promise: "sign in to
 * start" against "nothing has been lost, sign in again". So one bit is remembered
 * locally — that this browser profile has completed a sign-in here at least once. It is
 * not a credential, it grants nothing, and the server never reads it.
 */

import type { AuthInfo } from './api'

/**
 * Why a request was refused, in the terms a person can act on.
 *
 * `anonymous`
 *     Nobody is signed in, and this browser has never been. Offer the sign-in.
 * `expired`
 *     This browser was signed in. The session has run out. Offer it again, and say
 *     that the work is still there.
 * `denied`
 *     Signed in, as somebody who may not have this. Not recoverable by signing in
 *     again as the same person, so do not offer that as if it were.
 * `unavailable`
 *     The API did not answer, or answered something that is not about identity.
 * `misconfigured`
 *     The deployment cannot identify callers at all. No credential helps; an operator
 *     has to change the configuration.
 * `no-browser-sign-in`
 *     Identity is required and this deployment has no sign-in a browser can complete —
 *     `bearer` mode expects a token the caller already holds. Offering a button here
 *     would be offering one that cannot work.
 */
export type AuthFailure =
  | 'anonymous'
  | 'expired'
  | 'denied'
  | 'unavailable'
  | 'misconfigured'
  | 'no-browser-sign-in'

/** Namespaced like the session keys, so both solutions can share a browser profile. */
const SEEN_KEY = 'ac-shopping.signed-in'

/** Remember, or forget, that a sign-in has succeeded in this browser. */
export function rememberSignedIn(): void {
  try {
    localStorage.setItem(SEEN_KEY, '1')
  } catch {
    /* Private browsing with storage denied. The cost is that an expired session reads
       as a first visit, which is a worse sentence and not a broken page. */
  }
}

export function forgetSignedIn(): void {
  try {
    localStorage.removeItem(SEEN_KEY)
  } catch {
    /* As above. */
  }
}

export function hasSignedInBefore(): boolean {
  try {
    return localStorage.getItem(SEEN_KEY) === '1'
  } catch {
    return false
  }
}

/**
 * What was on screen when this browser left for the identity provider.
 *
 * Signing in is a full-page navigation. The tab goes to the ingress, through the
 * provider, and comes back to a *new* copy of this application with no memory of the
 * conversation it interrupted. The session id survives because it lives in
 * `sessionStorage`; the transcript and any confirmation waiting for an answer do not,
 * because they were only ever in memory and the server keeps neither — `/api/session`
 * returns the cart and the products, not the conversation and not a pending approval.
 *
 * So this records what is about to go, as a count and a flag and never as content, and
 * the app on the other side reads it once in order to say so. It restores nothing: no
 * client-side note can bring back an approval the server never held. An honest sentence
 * about the gap is worth more than copy promising there is not one, which is what the
 * expiry screen used to say.
 */
export interface Interrupted {
  /** A confirmation was waiting for an answer when the sign-in started. */
  awaitingConfirmation: boolean
  /** How many messages were on screen. Zero is the ordinary, silent case. */
  messages: number
}

const INTERRUPTED_KEY = 'ac-shopping.interrupted'

export function noteInterrupted(what: Interrupted): void {
  try {
    sessionStorage.setItem(INTERRUPTED_KEY, JSON.stringify(what))
  } catch {
    /* Storage denied. The notice is lost; nothing else is. */
  }
}

/**
 * Read the note and clear it in the same breath.
 *
 * It describes one round trip rather than a standing state, so leaving it behind would
 * make the next reload — days later, a different cart — reopen a notice about a
 * conversation nobody remembers.
 */
export function takeInterrupted(): Interrupted | null {
  try {
    const raw = sessionStorage.getItem(INTERRUPTED_KEY)
    sessionStorage.removeItem(INTERRUPTED_KEY)
    if (!raw) return null
    const v = JSON.parse(raw) as Partial<Interrupted>
    return {
      awaitingConfirmation: !!v.awaitingConfirmation,
      messages: typeof v.messages === 'number' ? v.messages : 0,
    }
  } catch {
    return null
  }
}

/**
 * Which failure this is.
 *
 * Takes the status and the server's own error code rather than an exception, so that
 * the same decision covers a failed fetch and a failed stream — the two arrive as
 * different objects and must not be classified by two different rules.
 */
export function classify(status: number, code: string, info: AuthInfo): AuthFailure {
  if (status === 403) return 'denied'
  // 503 with this code is the process refusing to resolve anyone because `AC_AUTH_MODE`
  // is not a mode. It is reported separately because retrying and signing in are both
  // useless, and saying "try again" to somebody would be wasting their time.
  if (code === 'auth_misconfigured') return 'misconfigured'
  if (status !== 401) return 'unavailable'
  if (!info.browser_sign_in) return 'no-browser-sign-in'
  return hasSignedInBefore() ? 'expired' : 'anonymous'
}

/** Whether a failure of this kind is worth offering a sign-in button for. */
export function canSignIn(kind: AuthFailure, info: AuthInfo | null): boolean {
  return !!info && info.browser_sign_in && (kind === 'anonymous' || kind === 'expired')
}

/**
 * Hand the browser to the ingress's sign-in, and come back here afterwards.
 *
 * A full navigation, not a fetch: the login is a redirect chain through the identity
 * provider that ends in a `form_post` back to the platform's callback, and an
 * `XMLHttpRequest` or a `fetch` cannot follow it. The URL — including where it returns
 * to — is the server's to decide; see `/api/auth`.
 */
export function signIn(info: AuthInfo | null): void {
  if (!info?.sign_in_url) return
  window.location.assign(info.sign_in_url)
}

/**
 * Sign out, and leave nothing of this shopper behind in the tab.
 *
 * The session id goes first and deliberately. It is per-tab and the server scopes a
 * cart to it, so a profile left behind on a shared machine would otherwise let the next
 * person reopen the conversation of the last one — they would be refused the server's
 * data, but the id itself is theirs to keep out of someone else's hands.
 */
export function signOut(info: AuthInfo | null, clearSession: () => void): void {
  forgetSignedIn()
  // Read and discarded: the note describes what the person leaving was in the middle
  // of, and the next person at this browser has no business being shown it.
  takeInterrupted()
  clearSession()
  if (info?.sign_out_url) window.location.assign(info.sign_out_url)
  else window.location.reload()
}
