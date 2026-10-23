/**
 * The only module that talks to the server.
 *
 * Everything is same-origin: in production the API serves the built bundle from `/`,
 * and in development Vite proxies `/api` to the Python process. So no base URL, no
 * CORS, no credentials mode — and the code below is identical in both.
 */

import type {
  Config, ActivityEvent, TurnResult, Itinerary, FeedbackMetric, FeedbackReceipt,
  Booking, DurableOutcome, PendingConfirmation, RestoredPayment,
} from './types'
import { readOutcome } from './turn'

/** Header the API reads to decide which traveller a request belongs to. */
const USER_HEADER = 'x-client-user-id'

/**
 * The session id lives in `sessionStorage`, not `localStorage`, and that is the whole
 * point rather than an implementation detail.
 *
 * `sessionStorage` is per-tab. The server scopes a trip to its session id, so two
 * tabs get two independent trips — which is the behaviour a person expects when they
 * open a second tab to compare a different itinerary, and which a shared
 * `localStorage` key would quietly destroy by making both tabs edit one trip.
 */
const SESSION_KEY = 'ac-travel.session'
const USER_KEY = 'ac-travel.user'

export function sessionId(): string {
  let id = sessionStorage.getItem(SESSION_KEY)
  if (!id) {
    id = 's-' + Math.random().toString(36).slice(2, 12)
    sessionStorage.setItem(SESSION_KEY, id)
  }
  return id
}

export function newSession(): string {
  const id = 's-' + Math.random().toString(36).slice(2, 12)
  sessionStorage.setItem(SESSION_KEY, id)
  return id
}

/**
 * Make `id` this tab's conversation: the one an unresolved approval was sent in. Read
 * back before the first render, so removing the session key alone cannot move the tab
 * off a conversation whose last approval is still unresolved.
 */
export function adoptSession(id: string): string {
  sessionStorage.setItem(SESSION_KEY, id)
  return id
}

/**
 * The traveller id this browser asserts when — and only when — the server has said it
 * authenticates nobody.
 *
 * In a deployed system the id comes from whatever sits in front of the app after it has
 * authenticated someone, and the browser is not trusted to assert it. On a laptop there
 * is no identity provider, so `demo` mode lets the browser pick a random id per profile.
 * That is enough to demonstrate the store partitioning honestly — two browsers get two
 * travellers and cannot see each other's trips — without pretending to be authentication.
 *
 * `headers` below is what keeps the two apart.
 */
export function userId(): string {
  let id = localStorage.getItem(USER_KEY)
  if (!id) {
    id = 'demo-' + Math.random().toString(36).slice(2, 10)
    localStorage.setItem(USER_KEY, id)
  }
  return id
}

/** What the server says about signing in here. See `/api/auth`, which is public. */
export interface AuthInfo {
  /** `demo` | `platform` | `bearer`. */
  mode: string
  /** Whether this deployment authenticates anyone at all — the attestation, not the flag. */
  identity_verified: boolean
  /** Whether a person can complete a sign-in from this browser. */
  browser_sign_in: boolean
  /** Same-origin relative URLs, complete with their query. Empty when there is none. */
  sign_in_url: string
  sign_out_url: string
  /** Whether the credential on the request that asked resolved. */
  signed_in: boolean
  user_id: string
  display_name: string
  method: string
}

/** The last answer from `/api/auth`, which is what decides the header question below. */
let auth: AuthInfo | null = null

/**
 * A failed request, with why rather than only that.
 *
 * The status is the field the rest of the app branches on: a 401 is a person who needs
 * to sign in, a 403 is a person signed in as somebody else, a 503 is a deployment that
 * cannot identify anyone, and a 0 is a server that did not answer at all. Collapsing
 * those into one string — which is what this module used to throw — is how a page ends
 * up telling a customer to start a local Python process.
 */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly body: string

  constructor(status: number, code: string, message: string, body = '') {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.body = body
  }
}

/** Status, code and sentence for anything thrown out of this module. */
export function failureOf(err: unknown): { status: number; code: string; message: string } {
  if (err instanceof ApiError) return { status: err.status, code: err.code, message: err.message }
  return { status: 0, code: 'unreachable', message: (err as Error)?.message ?? 'network error' }
}

