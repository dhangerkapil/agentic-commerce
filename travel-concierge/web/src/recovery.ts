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
 * So the record is written to this tab's session storage, and read back, before an approval
 * is sent; if it cannot be, the approval is not sent. It is read back before the first
 * render, and released only by a definitive reply or by the booking it would have produced.
 * While it exists the tab stays on that conversation and nothing can start over. A record
 * that cannot be read is not taken to mean there is none: the tab stays locked instead. The
 * page also keeps its own copy, so a storage failure after the approval has gone out does
 * not lift the lock while the page is open.
 */

import type { SessionState } from './api'
import type { OutcomeState } from './components/Recovery'

/** Every state in which an approval that was sent may still have made a booking. */
const UNRESOLVED = new Set<OutcomeState>([
  'unknown', 'unconfirmed', 'checking', 'undetermined', 'unreadable', 'record_unreadable',
])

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

/**
 * What this tab's storage holds about an unresolved approval, as this browser identity sees
 * it. `none` and `other` are the only answers that mean nothing of this identity's is
 * unresolved here. A record that cannot be read could be this identity's, so `unreadable` is
 * treated as unresolved and the tab stays locked: being unable to read the record is not
 * evidence that there is nothing in it.
 */
export type Loaded =
  | { kind: 'none' }
  | { kind: 'mine'; pending: PendingApproval }
  /** Another browser identity's record. Private to it, and not this identity's to inherit. */
  | { kind: 'other' }
  | { kind: 'unreadable'; reason: 'read_failed' | 'malformed' | 'no_owner' | 'no_conversation' }

export function loadPending(store: Store, user: string): Loaded {
  let raw: string | null
  try {
    raw = store.getItem(RECOVERY_KEY)
  } catch {
    return { kind: 'unreadable', reason: 'read_failed' }
  }
  if (raw === null) return { kind: 'none' }
  let v: unknown
  try {
    v = JSON.parse(raw)
  } catch {
    return { kind: 'unreadable', reason: 'malformed' }
  }
  if (!v || typeof v !== 'object' || Array.isArray(v)) return { kind: 'unreadable', reason: 'malformed' }
  const r = v as Partial<PendingApproval>
  if (typeof r.user !== 'string' || !r.user) return { kind: 'unreadable', reason: 'no_owner' }
  if (r.user !== user) return { kind: 'other' }
  if (typeof r.session !== 'string' || !r.session) return { kind: 'unreadable', reason: 'no_conversation' }
  return {
    kind: 'mine',
    pending: {
      session: r.session,
      user,
      state: typeof r.state === 'string' ? r.state : 'in_flight',
      detail: typeof r.detail === 'string' ? r.detail : '',
      itineraryId: typeof r.itineraryId === 'string' ? r.itineraryId : '',
      turnId: typeof r.turnId === 'string' ? r.turnId : '',
      totalUsd: typeof r.totalUsd === 'number' ? r.totalUsd : null,
      sentAt: typeof r.sentAt === 'number' ? r.sentAt : 0,
    },
  }
}

/**
 * Write the record and read it back. True only when a reload of this tab will find exactly
 * this record: an approval is sent only after this returns true, so a full or refused
 * storage stops the approval rather than the record.
 */
export function writePending(store: Store, pending: PendingApproval): boolean {
  const value = JSON.stringify(pending)
  try {
    store.setItem(RECOVERY_KEY, value)
    return store.getItem(RECOVERY_KEY) === value
  } catch {
    return false
  }
}

/**
 * Drop the stored record for `session`, on a definitive answer only. True when no record of
 * it remains. A record of another conversation, another identity's record or an unreadable
 * one is left exactly as it is.
 */
export function releasePending(store: Store, user: string, session: string): boolean {
  const loaded = loadPending(store, user)
  if (loaded.kind !== 'mine' || loaded.pending.session !== session) return true
  try {
    store.removeItem(RECOVERY_KEY)
    return store.getItem(RECOVERY_KEY) === null
  } catch {
    return false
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

/** What a tab with an unreadable record adds under its explanation, on load and after each re-read. */
export const UNREADABLE_DETAIL = 'Reading the record again is the only check here, and it sends nothing. '
  + "Once this tab's record can be read, the page can check what became of that approval."

/** Why an approval cannot be sent: its record would not survive a reload of this tab. */
export const NOT_RECORDED = "This browser couldn't save a record of that approval, so it was not sent. "
  + 'Without the record, a reload could lose track of a booking that went through. Nothing was sent.'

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
  /** The tab holds a record it cannot read, which could be an unresolved approval. */
  unreadable: boolean
  approvalInFlight: boolean
}): string {
  if (args.approvalInFlight) return 'An approval is on its way to the concierge. Wait for its answer.'
  if (args.unreadable) {
    return "This tab's record of an earlier approval can't be read, so starting over here is not safe."
  }
  if (isUnresolved(args.outcome) || args.pending) {
    return 'Your last approval is unresolved. Check what happened first: a new conversation would not undo it.'
  }
  return ''
}

/**
 * What a read-only check concludes. `booked` only on a receipt that positively matches the
 * approval: this conversation, a confirmed stored booking, and, for every identity the
 * approval is known by, the same value in the answer — the itinerary the hold covered, and
 * the turn the server recorded as approving it. A field the answer does not carry is not a
 * match: a booked itinerary with no receipt, a receipt without its consent record, or an
 * answer with no itinerary all leave it undetermined, as do a draft itinerary, an expired or
 * missing hold and no receipt. An approval known by neither its itinerary nor its turn has
 * nothing to match, so a receipt in the conversation — perhaps for an earlier booking — does
 * not settle it either.
 */
export function conclude(pending: PendingApproval, s: SessionState): 'booked' | 'undetermined' {
  if (s.session_id !== pending.session) return 'undetermined'
  if (!pending.itineraryId && !pending.turnId) return 'undetermined'
  const booking = s.booking?.confirmed ? s.booking : null
  if (!booking) return 'undetermined'
  if (pending.itineraryId && s.itinerary?.itinerary_id !== pending.itineraryId) return 'undetermined'
  if (pending.turnId && booking.consent_record?.approved_turn_id !== pending.turnId) return 'undetermined'
  return 'booked'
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
