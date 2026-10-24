import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import * as api from './api'
import type { ActivityEvent, Config, FeedbackReceipt, Message, Order, Product, TurnResult } from './types'
import type { AuthFailure, Interrupted } from './auth'
import {
  classify, noteInterrupted, rememberSignedIn, signIn, signOut, takeInterrupted,
} from './auth'
import { money } from './format'
import { reveal, useMedia } from './hooks'
import { evidenceFileName, orderEvidence, saveJson } from './evidence'
import { activeAgent, fitScores, groupTurns, nowLabel, readOutcome, specialistsOf } from './turn'
import * as recovery from './recovery'
import { CONFIRM_ORDER, DECLINE_ORDER, PREPARE_CHECKOUT, REQUEST_CHECKOUT } from './intents'
import { AuthGate } from './components/AuthGate'
import type { OutcomeState } from './components/Recovery'
import { LockedBar, OutcomeCard, OutcomeUnknown, ResumedNotice } from './components/Recovery'
import { Header } from './components/Header'
import { Conversation } from './components/Conversation'
import { Composer } from './components/Composer'
import { CartPanel } from './components/CartPanel'
import { ProductStrip } from './components/ProductStrip'
import { ConfirmationGate, MandateBanner, OrderBanner, OrderPlaced, holdDeadline } from './components/Transaction'
import { InstructionCancel, PaymentFollowUp } from './components/PaymentFollowUp'
import {
  PAUSE, PAUSE_RESET, WORDS, followUpFor, mergePayment, nextSeq, pauses, purchaseOf, reportOf, settlesFollowUp,
  showsReport, type FollowUp,
} from './followup'
import type { PendingConfirmation, RestoredPayment } from './types'
import { RunDetails } from './components/RunDetails'
import { KpiDrawer } from './components/KpiDrawer'
import { AgentConsole } from './components/AgentConsole'
import { Icon } from './components/Icon'
import type { IconName } from './components/Icon'

/*
 * The answers to a pending confirmation, and the requests that prepare one, are fixed
 * sentences in `intents.ts`: the server's consent gate reads the words of the reply.
 */
/** How long the page waits for a session restore before letting the shopper start anyway. */
const RESTORE_WAIT_MS = 10_000

/** The server could not confirm whether an order went through. */
const UNCONFIRMED_REPLY = "We couldn't confirm whether the order went through. Don't confirm again — check its status first."

/** Why *New conversation* waits for the saved state to be read back. */
const RESTORE_PENDING = "This conversation's saved state is still being read. Starting over before it answers could "
  + 'hide a payment that needs follow-up.'

type Pane = 'chat' | 'shop' | 'agents'