function headers(): Record<string, string> {
  const out: Record<string, string> = { 'content-type': 'application/json' }
  // Sent only where it means something. In `demo` mode this header *is* the traveller
  // id and the server honours it. In any verified mode the server ignores it and
  // records a guardrail event for the attempt — so sending it anyway would write an
  // "identity ignored" entry on every request this UI makes and bury the one that is
  // actually somebody trying it on.
  if (auth && !auth.identity_verified) out[USER_HEADER] = userId()
  return out
}

/** Turn a non-2xx response into an error that carries the server's own words. */
async function failure(res: Response): Promise<ApiError> {
  const body = await res.text().catch(() => '')
  let code = ''
  let message = ''
  try {
    // Two shapes, because the API refuses from two depths: `identity.refuse_asgi`
    // writes `{error, message}` at the middleware, and FastAPI wraps a route-level
    // `HTTPException` as `{detail: {...}}`.
    const parsed = JSON.parse(body) as Record<string, unknown>
    const inner = (parsed.detail ?? parsed) as Record<string, unknown>
    code = typeof inner.error === 'string' ? inner.error : ''
    message = typeof inner.message === 'string' ? inner.message : ''
    if (!message && typeof parsed.detail === 'string') message = parsed.detail
  } catch {
    /* Not JSON. The text itself is then the best description there is. */
  }
  return new ApiError(
    res.status,
    code,
    message || `${res.status} ${res.statusText}${body ? ` — ${body.slice(0, 300)}` : ''}`,
    body.slice(0, 1000),
  )
}

/**
 * One request, with the headers this deployment should be sent.
 *
 * Wraps `fetch` so that a server which never answered arrives as an `ApiError` with
 * status 0 rather than as a bare `TypeError`. An abort is re-thrown untouched: it is
 * the caller's own doing and the stream reader distinguishes it by name.
 */
async function call(path: string, init: RequestInit = {}): Promise<Response> {
  try {
    return await fetch(path, {
      ...init,
      headers: { ...headers(), ...((init.headers as Record<string, string>) ?? {}) },
    })
  } catch (err) {
    if ((err as Error)?.name === 'AbortError') throw err
    throw new ApiError(0, 'unreachable', (err as Error)?.message ?? 'network error')
  }
}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) throw await failure(res)
  return (await res.json()) as T
}

/**
 * How to sign in here, and whether this browser already has.
 *
 * The first call the app makes, before anything protected, for two reasons. It is the
 * only endpoint that answers an unauthenticated browser, so it is the only one that can
 * tell that browser what to do about it; and its `identity_verified` is what decides
 * whether `headers` may assert a traveller id.
 */
export async function getAuth(): Promise<AuthInfo> {
  const info = await json<AuthInfo>(await call('/api/auth'))
  auth = info
  return info
}

export async function getConfig(): Promise<Config> {
  return json<Config>(await call('/api/config'))
}

export interface SessionState {
  session_id: string
  itinerary: Itinerary | null
  activity: ActivityEvent[]
  activity_notice?: string
  /** A hold still waiting for the traveller, with the server's own expiry. Absent on older builds. */
  pending_confirmation?: PendingConfirmation | null
  /** The stored booking for this trip, with the record written onto it. Absent on older builds. */
  booking?: Booking | null
  /** A payment the server holds a record of for this trip, with no booking written for it. */
  payment?: RestoredPayment | null
  simulated: boolean
}

