/**
 * An approval this tab sent and does not know the outcome of, kept across reloads.
 *
 * The rehearsal that found this: an approval was sent, Stop was pressed after the server
 * had taken it, and the page correctly said the outcome was unknown and locked the
 * conversation. One click on *New conversation* then cleared all of it — a new session,
 * an empty trip, the paused screen and the Check button gone — and a reload would have
 * done the same, because the unknown state lived only in React memory and started as
 * nothing. A missing receipt, an expired hold, a reload or a new conversation does not
 * settle whether a booking was made; only the stored booking can.
 *
 * So the record is written to this tab's session storage the moment an approval is sent,
 * read back before the first render, and released only by a definitive reply or by the
 * booking it would have produced. While it exists the tab stays on that conversation and
 * nothing can start over.
 */

import type { SessionState } from './api'
import type { OutcomeState } from './components/Recovery'

/** Every state in which an approval that was sent may still have made a booking. */
const UNRESOLVED = new Set<OutcomeState>(['unknown', 'unconfirmed', 'checking', 'undetermined', 'unreadable'])

export function isUnresolved(state: OutcomeState | null | undefined): boolean {
  return !!state && UNRESOLVED.has(state)
}

export interface PendingApproval {
  /** The conversation the approval was sent in. Every check reads this one, and only it. */
  session: string
  /** The browser identity that sent it, so nobody else at this browser inherits it. */
  user: string
  /** `in_flight` until a reply, or the unresolved state it ended in. */
  state: OutcomeState | 'in_flight'
  detail: string
  /** The itinerary the hold covered. */
  itineraryId: string
  /** The approving turn, once the server acknowledged it. */
  turnId: string
  /** The hold's total, for the notice. */
  totalUsd: number | null
  /** When it was sent, in ms since the epoch. */
  sentAt: number
}

export const RECOVERY_KEY = 'ac-travel.unresolved'

/** The slice of `Storage` used here, so the checks can pass a map. */
export interface Store {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
  removeItem(key: string): void
}

/** The stored approval for this browser identity, or null. */
export function readPending(store: Store, user: string): PendingApproval | null {
  try {
    const raw = store.getItem(RECOVERY_KEY)
    if (!raw) return null
    const v = JSON.parse(raw) as Partial<PendingApproval>
    if (!v || typeof v.session !== 'string' || !v.session || v.user !== user) return null
    return {
      session: v.session,
      user,
      state: typeof v.state === 'string' ? v.state : 'in_flight',
      detail: typeof v.detail === 'string' ? v.detail : '',
      itineraryId: typeof v.itineraryId === 'string' ? v.itineraryId : '',
      turnId: typeof v.turnId === 'string' ? v.turnId : '',
      totalUsd: typeof v.totalUsd === 'number' ? v.totalUsd : null,
      sentAt: typeof v.sentAt === 'number' ? v.sentAt : 0,
    }
  } catch {
    return null
  }
}

export function writePending(store: Store, pending: PendingApproval): void {
  try {
    store.setItem(RECOVERY_KEY, JSON.stringify(pending))
  } catch {
    /* Storage denied: the in-memory lock still holds for this page. */
  }
}

/** Update the stored approval for `session`, if there is one. */
export function updatePending(store: Store, user: string, session: string, change: Partial<PendingApproval>): void {
  const current = readPending(store, user)
  if (current && current.session === session) writePending(store, { ...current, ...change })
}

/** Record an unresolved state for `session`, creating the record if the send left none. */
export function notePending(store: Store, user: string, session: string, change: Partial<PendingApproval>): void {
  const current = readPending(store, user)
  writePending(store, current && current.session === session
    ? { ...current, ...change }
    : { session, user, state: 'unknown', detail: '', itineraryId: '', turnId: '', totalUsd: null, sentAt: Date.now(), ...change })
}

/** Drop the stored approval for `session`. Called only on a definitive answer. */
export function releasePending(store: Store, user: string, session: string): void {
  const current = readPending(store, user)
  if (current && current.session === session) {
    try { store.removeItem(RECOVERY_KEY) } catch { /* nothing more to do */ }
  }
}

/** What a reloaded tab shows for a stored approval. Never a settled state. */
export function restoredState(pending: PendingApproval): OutcomeState {
  if (pending.state === 'in_flight' || pending.state === 'unknown') return 'unknown'
  // A check that was running when the page went away never answered.
  if (pending.state === 'checking' || !isUnresolved(pending.state)) return 'undetermined'
  return pending.state
}

export function restoredDetail(pending: PendingApproval): string {
  const at = pending.sentAt ? new Date(pending.sentAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : ''
  const what = pending.totalUsd !== null ? `the approval of $${pending.totalUsd.toFixed(2)}` : 'the approval'
  return `Restored after the page reloaded: ${what}${at ? ` sent at ${at}` : ''} is still unresolved, and nothing has been sent since.`
}

/**
 * Why a new conversation cannot start now, or `''` when it can.
 *
 * Read when the reset is asked for, from storage and refs rather than from a render: the
 * button's `disabled` lags a render behind, and a reset fired in that gap — or called
 * from code — must meet the same refusal.
 */
export function resetBlocker(args: {
  outcome: OutcomeState | null
  pending: PendingApproval | null
  approvalInFlight: boolean
}): string {
  if (args.approvalInFlight) return 'An approval is on its way to the concierge. Wait for its answer.'
  if (isUnresolved(args.outcome) || args.pending) {
    return 'Your last approval is unresolved. Check what happened first: a new conversation would not undo it.'
  }
  return ''
}

/**
 * What a read-only check concludes. `booked` only on the booking this approval would have
 * produced: this conversation, the itinerary the hold covered, and, when the server named
 * the approving turn, the booking recorded against that turn. Anything else — an open
 * itinerary, an expired or missing hold, no receipt — leaves it undetermined.
 */
export function conclude(pending: PendingApproval, s: SessionState): 'booked' | 'undetermined' {
  if (s.session_id !== pending.session) return 'undetermined'
  const trip = s.itinerary
  if (pending.itineraryId && trip?.itinerary_id && trip.itinerary_id !== pending.itineraryId) return 'undetermined'
  const booking = s.booking?.confirmed ? s.booking : null
  const approvedIn = booking?.consent_record?.approved_turn_id
  if (booking && pending.turnId && approvedIn && approvedIn !== pending.turnId) return 'undetermined'
  return booking || trip?.status === 'booked' ? 'booked' : 'undetermined'
}

export interface ResetEffects {
  /** Stop reading a turn in flight. */
  abort(): void
  /** Tell the server to forget the conversation thread. */
  forget(session: string): Promise<void>
  /** Allocate the next session id. */
  rotate(): string
  /** Clear the page onto the new session. */
  clear(next: string): void
}

/** *New conversation*: refused before any effect while `blocker` is set. */
export async function startOver(session: string, blocker: string, fx: ResetEffects): Promise<'refused' | 'reset'> {
  if (blocker) return 'refused'
  fx.abort()
  await fx.forget(session)
  fx.clear(fx.rotate())
  return 'reset'
}