export default function App() {
  const [config, setConfig] = useState<Config | null>(null)
  const [auth, setAuth] = useState<api.AuthInfo | null>(null)
  /**
   * Which refusal is in the way, or `''` when nothing is. See `auth.ts`.
   *
   * This is the credential fact and nothing else. It used to double as the visibility of
   * the dialog that reports it, which meant *Keep reading* — a request to move a panel
   * out of the way — also erased the app's only record that the session had lapsed. The
   * header read that record, so dismissing the warning put the account chip back and
   * took away the way to sign in again, over a credential that had already stopped
   * working. One fact, one state; the dialog gets its own.
   */
  const [gate, setGate] = useState<AuthFailure | ''>('')
  const [gateDetail, setGateDetail] = useState('')
  /** Whether the explanation is on screen. Dismissal changes this and only this. */
  const [gateOpen, setGateOpen] = useState(false)
  /** Bumped to run the boot sequence again — what *Try again* is wired to. */
  const [attempt, setAttempt] = useState(0)
  /**
   * What this tab's storage held about an unresolved approval, read before anything
   * renders. An approval of this shopper's pins the tab to its conversation and opens it
   * locked; a record that cannot be read also opens it locked, on the tab's own session.
   */
  const [loadedAtLoad] = useState(() => recovery.loadPending(sessionStorage, api.userId()))
  const pendingAtLoad = loadedAtLoad.kind === 'mine' ? loadedAtLoad.pending : null
  const [session, setSession] = useState(
    () => (pendingAtLoad ? api.adoptSession(pendingAtLoad.session) : api.sessionId()),
  )
  /**
   * The unresolved approval as this page knows it. Storage is its copy for the next load;
   * this is the one the page acts on, so a storage write that fails after the approval has
   * gone out cannot lift the lock while the page is open.
   */
  const pending = useRef<recovery.PendingApproval | null>(pendingAtLoad)
  /** The tab holds a record it cannot read. Only a later readable record clears this. */
  const recordUnreadable = useRef(loadedAtLoad.kind === 'unreadable')
  /**
   * The session whose saved state has been read back, or that is new and has none. Until it
   * matches `session` nothing is offered and nothing can be sent, so a prompt cannot race
   * the approval or receipt the restore is about to bring back.
   */
  const [settled, setSettled] = useState<string | null>(null)
  /**
   * The session whose saved state has actually been read back — answered, or new with nothing
   * to read. `settled` also moves when the wait gives up; this does not. Until it matches
   * `session`, starting over is refused: the read still out may be the only thing that says
   * a payment for this conversation is held, and its answer is dropped once the page moves on.
   */
  const [restoredFor, setRestoredFor] = useState<string | null>(null)
  /** The same, current at once, for the guards that run before the next render. */
  const restoringNow = useRef(true)
  useLayoutEffect(() => { restoringNow.current = restoredFor !== session }, [restoredFor, session])
  /** Ids this page made itself, which have nothing on the server to restore. */
  const fresh = useRef(new Set<string>())

  const [messages, setMessages] = useState<Message[]>([])
  const [activity, setActivity] = useState<ActivityEvent[]>([])
  const [activityNotice, setActivityNotice] = useState('')
  /**
   * Every activity event this page has seen, across turns.
   *
   * `activity` is cleared when a turn is sent, because it answers "what is the agent doing
   * now". The console also keeps the earlier turns as one-line summaries, and each reply
   * names the specialists that worked it, so those read from here. Presentation only:
   * nothing that decides what may be sent reads this.
   */
  const [history, setHistory] = useState<ActivityEvent[]>([])
  /** When the turn in flight was sent, for the clocks that count it. */
  const [sentAt, setSentAt] = useState(0)
  const [last, setLast] = useState<TurnResult | null>(null)
  /**
   * A payment the server holds a record of for this conversation's cart, with no order
   * written for it, as the newest session read reported it — with the cart it is for and
   * when that read was asked for. Server state, so a reload or a new tab on this
   * conversation reads the same thing. A later read that carries no record keeps it, because
   * absence settles nothing; this page forgets it only when the conversation changes, and
   * then reads the new one's. See `followup.mergePayment`.
   */
  const [restoredPayment, setRestoredPayment] = useState<RestoredPayment | null>(null)
  /**
   * A follow-up learned from a turn's own refusal, kept until the server's record settles
   * it. A later turn carries no refusal of its own, and dropping the follow-up then would
   * hide the recovery control and put Check out back over a payment that is still held.
   */
  const [turnFollowUp, setTurnFollowUp] = useState<FollowUp | null>(null)
  /**
   * When this page last asked to send each purchase's owed report (`nextSeq`), by
   * `<session>:<cart>`. Sending is offered again only on a record read after that.
   */
  const [reportAsked, setReportAsked] = useState<Record<string, number>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [kpiOpen, setKpiOpen] = useState(false)
  const [detailsOpen, setDetailsOpen] = useState(false)

  // Layout. Three columns at 1280px and up; below that the console becomes a slide-over,
  // and below 1024px the columns become tabs.
  const narrow = useMedia('(max-width: 1023.98px)')
  const docked = useMedia('(min-width: 1280px)')
  const [pane, setPane] = useState<Pane>('chat')
  const [consoleOpen, setConsoleOpen] = useState(false)

  /**
   * A confirmation whose answer never came back, and what the server later said.
   *
   * Null in the ordinary case. Non-null suppresses the confirmation gate, because the
   * one thing that must not happen while this is open is a second one-click Place order
   * over a cart that may already have been bought. It starts from the stored record, so a
   * reload opens on the same unresolved state rather than on nothing.
   */
  const [outcome, setOutcomeState] = useState<OutcomeState | null>(
    () => (pendingAtLoad ? recovery.restoredState(pendingAtLoad) : loadedAtLoad.kind === 'unreadable' ? 'record_unreadable' : null),
  )
  const [outcomeDetail, setOutcomeDetail] = useState(() => (
    pendingAtLoad ? recovery.restoredDetail(pendingAtLoad) : loadedAtLoad.kind === 'unreadable' ? recovery.UNREADABLE_DETAIL : ''
  ))
  /** The same value, current at once, for the guards that run before the next render. */
  const outcomeNow = useRef(outcome)
  /**
   * Every change to `outcome` goes through here, so the guards' ref and the record move
   * with it. `of` is the conversation it is about: `ordered` releases that conversation's
   * record, and any unresolved state is written into it, with whatever identities the
   * caller knows (`ids`) when the page holds no record yet. The page's copy changes
   * first; storage is then told, and a failure there leaves the page's copy in force.
   */
  const setOutcome = useCallback((
    state: OutcomeState | null, of?: string, ids?: { cartId?: string; turnId?: string },
  ) => {
    outcomeNow.current = state
    setOutcomeState(state)
    if (!of) return
    if (state === 'ordered') {
      if (pending.current?.session === of) pending.current = null
      recovery.releasePending(sessionStorage, api.userId(), of)
    } else if (state && recovery.isUnresolved(state)) {
      const known = pending.current?.session === of ? pending.current : null
      const next: recovery.PendingApproval = known
        ? { ...known, state, cartId: known.cartId || ids?.cartId || '', turnId: known.turnId || ids?.turnId || '' }
        : {
            session: of, user: api.userId(), state, detail: '', cartId: ids?.cartId ?? '',
            turnId: ids?.turnId ?? '', totalUsd: null, sentAt: Date.now(),
          }
      pending.current = next
      recovery.writePending(sessionStorage, next)
    }
  }, [])
  /** What the sign-in navigation interrupted, read back once on the way in. */
  const [resumed, setResumed] = useState<Interrupted | null>(null)

  // Which turns this shopper has already rated, as `"<turn>:<metric>"`. Held here and
  // seeded from the server on reconnect rather than inside the control, so a reload
  // does not ask somebody the same question twice — which reads as the system not
  // having listened the first time.
  const [rated, setRated] = useState<Set<string>>(() => new Set())

  const abort = useRef<(() => void) | null>(null)

  // What the turn currently in flight is, for the one caller that is outside the turn's
  // own closure. `Stop` aborts this browser's read; it does not reach into the server
  // and un-do work already dispatched, so whether stopping is safe to describe as
  // "nothing happened" depends on what was in flight when it was pressed.
  const inFlight = useRef<{ confirming: boolean; accepted: boolean; target: string } | null>(null)

  /**
   * Manual payment follow-up, on a rail that keeps payment records. Worked out here, ahead of
   * every callback that sends, because a payment held or possibly held with no order written
   * for it pauses all of them — however the page learned of it: a turn's refusal, or only the
   * server's record, with no browser record at all.
   */
  const followUp = config
    ? followUpFor({
        rail: config.payments, calls: last?.tool_calls, callsAt: last?.seq ?? 0,
        purchase: last?.cart?.cart_id ?? '', order: last?.order,
        receiptAt: last?.order?.payment?.seenAt ?? last?.seq ?? 0, payment: restoredPayment,
      }) ?? stillOpen(turnFollowUp, last)
    : null
  const paymentPause = pauses(followUp) ? PAUSE[followUp!.kind as keyof typeof PAUSE] : ''
  /** The same, current at once, for the guards that run before the next render. */
  const paymentPauseNow = useRef('')
  useLayoutEffect(() => { paymentPauseNow.current = paymentPause }, [paymentPause])

  /**
   * Why nothing may start over now, or `''`: read at the moment of asking, from the page's
   * own copy of an unresolved approval, the stored record (including one that cannot be
   * read), the outcome, an approval still on its way, a saved state not yet read back, and a
   * payment that pauses the conversation.
   */
  const startOverBlocker = useCallback((): string => {
    const stored = recovery.loadPending(sessionStorage, api.userId())
    return recovery.resetBlocker({
      outcome: outcomeNow.current,
      pending: pending.current ?? (stored.kind === 'mine' ? stored.pending : null),
      unreadable: recordUnreadable.current || stored.kind === 'unreadable',
      approvalInFlight: !!inFlight.current?.confirming,
    }) || (restoringNow.current ? RESTORE_PENDING : '') || (paymentPauseNow.current ? PAUSE_RESET : '')
  }, [])

  // ---- boot ---------------------------------------------------------------------

  /**
   * Two calls, in this order, and the order is the fix.
   *
   * `/api/auth` is public; `/api/config` is not. Asking the protected one first — which
   * is what this did — means the only thing a refused browser ever learns is that it
   * was refused. Asking the public one first means that by the time a 401 arrives, the
   * app already knows whether there is a sign-in to offer, where it is, and whether
   * this browser has used it before. Every sentence on the gate screen depends on
   * knowing that before the failure rather than after it.
   */
  useEffect(() => {
    let live = true
    void (async () => {
      let info: api.AuthInfo
      try {
        info = await api.getAuth()
      } catch (err) {
        // The public endpoint is unreachable, so nothing can be said about identity.
        // This is the honest "the API is not answering" case and the only one that is.
        if (!live) return
        setAuth(null)
        setGate('unavailable')
        setGateDetail(api.failureOf(err).message)
        setGateOpen(true)
        return
      }
      if (!live) return
      setAuth(info)
      if (info.signed_in) rememberSignedIn()

      try {
        const c = await api.getConfig()
        if (!live) return
        setConfig(c)
        setGate('')
        setGateDetail('')
        setGateOpen(false)
      } catch (err) {
        if (!live) return
        const f = api.failureOf(err)
        setGate(classify(f.status, f.code, info))
        setGateDetail(f.message)
        setGateOpen(true)
      }
    })()
    return () => { live = false }
  }, [attempt])

  /**
   * Whatever this browser was in the middle of when it left for the identity provider.
   *
   * Read once, on the way back in, and cleared by the read. It restores nothing — see
   * `noteInterrupted` — it exists so the app can say what did not come back instead of
   * the expiry screen's old promise that everything would.
   */
  useEffect(() => { setResumed(takeInterrupted()) }, [])

  /**
   * A request that failed because of who the caller is, rather than what they asked.
   *
   * Returns whether it took responsibility, so a caller can fall back to its own error
   * handling for everything else. Deliberately only 401 and 403: a failed turn is not a
   * reason to put a sign-in screen in front of somebody, and a sign-in screen is not a
   * way to report that the concierge broke.
   */
  const recover = useCallback((status: number, code: string, detail: string): boolean => {
    if (!auth || (status !== 401 && status !== 403)) return false
    setGate(classify(status, code, auth))
    setGateDetail(detail)
    // A fresh refusal opens the explanation even if an earlier one was dismissed: this
    // is a request that just failed, not the standing reminder about one that did.
    setGateOpen(true)
    return true
  }, [auth])

  const closeKpi = useCallback(() => setKpiOpen(false), [])

  // Reconnect: a reload must not lose the cart. The conversation transcript is not
  // persisted — the server holds the agent thread, not a chat log — so what comes back
  // is the cart, the products the shopper was looking at, a pending approval or the
  // receipt the server still holds, and the session's activity.
  // The products matter as much as the cart: "add the second one" is meaningless if the
  // list it referred to vanished with the page.
  // Activity can outlive those commerce records, so restore it independently.
  /**
   * Take one session read's account of the payment, asked for at `issued`: merged into what
   * the page knows (`followup.mergePayment`), never simply replacing it. A follow-up learned
   * from a turn ends only on a record of its own purchase that holds nothing, or a receipt
   * for that purchase: a read about another cart, or with no record at all, ends nothing.
   */
  /**
   * When this page asked for the newest session read that carried evidence of each purchase's
   * payment — a payment record, or a receipt — by purchase. A read asked for before that is
   * older evidence of the same money, whenever it arrives and whatever it says: none of its
   * payment, receipt or cart is taken, including when the newer read carried a payment record
   * and no receipt. A read with neither says nothing of the money and orders nothing. Written
   * by the answer handlers themselves, never inside a state updater, because two answers can
   * land in one tick; cleared when the conversation changes.
   */
  const evidenceAt = useRef(new Map<string, number>())
  const takeEvidence = useCallback((s: api.SessionState, issued: number): boolean => {
    if (!s.payment && !s.order?.confirmed) return true
    const purchase = s.payment?.reference || purchaseOf(s)
    if (issued < (evidenceAt.current.get(purchase) ?? 0)) return false
    evidenceAt.current.set(purchase, issued)
    return true
  }, [])

  const adoptPayment = useCallback((s: api.SessionState, issued: number) => {
    setRestoredPayment((known) => mergePayment(known, s, issued))
    setTurnFollowUp((t) => {
      if (!t) return t
      const purchase = purchaseOf(s)
      if (t.purchase && purchase && t.purchase !== purchase) return t
      if (s.order?.confirmed) return null
      const about = s.payment?.reference || purchase
      return settlesFollowUp(s.payment) && (!t.purchase || !about || about === t.purchase) ? null : t
    })
  }, [])

  /**
   * Set the page up from one session read, as a reload does, while nothing is on screen yet:
   * its cart, products, approval and receipt, and a welcome naming what came back. Called only
   * with the newest evidence (`takeEvidence`), by whichever read answers first — the restore
   * read, or a status check that outran it — so an older read never sets up what a newer one
   * already said. `pending` overrides the read's own approval.
   */
  const setUpFrom = useCallback((s: api.SessionState, order: Order | null, pending?: PendingConfirmation | null) => {
    if (!config) return
    const asked = pending !== undefined ? pending
      : s.pending_confirmation?.awaiting_user_confirmation ? s.pending_confirmation : null
    if (!s.cart && !s.products?.length && !asked && !order) return
    // `metrics: null` and `restored`, rather than a block of zeros. Nothing here
    // was measured — there was no turn — and a zero duration beside a zero token
    // count is indistinguishable on screen from a turn that really did run fast and
    // free. The panel that reads this says "restored" because this says so.
    setLast((prev) => prev ?? ({
      reply: '', session_id: s.session_id, turn_id: '', trace_id: '', span_id: '',
      mode: config.mode, simulated: true, error: '',
      cart: s.cart, products: s.products ?? [], comparison: null,
      tool_calls: [], guardrails: [],
      metrics: null, restored: true, received_at: Date.now(),
      order, pending_confirmation: asked,
    } as TurnResult))
    setMessages((m) => m.length ? m : [{ id: 'resume', role: 'concierge', text: resumeText(s) }])
  }, [config])

  useEffect(() => {
    if (!config) return
    setRestoredPayment(null)
    setTurnFollowUp(null)
    evidenceAt.current.clear()
    if (fresh.current.has(session)) {
      setSettled(session)
      setRestoredFor(session)
      return
    }
    let live = true
    // A read that never answers must not leave the page locked behind "Restoring…". A late
    // answer still merges, and only into what is still empty.
    const giveUp = window.setTimeout(() => { if (live) setSettled(session) }, RESTORE_WAIT_MS)
    const issued = nextSeq()
    api.getSession(session)
      .then((s) => {
        if (!live) return
        setActivity(s.activity ?? [])
        setHistory(s.activity ?? [])
        setActivityNotice(s.activity_notice ?? '')
        // Older than evidence a status check already took, when that check outran this read:
        // it sets up nothing, and what the check put on screen stands.
        if (!takeEvidence(s, issued)) return
        adoptPayment(s, issued)
        setUpFrom(s, s.order?.confirmed ? stampOrder(s.order, issued) : null)
      })
      .catch((err) => {
        // No prior session is the normal case, not an error — a 404 means there is
        // nothing to restore. A 401 here is not that: it means the sign-in lapsed
        // between the boot call and this one, and swallowing it is how a page ends up
        // looking empty rather than locked.
        if (!live) return
        const f = api.failureOf(err)
        recover(f.status, f.code, f.message)
      })
      .finally(() => {
        window.clearTimeout(giveUp)
        if (live) {
          setSettled(session)
          setRestoredFor(session)
        }
      })
    return () => { live = false; window.clearTimeout(giveUp) }
  }, [config, session, recover, adoptPayment, takeEvidence, setUpFrom])

  /**
   * Read this conversation's payment record again from the server, after a turn that reached
   * the confirm step on a real rail, or after a follow-up action answered, or when asked.
   * Read-only. What it brings is merged by `adoptPayment`: an order now on file for the same
   * purchase is shown and settles the follow-up; a record that holds nothing settles it too;
   * an unread or absent record settles nothing; an answer for a conversation this page has
   * left is dropped; and so is one asked for before a read that already answered with
   * evidence of the same purchase's payment (`takeEvidence`).
   */
  const sessionNow = useRef(session)
  useEffect(() => { sessionNow.current = session }, [session])
  const refreshPayment = useCallback(async (id: string) => {
    const issued = nextSeq()
    try {
      const s = await api.getSession(id)
      if (s.session_id !== id || sessionNow.current !== id) return
      if (!takeEvidence(s, issued)) return
      adoptPayment(s, issued)
      const order = s.order?.confirmed ? stampOrder(s.order, issued) : null
      setUpFrom(s, order)
      if (order) {
        setLast((p) => (p && !olderThan(p, issued) ? { ...p, cart: s.cart ?? p.cart, order } : p))
      }
    } catch {
      // Not read: nothing is settled by it, and what the page already shows stands.
    }
  }, [adoptPayment, takeEvidence, setUpFrom])

  // A turn that reached the confirm step on a real rail is followed by one read of the
  // payment's record — what it holds, and the reports it owes Visa, which a decline can owe
  // too. A refusal that leaves a payment needing follow-up outlives the turn; a receipt for
  // its own purchase ends it. Keyed on the turn, not on every change to what is shown.
  useEffect(() => {
    if (!config || !last || last.restored) return
    const purchase = last.cart?.cart_id ?? ''
    const fromTurn = followUpFor({ rail: config.payments, calls: last.tool_calls, purchase, order: last.order })
    const reachedConfirm = config.payments?.simulated === false && !last.order?.confirmed
      && (last.tool_calls ?? []).some((c) => c.name === WORDS.commit)
    if (fromTurn) {
      setTurnFollowUp(fromTurn)
    } else if (last.order?.confirmed) {
      setTurnFollowUp((t) => (t?.purchase && purchase && t.purchase !== purchase ? t : null))
    }
    if (fromTurn || reachedConfirm) void refreshPayment(sessionNow.current)
  }, [last?.received_at, last?.turn_id])

  // Ratings already given in this session, so the controls come back marked. Separate
  // from the reconnect above because it must run even when there is no cart to restore:
  // a shopper who rated three answers and bought nothing still rated three answers.
  useEffect(() => {
    if (!config) return
    let live = true
    api.getFeedback(session)
      .then((s) => { if (live) setRated(new Set(s.rated_turns ?? [])) })
      .catch((err) => {
        // Ratings are additive; failing to read them back loses nothing — unless the
        // reason is the credential, which loses everything else too.
        if (!live) return
        const f = api.failureOf(err)
        recover(f.status, f.code, f.message)
      })
    return () => { live = false }
  }, [config, session, recover])

  // ---- sending ------------------------------------------------------------------

  /**
   * Whether a confirmation is still an open question.
   *
   * `ordered` is the one state that closes it, because it is a positive record of the
   * thing having happened. Every other state leaves a request that may yet commit —
   * including `undetermined`, which is the absence of a record and not a record of
   * absence.
   *
   * While this is true, *no* turn may be sent. Not a rephrased confirmation, and not a
   * question either: the planner decides from the words what a turn means, so this side
   * cannot pick out the ones that are safe. "Yes, place the order" typed into the
   * composer reaches the same tool as the Confirm button that is hidden for this reason.
   */
  const unsettled = outcome !== null && outcome !== 'ordered'
  const ready = settled === session

  /**
   * Ask the server what it actually did.
   *
   * The one authority on whether an order was placed is the cart, and it is one GET away:
   * checkout flips `cart_status` to `ordered` on the stored cart, and that is what
   * `/api/session` reports — along with, on newer builds, the stored order itself and the
   * record written onto it. So the question the lost reply left open gets answered by the
   * side that knows, rather than guessed by the side that does not.
   *
   * This is the question the checkout tool was built to answer — the order document's id
   * is derived from the cart's and written insert-if-absent, precisely so that a second
   * arrival at an already-ordered cart reads the existing order instead of charging for
   * it again. The server has always been able to say. Until now the client answered on
   * its own, and answered wrongly.
   *
   * An ordered cart also clears the stale confirmation, because the thing it was asking
   * about has already happened and re-offering it would invite a second one.
   *
   * Only in that direction. A cart that is *not* ordered is not an answer: the request
   * whose reply was lost may still be in flight, and while it is, the stored cart is
   * still open — exactly what it would be if the request had never arrived. Reading an
   * open cart and announcing "nothing was ordered, you can confirm again" is therefore a
   * guess made at the one moment it is most likely to be wrong and most expensive to be
   * wrong about, because the answer it invites is a second order. Nothing the server
   * exposes reports "this turn finished and committed nothing", so that conclusion is
   * not available here at all and the state stays undetermined until a positive record
   * says otherwise.
   */
  const checkOutcome = useCallback(async (id: string) => {
    if (recordUnreadable.current && !pending.current) {
      // The tab holds a record it cannot read, so there is nothing to correlate a server
      // answer with. The check reads the record again, and only a readable record of this
      // shopper's moves the page on; anything else leaves it locked.
      const again = recovery.loadPending(sessionStorage, api.userId())
      if (again.kind === 'mine') {
        recordUnreadable.current = false
        pending.current = again.pending
        api.adoptSession(again.pending.session)
        setSession(again.pending.session)
        setOutcome(recovery.restoredState(again.pending))
        setOutcomeDetail(recovery.restoredDetail(again.pending))
      } else {
        setOutcome('record_unreadable')
        setOutcomeDetail(recovery.UNREADABLE_DETAIL)
      }
      return
    }
    setOutcome('checking', id)
    setOutcomeDetail('')
    // What the approval was about: the cart its hold covered and, once the server named it,
    // the approving turn. The page's own copy first; a check with no approval on record has
    // nothing to correlate a receipt with, so it can read but never settle.
    const stored = recovery.loadPending(sessionStorage, api.userId())
    const sent: recovery.PendingApproval = pending.current?.session === id
      ? pending.current
      : stored.kind === 'mine' && stored.pending.session === id
        ? stored.pending
        : { session: id, user: '', state: 'unknown', detail: '', cartId: '', turnId: '', totalUsd: null, sentAt: 0 }
    try {
      // Two layers, because they protect different things and one of them used to be
      // missing.
      //
      // `api.getSession` compares the returned id with the one asked for and throws
      // before returning, so a reply about another session never reaches the merge below
      // and the catch turns it into `unreadable` with the check still offered. That is
      // what protects the *display*: this conjunct bound only the decision, so a
      // mismatched reply left the conversation correctly locked and undetermined while
      // quietly replacing the cart on screen with the one it had answered about.
      //
      // The conjunct stays all the same. It is what makes a positive record terminal
      // *for this session*, and a terminal conclusion is the one thing here that unlocks
      // the conversation. `recovery.conclude` narrows it further, to the cart the hold
      // covered and the turn that approved it.
      const issued = nextSeq()
      const s = await api.getSession(id)
      const mine = s.session_id === id
      const ordered = mine && recovery.conclude(sent, s) === 'ordered'
      // Whether an order exists is concluded from any read of it, an older one included; what
      // the money is doing, the receipt and the cart are taken only from the newest evidence.
      const newest = mine && takeEvidence(s, issued)
      const record = newest && ordered && s.order?.confirmed ? stampOrder(s.order, issued) : null
      if (newest) {
        adoptPayment(s, issued)
        // With nothing on screen yet — this check outran the restore read — it sets the page up.
        setUpFrom(s, record, ordered ? null : undefined)
      }
      setLast((p) => (p ? {
        ...p,
        // Same predicate, both uses. It used to govern only `ordered`, and the asymmetry
        // was the defect: the panel renders from here, so a record that was not good
        // enough to conclude from was still good enough to show. A read asked for before
        // what is already shown is never merged over it.
        cart: newest && !olderThan(p, issued) ? (s.cart ?? p.cart) : p.cart,
        pending_confirmation: ordered ? null : p.pending_confirmation,
        order: record && !olderThan(p, issued) ? record : p.order,
      } : p))
      setOutcome(ordered ? 'ordered' : 'undetermined', id)
    } catch (err) {
      const f = api.failureOf(err)
      // Still unknown, and now for a second reason. The gate is raised as well when the
      // reason is the credential, because that is a different thing to fix.
      recover(f.status, f.code, f.message)
      setOutcome('unreadable', id)
      setOutcomeDetail(f.message)
    }
  }, [recover, setOutcome, adoptPayment, takeEvidence, setUpFrom])

  /**
   * One turn, sent to `target`. What may be sent at all is decided by its two callers,
   * `send` and the trust test; this only runs the turn and reports how it ended.
   *
   * A turn sent while a hold is waiting may be the one that places the order, so it is
   * recorded in the tab's storage, and read back, before it leaves. If the record cannot be
   * saved the turn is not sent at all: an approval that a reload could forget is the one
   * thing this must not let out. Once sent, the page's own copy of the record carries the
   * uncertainty, and it is released only by a reply that says what happened. A reload in
   * between therefore reopens on an unknown outcome, never on an approval that looks unsent.
   */
  const dispatch = useCallback((
    text: string, target: string, confirming: boolean,
    approval?: { cartId: string; totalUsd: number | null },
  ) => {
    if (confirming) {
      const record: recovery.PendingApproval = {
        session: target, user: api.userId(), state: 'in_flight', detail: '',
        cartId: approval?.cartId ?? '', turnId: '', totalUsd: approval?.totalUsd ?? null, sentAt: Date.now(),
      }
      if (!recovery.writePending(sessionStorage, record)) {
        setError(recovery.NOT_RECORDED)
        return
      }
      pending.current = record
    }
    setError('')
    let accepted = false
    let turnId = ''
    inFlight.current = { confirming, accepted, target }
    // The reply settled what this turn did: release its record. Only when it was a turn
    // that wrote one, and only on an answer, never on silence.
    const answered = () => {
      if (!confirming) return
      if (pending.current?.session === target) pending.current = null
      recovery.releasePending(sessionStorage, api.userId(), target)
    }

    const turnKey = Math.random().toString(36).slice(2)
    setMessages((m) => [
      ...m,
      { id: `u-${turnKey}`, role: 'shopper', text },
      { id: `a-${turnKey}`, role: 'concierge', text: '', pending: true },
    ])
    // Cleared per turn: this panel answers "what is the agent doing *now*". The full
    // history of a turn stays available on the server at /api/turn/{id}/trace.
    setActivity([])
    setActivityNotice('')
    setSentAt(Date.now())
    setBusy(true)

    abort.current = api.streamTurn(text, target, {
      onAccepted: (d) => {
        // The planner has the turn. From here on, a failure to hear back is a failure
        // to hear — not evidence that nothing happened.
        accepted = true
        if (inFlight.current) inFlight.current.accepted = true
        if (d.turn_id) turnId = d.turn_id
        if (confirming && d.turn_id && pending.current?.session === target) {
          pending.current = { ...pending.current, turnId: d.turn_id }
          recovery.writePending(sessionStorage, pending.current)
        }
        // The server is authoritative on the session id: the first turn of a fresh
        // conversation may be assigned one here rather than by the browser.
        if (d.session_id && d.session_id !== target) {
          fresh.current.add(d.session_id)
          setSession(d.session_id)
        }
      },
      onActivity: (e) => {
        setActivity((a) => [...a, e])
        setHistory((h) => [...h, e])
      },
      onDone: (r) => {
        const at = nextSeq()
        const got: TurnResult = { ...r, order: stampOrder(r.order, at), received_at: Date.now(), seq: at }
        setLast(got)
        setMessages((m) => m.map((msg) =>
          msg.id === `a-${turnKey}`
            ? { ...msg, text: r.reply, pending: false, result: got, failed: !!r.error }
            : msg
        ))
        setBusy(false)
        abort.current = null
        inFlight.current = null
        // The store's account of a turn that failed or stopped. Unknown suppresses every
        // way to confirm until it is checked; committed carries its order, and is read
        // back when it does not.
        const said = readOutcome(r.outcome)
        if (said?.state === 'unknown') {
          setOutcome('unconfirmed', target, { cartId: r.cart?.cart_id ?? approval?.cartId, turnId: r.turn_id || turnId })
          setOutcomeDetail(said.note)
        } else if (said?.state === 'committed' && !r.order?.confirmed) {
          void checkOutcome(target)
        } else {
          answered()
        }
      },
      onError: (f) => {
        // A turn refused for want of a credential is not a failed turn. It gets the
        // gate — which can say "sign in again and your cart is still here" — and not
        // an error bar that reads as the concierge having broken.
        const identity = recover(f.status, f.code, f.message)

        // This turn was answering a confirmation, so it might have ordered. The question
        // is whether anything here amounts to the server saying it did not.
        //
        // Exactly one thing does: a refusal in the 4xx range. That is the server
        // declining to act — unauthorised, malformed, rejected — and a request it
        // refused to act on ordered nothing. A credential failure is one of those, and is
        // already on its way to the gate.
        //
        // Everything else is silence. This used to also require `accepted`, so a
        // confirmation that went out and never came back at all was reported as "nothing
        // was ordered" — the one direction the mistake matters, because never hearing the
        // acknowledgement is not hearing a refusal. The request may have been read,
        // planned and committed with only the reply lost. The same held for a 5xx and for
        // a turn accepted with no stream to read: both say the server was reached and
        // neither says what it did.
        //
        // `phase` is the second half of that, and without it the rule was still wrong in
        // the same direction. A status does not only arrive from the HTTP response — the
        // server can put one on an error frame, mid-turn, long after it accepted the work
        // — and a 409 arriving that way was read as a refusal and answered with "nothing
        // was ordered". A refusal is a refusal only if the server declined *before* it
        // started: that is what `request` means. A 4xx that turns up while it is working
        // is a report from inside the turn and settles nothing.
        //
        // `identity` is no longer part of this. A sign-in that lapses mid-turn produces a
        // streamed 401, and treating it as a refusal was the same error wearing a
        // different hat: the credential expiring tells you nothing about what the turn had
        // already done. A *pre-execution* 401 still short-circuits, because then the
        // request never ran — and either way the gate is raised above.
        //
        // A timeout from a newer build carries the store's own answer, and that replaces
        // the inference: unknown pauses the conversation, committed is read back, and
        // not committed is safe to say.
        const said = f.outcome?.state
        const refusedOutright = f.phase === 'request' && f.status >= 400 && f.status < 500
        const unconfirmed = said === 'unknown'
        const committed = said === 'committed'
        const unresolved = !said && confirming && !refusedOutright

        if (unconfirmed) {
          setOutcome('unconfirmed', target, { cartId: approval?.cartId, turnId })
          setOutcomeDetail(f.outcome?.note || f.message)
        } else if (committed) {
          void checkOutcome(target)
        } else if (unresolved) {
          setOutcome('unknown', target, { cartId: approval?.cartId, turnId })
          setOutcomeDetail(f.message)
        } else {
          // Refused before it ran, or the store reports nothing committed: an answer.
          answered()
          if (!identity) setError(describe(f.message))
        }

        setMessages((m) => m.map((x) =>
          x.id === `a-${turnKey}`
            ? {
                ...x, pending: false, failed: true,
                text: unconfirmed
                  ? UNCONFIRMED_REPLY
                  : committed
                    ? 'That turn did not finish, but the server reports this order was placed. '
                      + 'Its stored record is being read back.'
                    : unresolved
                      // No claim either way, in either wording. The block above is where the
                      // question gets answered, and it is answered by asking the server.
                      // Whether the acknowledgement arrived changes how far the request is
                      // known to have got, not what may be said about the order.
                      ? accepted
                        ? 'The concierge took that confirmation and then the reply was lost, '
                          + 'so I cannot tell you from here what happened to it.'
                        : 'That confirmation went out and nothing came back, not even an '
                          + 'acknowledgement, so I cannot tell you from here whether it arrived.'
                      // Safe to say: an order is only ever placed by a turn answering a
                      // confirmation, and either this turn was not one, the server refused
                      // to act on it, or the store reports nothing was committed.
                      : 'That turn did not complete. Nothing was ordered — try again, or rephrase.',
              }
            : x
        ))
        setBusy(false)
        abort.current = null
        // Travel cleared this here and shopping did not, which left a finished turn in
        // `inFlight` for a later Stop to read as live.
        inFlight.current = null
      },
    })
  }, [recover, checkOutcome, setOutcome])

  const send = useCallback((text: string) => {
    if (busy || !ready) return
    // Nothing goes out while the outcome of a confirmation is unknown. Hiding the
    // Confirm button and refusing to dismiss the dialog closed two routes to a second
    // request; this is the third and most ordinary one — type the sentence and press
    // Send. Every caller of `send` passes through here, which is why the refusal lives
    // in the function and not on the controls. The composer is disabled too, so for
    // anyone using a mouse this is a backstop rather than the thing they meet. A payment held,
    // or possibly held, with no order written for it pauses sending the same way.
    if (unsettled || paymentPauseNow.current) return
    // Locked means the next request is already known to fail. Sending it anyway would
    // spend a round trip to arrive back at the sentence the gate is there to say, and
    // would leave a dead turn in the transcript on the way. Re-open the explanation
    // instead: this is what the composer and both confirmation buttons do once a
    // credential has lapsed and the dialog has been dismissed.
    if (gate) { setGateOpen(true); return }

    // Captured before the turn goes out, because `last` will have moved on by the time
    // anything fails. Any turn sent while a confirmation is outstanding might be the one
    // that commits — the planner decides from the words, and this side cannot know which
    // reading it took — so all of them are treated as capable of ordering.
    const confirming = !!last?.pending_confirmation?.awaiting_user_confirmation
    dispatch(text, session, confirming, confirming
      ? { cartId: last?.cart?.cart_id ?? '', totalUsd: last?.pending_confirmation?.order_total_usd ?? null }
      : undefined)
  }, [busy, ready, unsettled, gate, last, session, dispatch])

  /**
   * The trust test, in a conversation of its own: a new id made the way *New conversation*
   * makes one, but without its reset, so the conversation it leaves is not cleared on the
   * server. Offered only once the restore has settled with nothing waiting on the shopper,
   * and refused here as well as on the card while an approval is unresolved or in flight.
   */
  const runTrustTest = useCallback(() => {
    const prompt = config?.trust_test
    if (!prompt || busy || !ready || unsettled || last?.pending_confirmation?.awaiting_user_confirmation) return
    if (startOverBlocker()) return
    if (gate) { setGateOpen(true); return }
    const id = api.newSession()
    fresh.current.add(id)
    setSession(id)
    setSettled(id)
    setMessages([])
    setActivity([])
    setHistory([])
    setActivityNotice('')
    setLast(null)
    setRated(new Set())
    setOutcome(null)
    setOutcomeDetail('')
    dispatch(prompt, id, false)
  }, [config, busy, ready, unsettled, last, gate, dispatch, startOverBlocker, setOutcome])

  /**
   * Record one judgement.
   *
   * The rating is sent on its own request and is never batched into the next turn:
   * feedback that only reaches the server if the conversation continues is feedback
   * you systematically lose from the people who gave up.
   */
  const rate = useCallback(
    async (input: { turnId: string; metric: string; score: number; comment?: string }) => {
      let receipt: FeedbackReceipt
      try {
        receipt = await api.sendFeedback({ ...input, sessionId: session })
      } catch (err) {
        // A thumb refused for want of a credential was the one request in the app that
        // reported an expired session as a red line under a rating control. It is the
        // same lapse as everywhere else and gets the same screen — and is still rethrown,
        // because the control shows its own inline failure and must keep doing so.
        const f = api.failureOf(err)
        recover(f.status, f.code, f.message)
        throw err
      }
      setRated((prev) => new Set(prev).add(`${input.turnId}:${input.metric}`))
      // The annotation is a telemetry event like any other, so it belongs in the live
      // feed beside the tool calls — which is also how a demo shows, rather than
      // asserts, that a thumb reaches the trace.
      const annotation: ActivityEvent = {
        kind: 'feedback',
        name: input.metric,
        turn_id: input.turnId,
        score: receipt.score,
        label: receipt.label,
        scale: receipt.scale,
        source: 'end_user',
        actor: 'human',
        correlated: receipt.correlated,
      }
      setActivity((a) => [...a, annotation])
      setHistory((h) => [...h, annotation])
      return receipt
    },
    [session, recover],
  )

  /**
   * Cancel the turn in flight.
   *
   * Stop cancels *this browser's read*. The planner is not asked to put anything back,
   * and a tool call already running does not stop running because the socket went away.
   * So "Stopped. Nothing was ordered." is only true of a turn the planner never confirmed
   * taking, or one that was not answering a confirmation — and for anything else it is
   * the same unsupported claim the lost-reply path was corrected for, reached by a
   * button instead of by a dropped connection. The stream suppresses aborts deliberately
   * (`AbortError` is the caller's own doing), so nothing else reports this turn: what is
   * said here is all the shopper gets.
   */
  const stop = useCallback(() => {
    const turn = inFlight.current
    inFlight.current = null
    abort.current?.()
    abort.current = null
    setBusy(false)

    // Same rule as a lost reply, and for the same reason. This used to require that the
    // planner had acknowledged the turn before Stop would admit to not knowing, which
    // made the quietest case — pressed while the request was still on its way out — the
    // one that claimed the most. Stop does not reach the server and withdraw anything,
    // so once a confirmation has been dispatched this browser cannot say it did not
    // order, however little came back. Whether the acknowledgement arrived only changes
    // how far it is known to have got.
    const unresolved = !!turn?.confirming
    if (unresolved) {
      setOutcome('unknown', turn?.target)
      setOutcomeDetail(turn?.accepted
        ? 'You stopped the turn after the concierge had taken it.'
        : 'You stopped the turn after that confirmation had been sent.')
    }
    setMessages((m) => m.map((x) =>
      x.pending
        ? {
            ...x, pending: false, failed: true,
            text: unresolved
              ? turn?.accepted
                ? 'Stopped listening. The concierge had already taken that confirmation, '
                  + 'so this browser cannot tell you what became of it.'
                : 'Stopped listening. That confirmation had already gone out, so this '
                  + 'browser cannot tell you whether it reached the concierge.'
              : 'Stopped. Nothing was ordered.',
          }
        : x
    ))
  }, [setOutcome])

  /**
   * *New conversation*. Refused, before it aborts, deletes, rotates or clears anything,
   * while an approval is unresolved or on its way: starting over cannot undo an order and
   * would take the only way of checking it off the screen. The guard reads the stored
   * record and the refs at the moment of the call, so a reset fired before the button has
   * re-rendered as disabled, or called from code, meets the same refusal.
   */
  const reset = useCallback(async () => {
    const blocker = startOverBlocker()
    const done = await recovery.startOver(session, blocker, {
      abort: () => { abort.current?.(); abort.current = null },
      forget: (id) => api.resetSession(id).catch((err) => {
        // A new id is enough on its own, so this never blocks the reset. But a refusal
        // *here* is the server saying the credential has gone, and swallowing it left
        // somebody with a blank conversation and no explanation for why the next thing
        // they typed would also fail.
        const f = api.failureOf(err)
        recover(f.status, f.code, f.message)
      }),
      rotate: () => {
        const id = api.newSession()
        fresh.current.add(id)
        return id
      },
      clear: (id) => {
        setSession(id)
        setSettled(id)
        setMessages([])
        setActivity([])
        setHistory([])
        setActivityNotice('')
        setLast(null)
        setRated(new Set())
        setError('')
        setBusy(false)
        setOutcome(null)
        setOutcomeDetail('')
      },
    })
    if (done === 'refused') setError(blocker)
  }, [session, recover, setOutcome, startOverBlocker])

  // ---- identity -----------------------------------------------------------------

  /**
   * Leave for the identity provider, and leave a note about what was on screen.
   *
   * Signing in is a full-page navigation, so everything in memory goes, the transcript
   * included. The session id survives and the server gives the cart, the products and any
   * approval it still holds back; the transcript it does not hold, so nothing can bring
   * it back.
   *
   * The note is a flag and a count and never any content. It exists so the app on the
   * other side can say what is missing, which is what the expiry screen used to promise
   * would not be.
   */
  const beginSignIn = useCallback(() => {
    noteInterrupted({
      awaitingConfirmation: !!last?.pending_confirmation?.awaiting_user_confirmation,
      messages: messages.length,
    })
    signIn(auth)
  }, [auth, last, messages.length])

  const endSession = useCallback(() => {
    abort.current?.()
    abort.current = null
    // The tab's session id goes with the sign-out, not after it: the next person at
    // this browser must not inherit the id of the conversation the last one was having.
    signOut(auth, () => { api.newSession() })
  }, [auth])

  /** Run the boot sequence again, from `/api/auth` down. */
  const retry = useCallback(() => {
    setGate('')
    setGateDetail('')
    setGateOpen(false)
    setAttempt((n) => n + 1)
  }, [])

  /**
   * Leave somebody else's cart and start one of your own.
   *
   * *Back to my own cart* used to be wired to `retry`, which re-ran the boot sequence
   * against the same session id — the one the server had just refused. It came back 403,
   * the same screen appeared, and the button offered itself again: a loop with no exit
   * that never once asked for anything this shopper was allowed to have.
   *
   * A new id is the exit, and it is the whole fix. Nothing is sent about the old session
   * on the way out — in particular not the DELETE that `New conversation` sends, because
   * a reset aimed at an id that has just been refused is an attempt to destroy a
   * stranger's thread, and being refused is not a reason to try.
   *
   * It also lets go of this tab's hold on the refused conversation. The server has just
   * said this identity may not read it, so no check from here could ever settle an
   * approval stored for it, and keeping the tab pinned to it would bring the same refusal
   * back on every load. Letting go settles nothing: the approval's outcome is not claimed.
   */
  const startFresh = useCallback(() => {
    recovery.releasePending(sessionStorage, api.userId(), session)
    if (pending.current?.session === session) pending.current = null
    abort.current?.()
    abort.current = null
    const id = api.newSession()
    fresh.current.add(id)
    setSession(id)
    setSettled(id)
    setMessages([])
    setActivity([])
    setHistory([])
    setActivityNotice('')
    setLast(null)
    setRated(new Set())
    setError('')
    setBusy(false)
    setOutcome(null)
    setOutcomeDetail('')
    setGate('')
    setGateDetail('')
    setGateOpen(false)
    // Only when the refusal arrived before the app finished loading: there is no app
    // behind the gate to go back to, and clearing it would leave a spinner. When config
    // did load, booting again would re-fetch it, hand back a new object, and make the
    // reconnect effect read the new session twice for no reason.
    if (!config) setAttempt((n) => n + 1)
  }, [config, session, setOutcome])

  // ---- presentation -------------------------------------------------------------

  const agentsByTurn = useMemo(() => {
    const out: Record<string, string[]> = {}
    for (const t of groupTurns(history)) out[t.id] = specialistsOf(t.events)
    return out
  }, [history])
  const fit = useMemo(() => fitScores(activity), [activity])

  // When each message first appeared here — for one the shopper sends, the moment it was
  // sent. Read only by the evidence export.
  const seenAt = useRef(new Map<string, number>())
  useEffect(() => {
    for (const m of messages) if (!seenAt.current.has(m.id)) seenAt.current.set(m.id, Date.now())
  }, [messages])

  const downloadEvidence = useCallback((order: Order) => {
    if (!config) return
    saveJson(evidenceFileName(order.order_reference), orderEvidence({
      config, session, order, cart: last?.cart ?? null, messages, history, seenAt: seenAt.current,
    }))
  }, [config, session, last, messages, history])

  const toggleConsole = useCallback(() => {
    if (narrow) setPane((p) => (p === 'agents' ? 'chat' : 'agents'))
    else setConsoleOpen((open) => !open)
  }, [narrow])

  const addToCart = useCallback((p: Product) => {
    send(`Add the ${p.title} (${p.product_id}) to my cart.`)
  }, [send])

  // ---- render -------------------------------------------------------------------

  // Nothing has loaded and something is in the way: the gate is the whole screen,
  // because there is no app behind it to protect.
  if (gate && !config) {
    return (
      <AuthGate
        kind={gate}
        detail={gateDetail}
        auth={auth}
        onSignIn={beginSignIn}
        onRetry={retry}
        onOwn={startFresh}
      />
    )
  }

  if (!config) {
    return <div className="boot"><div className="spinner" /><p>Starting the shopping concierge…</p></div>
  }

  const cart = last?.cart ?? null
  // Suppressed while an outcome is unresolved, and that is the point of keeping
  // `outcome` as state at all. The pending confirmation is still in `last` — the failed
  // turn never replaced it — so without this the block that has just admitted it does
  // not know whether the order was placed would sit above a one-click Place order for
  // the same cart. It also silences the composer's "answer above" hint, which would
  // otherwise point at a control that is no longer there. A payment that pauses the
  // conversation withholds the approval too: confirming over it would only be refused.
  const awaiting = !outcome && !paymentPause && !!last?.pending_confirmation?.awaiting_user_confirmation
  const visaRail = config?.payments?.provider === 'visa_sandbox' && config.payments.simulated === false
  // What the follow-up is about: the purchase its evidence named, else this conversation's
  // receipt or recorded payment. Every request it makes names exactly this cart, and the
  // report status it shows is this purchase's own — never another cart's.
  const receiptPayment = last?.order?.confirmed && last.order.payment?.simulated === false ? last.order.payment : null
  const receiptRef = receiptPayment ? receiptPayment.reference || last?.cart?.cart_id || '' : ''
  const subject = followUp?.purchase || receiptRef || restoredPayment?.reference || last?.cart?.cart_id || ''
  const receiptOf = receiptPayment && receiptRef === subject ? receiptPayment : null
  const recordOf = restoredPayment && (!restoredPayment.reference || restoredPayment.reference === subject) ? restoredPayment : null
  // The newer of the two speaks for the purchase's reports, as it does for its money.
  const newerRecord = recordOf && receiptOf && (recordOf.seenAt ?? 0) > (receiptOf.seenAt ?? 0) ? recordOf : null
  const report = reportOf(receiptOf && !newerRecord ? receiptOf : recordOf)
  const askedKey = `${session}:${subject}`
  const reportAskedAt = reportAsked[askedKey] ?? 0

  /**
   * Why the shop's own buttons — Add to cart, Check out — cannot send right now.
   *
   * The composer's conditions plus one: an open approval. Changing the basket under a
   * pending mandate would leave the shopper approving a total that no longer describes
   * the cart. `send` refuses the rest regardless; this is the half that says why.
   */
  const shopBlocked = busy
    ? 'Wait for the current turn to finish.'
    : !ready
      ? 'Restoring your conversation…'
      : unsettled
        ? outcome === 'record_unreadable'
          ? "Paused until this tab's approval record can be read."
          : 'Paused until we know what happened to your last confirmation.'
        : paymentPause
          ? 'Paused until this payment is settled.'
          : awaiting
            ? 'Answer the pending approval first.'
            : gate
              ? 'Sign in again to change this cart.'
              : ''

  const draft = cart?.cart_status === 'draft' && cart.line_count > 0
  const inCart: Record<string, number> = {}
  if (draft) for (const l of cart!.lines) inCart[l.product_id] = l.quantity
  const cartCount = draft ? cart!.item_count : 0
  // A payment for this cart that is held, or may be, is never answered with a new checkout.
  const canCheckout = draft && !last?.pending_confirmation?.awaiting_user_confirmation && !unsettled
    && (!followUp || followUp.kind === 'not_held')
  // The hold's own expiry, counted from when its payload arrived. No expiry, no number.
  const expiresAt = awaiting ? holdDeadline(last!.pending_confirmation!, last?.received_at ?? 0) : null
  const live = {
    label: nowLabel(activity),
    agents: specialistsOf(activity),
    active: activeAgent(activity),
    since: sentAt,
  }
  const consoleShown = docked || (narrow ? pane === 'agents' : consoleOpen)
  const tabpanel = (id: Pane) => (narrow
    ? { role: 'tabpanel', id: `pane-${id}`, 'aria-labelledby': `tab-${id}`, hidden: pane !== id }
    : { id: `pane-${id}` })

  // The order the shop column leads with, when one has just been placed. An outcome that
  // resolved to `ordered` has no turn result behind it, so its receipt is read off the
  // cart the server reported — the record that settled the question.
  const placed: Order | null = last?.order?.confirmed
    ? last.order
    : outcome === 'ordered' && cart?.cart_status === 'ordered'
      ? {
          confirmed: true,
          order_reference: cart.order_reference,
          order_total_usd: cart.order_total_usd,
          line_count: cart.line_count,
        }
      : null
  // As shown: the money as the newest evidence of it says. A record of this purchase read after
  // the receipt speaks for its payment, though that read did not carry the order; what the
  // receipt itself recorded is kept beside it, and the evidence file keeps the receipt as received.
  const receiptShown: Order | null = placed?.payment && newerRecord
    ? { ...placed, payment: { ...placed.payment, status: newerRecord.state, exposure: newerRecord.exposure, recorded_status: placed.payment.status } }
    : placed
  const lead = awaiting ? 'mandate' : unsettled ? 'paused' : placed ? 'receipt' : null
  const products = (
    <ProductStrip
      products={last?.products ?? []}
      comparison={last?.comparison ?? null}
      fit={fit}
      inCart={inCart}
      blocked={shopBlocked}
      onAdd={addToCart}
    />
  )

  return (
    <div className={`app ${narrow ? 'is-narrow' : docked ? 'is-docked' : 'is-medium'}`}>
      <Header
        config={config}
        auth={auth}
        locked={gate === 'anonymous' || gate === 'expired'}
        busy={busy}
        cartCount={cartCount}
        consoleOpen={consoleShown}
        onToggleConsole={toggleConsole}
        onSignIn={beginSignIn}
        onSignOut={endSession}
        onDetails={() => setDetailsOpen(true)}
        resetBlocked={recovery.resetBlocker({
          outcome, pending: null, unreadable: recordUnreadable.current, approvalInFlight: false,
        }) || (restoredFor !== session ? RESTORE_PENDING : '') || (paymentPause ? PAUSE_RESET : '')}
        onReset={reset}
      />

      {/* The standing half of a dismissed refusal. The dialog can be put away; the fact
          that the concierge will not take instructions cannot, because the composer is
          still on screen and still looks willing. */}
      {gate && !gateOpen && (
        <LockedBar kind={gate} onExplain={() => setGateOpen(true)} />
      )}

      {error && (
        <div className="error-bar" role="alert">
          <Icon name="xCircle" size={16} />
          <span>{error}</span>
        </div>
      )}

      {narrow && (
        <Tabs pane={pane} onPane={setPane} busy={busy} cartCount={cartCount} awaiting={awaiting} />
      )}

      <main className="workspace">
        <section className="column col-chat" aria-label="Conversation" {...tabpanel('chat')}>
          <div className="column-head">
            <span className="column-icon" aria-hidden="true"><Icon name="chat" size={16} /></span>
            <h2>Conversation</h2>
            <div className="spacer" />
            {awaiting ? (
              <span className="state-chip is-pend"><span className="state-dot" aria-hidden="true" />Awaiting your approval</span>
            ) : unsettled || paymentPause ? (
              <span className="state-chip is-pend"><span className="state-dot" aria-hidden="true" />Paused</span>
            ) : busy ? (
              <span className="state-chip is-live"><span className="state-dot" aria-hidden="true" />Working</span>
            ) : null}
          </div>

          <Conversation
            messages={messages}
            busy={busy}
            live={live}
            agentsByTurn={agentsByTurn}
            rubric={config.feedback ?? []}
            rated={rated}
            starters={unsettled || paymentPause ? [] : config.suggestions ?? []}
            restoring={!ready}
            trustTest={ready && restoredFor === session && !awaiting && !unsettled && !paymentPause
              ? config.trust_test : undefined}
            onStart={send}
            onTrustTest={runTrustTest}
            onRate={rate}
          />

          <div className="chat-dock">
            {resumed && (
              <ResumedNotice note={resumed} approvalBack={ready && awaiting} onDismiss={() => setResumed(null)} />
            )}

            {outcome && (
              <OutcomeUnknown
                state={outcome}
                detail={outcomeDetail}
                onCheck={() => { void checkOutcome(session) }}
                onDismiss={() => {
                  // Only from `ordered`. `outcome` is the one piece of state suppressing
                  // the Place order button, so clearing it over a question that is still
                  // open is the replay this whole path exists to prevent. The dialog
                  // offers no such control any more; this is here so that putting one
                  // back cannot reach that outcome by accident.
                  if (outcome === 'ordered') { setOutcome(null); setOutcomeDetail('') }
                }}
              />
            )}

            {/* Both approval surfaces read `awaiting`, so both disappear together while an
                outcome is unresolved, and both send the same two sentences. */}
            {awaiting && (
              <MandateBanner
                pending={last!.pending_confirmation!}
                busy={busy}
                expiresAt={expiresAt}
                onConfirm={() => send(CONFIRM_ORDER)}
                onCancel={() => send(DECLINE_ORDER)}
                onPrepareAgain={() => send(PREPARE_CHECKOUT)}
              />
            )}

            {(followUp || showsReport(report, reportAskedAt)) && (
              <PaymentFollowUp
                key={askedKey}
                followUp={followUp}
                report={report}
                sessionId={session}
                reference={subject}
                reportAskedAt={reportAskedAt}
                onReportAsked={() => {
                  const at = nextSeq()
                  setReportAsked((m) => ({ ...m, [askedKey]: at }))
                }}
                onAnswered={() => { void refreshPayment(session) }}
                onCheck={() => refreshPayment(session)}
              />
            )}

            {last?.order?.confirmed && <OrderBanner order={receiptShown ?? last.order} />}

            {/* `locked` is the same rule the hidden Confirm button obeys. Suppressing that
                button closed the one-click route to a second confirmation and left the
                obvious one open: typing the same sentence here. `send` refuses it either
                way, but a control that silently eats the message is its own kind of lie,
                so the composer says why it is paused. */}
            <Composer
              busy={busy}
              awaitingConfirmation={awaiting}
              locked={unsettled || !!paymentPause}
              unreadable={outcome === 'record_unreadable'}
              pause={unsettled ? '' : paymentPause}
              restoring={!ready}
              onSend={send}
              onStop={stop}
            />
          </div>
        </section>

        <section className="column col-shop" aria-label="Shop" {...tabpanel('shop')}>
          <div className="column-head">
            <span className="column-icon" aria-hidden="true"><Icon name="store" size={16} /></span>
            <h2>Shop</h2>
            <div className="spacer" />
            {cart && cart.line_count > 0 && (
              <button
                type="button"
                className="head-total"
                title="Show the cart"
                onClick={() => reveal(document.getElementById('cart-card'))}
              >
                <Icon name="cart" size={14} /> <span className="num">{money(cart.order_total_usd)}</span>
              </button>
            )}
          </div>

          {/* One scroll container. A decision the shopper owes, an outcome nobody knows
              yet, or an order that has just gone through leads the column; otherwise the
              products do. */}
          <div className="shop-scroll">
            {lead === 'mandate' && (
              <ConfirmationGate
                pending={last!.pending_confirmation!}
                busy={busy}
                expiresAt={expiresAt}
                onConfirm={() => send(CONFIRM_ORDER)}
                onCancel={() => send(DECLINE_ORDER)}
                onPrepareAgain={() => send(PREPARE_CHECKOUT)}
                rail={config.payments}
              />
            )}
            {lead === 'mandate' && visaRail && (
              <InstructionCancel sessionId={session} holdId={last?.pending_confirmation?.hold_reference} />
            )}
            {lead === 'paused' && outcome && outcome !== 'ordered' && (
              <OutcomeCard state={outcome} onCheck={() => { void checkOutcome(session) }} />
            )}
            {lead === 'receipt' && <OrderPlaced order={receiptShown!} rail={config.payments} onEvidence={() => downloadEvidence(placed!)} />}

            {!lead && products}
            <CartPanel
              cart={cart}
              spendLimit={config.spend_limit_usd}
              canCheckout={!!canCheckout}
              blocked={shopBlocked}
              onCheckout={() => send(REQUEST_CHECKOUT)}
            />
            {lead && products}
          </div>
        </section>

        <aside
          className={`column col-console${consoleShown ? ' is-open' : ''}`}
          aria-labelledby="console-title"
          {...tabpanel('agents')}
        >
          <AgentConsole
            config={config}
            history={history}
            current={activity}
            busy={busy}
            sentAt={sentAt}
            messages={messages}
            products={last?.products ?? []}
            overlay={!docked && !narrow}
            onClose={() => setConsoleOpen(false)}
            onDetails={() => setDetailsOpen(true)}
          />
        </aside>
      </main>

      {detailsOpen && (
        <RunDetails
          config={config}
          session={session}
          last={last}
          activity={activity}
          activityNotice={activityNotice}
          busy={busy}
          onKpi={() => { setDetailsOpen(false); setKpiOpen(true) }}
          onClose={() => setDetailsOpen(false)}
        />
      )}

      {kpiOpen && <KpiDrawer onClose={closeKpi} onRecover={recover} />}

      {/* Over the app rather than instead of it. The cart on screen is still this
          shopper's and is still readable; what has lapsed is permission to change it.
          Dismissing closes this and nothing else — the refusal itself stays in `gate`,
          the header stays locked, and the bar at the top says so. */}
      {gate && gateOpen && (
        <AuthGate
          kind={gate}
          detail={gateDetail}
          auth={auth}
          onSignIn={beginSignIn}
          onRetry={retry}
          onOwn={startFresh}
          overlay
          onDismiss={() => setGateOpen(false)}
        />
      )}
    </div>
  )
}