export async function getSession(id: string): Promise<SessionState> {
  const state = await json<SessionState>(await call(`/api/session/${encodeURIComponent(id)}`))

  // The answer is checked against the question before any caller can see it.
  //
  // The route builds this field from its own path parameter, so in a correct exchange it
  // cannot differ — which is exactly what makes it worth asserting rather than trusting.
  // If it ever does differ, something between this line and that route rewrote the
  // response, and the one thing that must not then happen is for the body to be merged
  // into the display as though it were this traveller's trip.
  //
  // It is here rather than in the callers because both of them merge. `checkOutcome`
  // bound its *terminal decision* to the session and merged the payload regardless, so a
  // mismatched reply could leave the conversation correctly locked and undetermined while
  // the itinerary panel showed the other response's booked trip; the reconnect on mount
  // never checked at all. One guard at the boundary covers both, and anything added later
  // inherits it.
  //
  // Status 0 deliberately. The HTTP call succeeded, so there is no status to report, and
  // 0 keeps this off the 4xx path where it would be misread as the server refusing to act.
  if (state.session_id !== id) {
    throw new ApiError(
      0,
      'session_mismatch',
      'The concierge answered about a different trip, so this browser ignored the reply.',
    )
  }
  if (state.activity_notice !== undefined && typeof state.activity_notice !== 'string') {
    throw new ApiError(0, 'activity_status_invalid', 'The saved activity status could not be read.')
  }

  return state
}

export async function resetSession(id: string): Promise<void> {
  await call(`/api/session/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

/** A manual payment request's answer. 200 and 409 are both answers, read by name; anything else throws. */
export interface MaintenanceAnswer {
  status: number
  body: Record<string, unknown>
}

async function answer(res: Response): Promise<MaintenanceAnswer> {
  if (res.status !== 200 && res.status !== 409) throw await failure(res)
  return { status: res.status, body: (await res.json()) as Record<string, unknown> }
}

/**
 * Ask the server to record the booking a held payment paid for (`recover`), or to deliver
 * an outcome report owed to Visa (`report`). One request per call, never retried here. Names
 * only the conversation and its own trip: who is asking is the request's own identity, and
 * the server refuses anything that is not theirs.
 */
export async function paymentMaintenance(
  action: 'recover' | 'report', sessionId: string, reference = '',
): Promise<MaintenanceAnswer> {
  return answer(await call(`/api/payments/${action}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: sessionId, reference }),
  }))
}

/**
 * Hand Visa's own authentication of a cancellation to the server, which verifies it before
 * anything is cancelled. `result` is what Visa's ceremony produced in this browser; this
 * function never makes one up, and is not called without one.
 */
export async function cancelInstruction(
  sessionId: string, holdId: string, result: Record<string, unknown>,
): Promise<MaintenanceAnswer> {
  return answer(await call('/api/payments/assurance', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: sessionId, hold_id: holdId, intent: 'cancel', result }),
  }))
}

export interface KpiReport {
  [key: string]: unknown
}

export async function getKpi(signal?: AbortSignal): Promise<KpiReport> {
  const report = await json<KpiReport | null>(await call('/api/kpi', { signal }))
  if (!report || typeof report !== 'object' || Array.isArray(report)
      || Object.keys(report).length === 0) {
    throw new ApiError(502, 'invalid_kpi_report', 'The metrics report was empty or unreadable.')
  }
  return report
}

/**
 * Rate one turn.
 *
 * Note what is not in the body: the trace id and the span id. The server looks those up
 * from the turn id against its own telemetry, so a rating can only ever land on a turn
 * this browser was actually served. Sending them from here would be more convenient and
 * would turn the endpoint into a way to write annotations onto anybody's traces.
 */
export async function sendFeedback(input: {
  turnId: string
  metric: string
  score: number
  sessionId: string
  comment?: string
}): Promise<FeedbackReceipt> {
  return json<FeedbackReceipt>(
    await call('/api/feedback', {
      method: 'POST',
      body: JSON.stringify({
        turn_id: input.turnId,
        metric: input.metric,
        score: input.score,
        session_id: input.sessionId,
        comment: input.comment ?? '',
      }),
    }),
  )
}

export interface FeedbackSummary {
  /** Which server process produced these counts — see `telemetry.instance_id`. */
  instance: string
  responses: number
  annotated_turns: number
  turns: number
  outside_window: number
  /** null when the window holds no turn to divide by — render with `pct`, not `${x}%`. */
  response_rate_pct: number | null
  /** Why the rate is absent, when it is. Empty string when there is a rate. */
  response_rate_note: string
  by_metric: Record<string, {
    scale: string
    min: number | null
    max: number | null
    threshold: number | null
    responses: number
    pass_rate_pct: number
    mean_score: number
    with_comment: number
    uncorrelated: number
  }>
  by_source: Record<string, number>
  by_prompt_variant: Record<string, { responses: number; pass_rate_pct: number }>
  machine_scores: number
  agreement: { compared: number; agreement_pct: number | null; note: string | null }
  rubric: FeedbackMetric[]
  scope: string
  /** `"<turn_id>:<metric>"` for every rating already recorded — how a reload repaints. */
  rated_turns: string[]
  simulated: boolean
}

export async function getFeedback(sessionId: string): Promise<FeedbackSummary> {
  const q = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : ''
  return json<FeedbackSummary>(await call(`/api/feedback${q}`))
}

/**
 * A turn that did not finish, and whether the reason was the traveller's credential.
 *
 * Carries a status for the same reason `ApiError` does: a stream that stops because the
 * sign-in expired halfway through is a different thing to show somebody than a stream
 * that stopped because the planner failed, and the two used to arrive here as the same
 * string.
 */
/**
 * How far the turn got before it failed, which is what decides whether a status may be
 * read as "the server did nothing".
 *
 * `request`
 *     The server refused the request itself. Nothing was started, so a 4xx here really
 *     does mean nothing happened.
 * `stream`
 *     The server answered 2xx and the turn is on its side. Whatever arrives after that —
 *     an error frame, a truncated body, a dropped socket — describes something that
 *     happened *while it was working*, and says nothing about what it managed to do.
 *
 * The two used to be indistinguishable because both arrive as a bare status. A 409 on an
 * error frame after an `accepted` was therefore read as a refusal, and a confirmation that
 * may well have booked was reported as "nothing was booked" with the gate re-offered.
 */
export type FailurePhase = 'request' | 'stream'

export interface StreamFailure {
  message: string
  /** 0 when there was no HTTP response to read a status from. */
  status: number
  code: string
  phase: FailurePhase
  /** What the store says the turn committed, sent on a timeout by newer builds. */
  outcome?: DurableOutcome | null
}

export interface StreamHandlers {
  onAccepted?: (d: { session_id: string; turn_id: string }) => void
  onActivity?: (e: ActivityEvent) => void
  onDone?: (r: TurnResult) => void
  onError?: (failure: StreamFailure) => void
}

/**
 * Run one turn and narrate it.
 *
 * Built on `fetch` rather than `EventSource` because the turn is a POST — `EventSource`
 * is GET-only, and putting a 4000-character message in a query string to work around
 * that would put the traveller's words in every access log between here and the
 * server. The cost is parsing the wire format by hand, which is fifteen lines.
 *
 * Returns an abort function. Closing the socket is not merely a UI nicety: the server
 * polls `request.is_disconnected()` and cancels the in-flight turn, so an abandoned
 * tab stops costing model calls rather than running to completion unobserved.
 */