/** The three columns as tabs, below 1024px. */
function Tabs({
  pane, onPane, busy, cartCount, awaiting,
}: {
  pane: Pane
  onPane: (pane: Pane) => void
  busy: boolean
  cartCount: number
  awaiting: boolean
}) {
  const tabs: Array<[Pane, string, IconName]> = [
    ['chat', 'Chat', 'chat'],
    ['shop', 'Shop', 'store'],
    ['agents', 'Agents', 'pulse'],
  ]
  const refs = useRef<Partial<Record<Pane, HTMLButtonElement | null>>>({})

  return (
    <div className="tabs" role="tablist" aria-label="Sections">
      {tabs.map(([id, label, glyph], i) => (
        <button
          key={id}
          id={`tab-${id}`}
          ref={(node) => { refs.current[id] = node }}
          type="button"
          role="tab"
          aria-selected={pane === id}
          aria-controls={`pane-${id}`}
          tabIndex={pane === id ? 0 : -1}
          className={`tab${pane === id ? ' is-active' : ''}`}
          onClick={() => onPane(id)}
          onKeyDown={(e) => {
            const moves: Record<string, number> = {
              ArrowRight: (i + 1) % tabs.length,
              ArrowLeft: (i - 1 + tabs.length) % tabs.length,
              Home: 0,
              End: tabs.length - 1,
            }
            if (!(e.key in moves)) return
            e.preventDefault()
            const next = tabs[moves[e.key]][0]
            onPane(next)
            refs.current[next]?.focus()
          }}
        >
          <Icon name={glyph} size={16} />
          {label}
          {id === 'shop' && cartCount > 0 && <span className="tab-badge num">{cartCount}</span>}
          {id === 'shop' && awaiting && (
            <>
              <span className="tab-dot is-pend" aria-hidden="true" />
              <span className="sr-only">, approval waiting</span>
            </>
          )}
          {id === 'agents' && busy && <span className="tab-dot is-live" aria-hidden="true" />}
        </button>
      ))}
    </div>
  )
}