export function streamTurn(
  message: string,
  session: string,
  handlers: StreamHandlers,
): () => void {
  const controller = new AbortController()

  // A turn has exactly one outcome, and these two are how it gets reported. A `done`
  // frame, an `error` frame and a stream that stops without either are all terminal;
  // whichever arrives first is the answer, and anything after it is suppressed.
  //
  // The defect this replaces: a valid `done` carrying a confirmed booking, followed by
  // the next `reader.read()` rejecting, called `onDone` and then `onError`. The app
  // dutifully applied both and the traveller was told nothing had been booked, over a
  // result that said it had.
  let settled = false

  // Flips once, the moment the server answers 2xx, and every failure reported after that
  // is stamped `stream`. Stamped here rather than passed by each `fail` call site, so a
  // site added later cannot forget to say where it was and get the benefit of the doubt.
  let phase: FailurePhase = 'request'

  const succeed = (r: TurnResult) => {
    if (settled) return
    settled = true
    handlers.onDone?.(r)
  }
  const fail = (f: Omit<StreamFailure, 'phase'>) => {
    if (settled) return
    settled = true
    handlers.onError?.({ ...f, phase })
  }

  void (async () => {
    try {
      const res = await call('/api/chat/stream', {
        method: 'POST',
        body: JSON.stringify({ message, session_id: session }),
        signal: controller.signal,
      })
      if (!res.ok) {
        // The body, not just the line. A refusal here says *why* — `unauthenticated`,
        // `auth_misconfigured` — and that is the field the caller routes on. Reporting
        // only "401 Unauthorized" is what makes a recoverable sign-in look like a
        // broken server.
        const err = await failure(res)
        fail({ message: err.message, status: err.status, code: err.code })
        return
      }

      // Past this line the server has taken the turn. Everything from here on is a report
      // about work that was already under way.
      phase = 'stream'

      if (!res.body) {
        fail({
          message: 'The server accepted the turn but sent no stream to read.',
          status: res.status,
          code: 'no_body',
        })
        return
      }

      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''

      try {
        for (;;) {
          const { done: eof, value } = await reader.read()
          if (eof) break
          // Normalised across the whole buffer rather than per chunk, so a `\r\n` whose
          // two bytes land in different reads still becomes one separator on the next
          // pass. The wire format permits CRLF framing and an intermediary may rewrite
          // LF to it; splitting only on `\n\n` classified every frame of such a stream
          // as a partial one and then reported the whole turn as truncated.
          buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, '\n')

          // Frames are separated by a blank line. Anything after the last separator is
          // a partial frame and stays in the buffer — a chunk boundary can fall in the
          // middle of a JSON object, and treating that as a frame is the classic way
          // an SSE client works in development and fails under a real network.
          const frames = buffer.split('\n\n')
          buffer = frames.pop() ?? ''

          for (const frame of frames) {
            // Stopping the read loop is not enough: a single chunk can carry a terminal
            // frame and more frames behind it, and those were still being dispatched —
            // an `accepted` or `activity` arriving after the turn had already finished,
            // which puts the app back into a running state it has no way out of.
            if (settled) break

            let event = 'message'
            const data: string[] = []
            for (const line of frame.split('\n')) {
              if (line.startsWith('event:')) event = line.slice(6).trim()
              else if (line.startsWith('data:')) data.push(line.slice(5).trim())
            }
            if (!data.length) continue

            let payload: unknown
            try {
              payload = JSON.parse(data.join('\n'))
            } catch {
              continue
            }

            if (event === 'accepted') handlers.onAccepted?.(payload as never)
            else if (event === 'activity') handlers.onActivity?.(payload as ActivityEvent)
            else if (event === 'done') succeed(payload as TurnResult)
            else if (event === 'error') {
              // The status and the code the server sent, not a flattened pair. An error
              // frame that says 401 / `unauthenticated` is an expired sign-in and gets
              // the gate; collapsing it to 0 / `turn_failed` turned that into an error
              // bar reading as though the planner had broken.
              const p = payload as { error?: string; status?: number; code?: string; outcome?: unknown }
              fail({
                message: p.error ?? 'stream error',
                status: typeof p.status === 'number' ? p.status : 0,
                code: p.code || 'stream_error',
                outcome: readOutcome(p.outcome),
              })
            }
          }

          // Settled, so stop reading. Carrying on is what gave a later transport error
          // the chance to speak after the result had already been delivered.
          if (settled) break
        }
      } finally {
        // Releases the lock and lets the body be discarded. A no-op on a stream that
        // already ended, and never allowed to throw over the outcome.
        await reader.cancel().catch(() => { /* already closed or errored */ })
      }

      // No terminal frame. A connection dropped by an intermediary is indistinguishable
      // from a clean end-of-body here, so what this browser knows is that it stopped
      // listening — not what the server did. Saying "nothing was booked", which this
      // used to, is a claim about the server made from the one side that cannot see it.
      fail({
        message:
          'The connection closed before the turn finished, so this browser cannot tell '
          + 'what the concierge did with it.',
        status: 0,
        code: 'truncated',
      })
    } catch (err) {
      // An abort is the caller's own doing, not a failure to report.
      if ((err as Error)?.name === 'AbortError') return
      const f = failureOf(err)
      fail({ message: f.message, status: f.status, code: f.code })
    }
  })()

  return () => controller.abort()
}