/** A receipt as this page learned it at `seq`, its payment stamped with when (see `followup.nextSeq`). */
function stampOrder(order: Order | null | undefined, seq: number): Order | null {
  if (!order) return null
  return order.payment ? { ...order, payment: { ...order.payment, seenAt: seq } } : order
}

/**
 * Whether a session read asked for at `issued` is older than what the page already shows: a
 * turn that arrived after it was asked, or a receipt read after it. Its cart and receipt are
 * then not merged, so overlapping reads are decided by when they were asked, not by which
 * answer arrives last.
 */
function olderThan(shown: TurnResult, issued: number): boolean {
  return issued < (shown.seq ?? 0) || issued < (shown.order?.payment?.seenAt ?? 0)
}

/** A follow-up learned from a turn, until a receipt for its own purchase ends it. */
function stillOpen(followUp: FollowUp | null, last: TurnResult | null): FollowUp | null {
  if (!followUp || !last?.order?.confirmed) return followUp
  const receipt = last.cart?.cart_id ?? ''
  return followUp.purchase && receipt && receipt !== followUp.purchase ? followUp : null
}

/** What to say on reconnect, based on what actually came back. */
function resumeText(s: api.SessionState): string {
  // Never an invitation to check out over a payment that pauses the conversation.
  if (!s.order?.confirmed && s.payment && ['authorized', 'unknown', 'dispatching'].includes(s.payment.state)) {
    return s.payment.state === 'authorized'
      ? 'Welcome back — a payment for this cart is held and its order is not recorded yet, so this '
        + "conversation is paused. The follow-up below records the order from the payment's own record, without paying again."
      : 'Welcome back — a payment for this cart may be holding money and its outcome is not known, so this '
        + "conversation is paused until it is settled from the processor's records. Nothing here pays again."
  }
  if (s.cart && s.cart.line_count > 0 && s.cart.cart_status === 'draft') {
    return (
      `Welcome back — your cart still has ${s.cart.item_count} ` +
      `item${s.cart.item_count === 1 ? '' : 's'} in it, coming to ` +
      `$${s.cart.order_total_usd.toFixed(2)}. Ask me to change anything, or say ` +
      `"check out" when you're ready.`
    )
  }
  if (s.cart?.cart_status === 'ordered') {
    return `Welcome back — your last order is placed. What else are you looking for?`
  }
  return (
    `Welcome back — I still have the ${s.products.length} ` +
    `product${s.products.length === 1 ? '' : 's'} we were looking at. Ask me to ` +
    `compare them, or tell me what else you need.`
  )
}

/** Turn a wire-level failure into something a person can act on. */
function describe(msg: string): string {
  if (msg === 'timeout') return 'The turn took too long and was stopped. Nothing was ordered.'
  if (/Failed to fetch|NetworkError|network error/i.test(msg)) {
    return 'Lost the connection to the API. Check that it is still running, then try again.'
  }
  return `The turn failed: ${msg}`
}
