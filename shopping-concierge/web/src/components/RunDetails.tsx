import { useState } from 'react'
import type { ActivityEvent, Config, TurnResult } from '../types'
import { useDialog } from '../dialog'
import { int, money, ms } from '../format'
import { ActivityFeed } from './ActivityFeed'
import { ToolTimeline } from './ToolTimeline'

interface Props {
  config: Config
  session: string
  last: TurnResult | null
  activity: ActivityEvent[]
  activityNotice?: string
  busy: boolean
  onKpi: () => void
  onClose: () => void
}

/**
 * Everything the running system knows about itself, one click off the main screen.
 *
 * All of this used to be on the shopper's screen at all times: a session id with a copy
 * button, the build's own name and version, the planner behind it, the prompt variant
 * under test, and a row of timing and token chips under every answer. None of it is
 * untrue, and none of it is for the person buying a coffee machine — it is for whoever
 * is demonstrating the system to them, which is a different job and belongs behind a
 * button.
 *
 * Behind a button rather than deleted, because the ids are the join key between what
 * somebody just saw in the browser and the spans in Application Insights. "Can you show
 * me that turn in the portal?" is a question a demo has to be able to answer, and nobody
 * transcribes a 32-character trace id correctly.
 *
 * Everything shown here is either a measurement or a setting, and the two are labelled
 * apart. A panel whose whole purpose is to say what the system did is the last place
 * that can afford to present a default as a result.
 */
export function RunDetails({ config, session, last, activity, activityNotice, busy, onKpi, onClose }: Props) {
  const { panel, scrim } = useDialog(onClose)

  return (
    <>
      <div className="drawer-scrim" ref={scrim} onClick={onClose} />
      <aside
        className="drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby="run-details-title"
        tabIndex={-1}
        ref={panel}
      >
        <div className="drawer-head">
          <h2 id="run-details-title">Run details</h2>
          <div style={{ flex: 1 }} />
          <button className="btn btn-quiet" onClick={onClose}>Close</button>
        </div>

        <div className="drawer-body">
          <section className="kpi-section">
            <h3>How this session runs</h3>
            <table className="kpi-table">
              <tbody>
                <Row k="Configured mode" v={config.mode === 'live' ? 'Live' : 'Offline'} />
                <Row k="Planner" v={config.mode === 'live' ? 'Hosted model on Microsoft Foundry' : config.model} />
                <Row k="Orchestration" v={config.multi_agent ? 'Coordinator + specialist agents' : 'Single agent / offline planner'} />
                {config.decision_model && <Row k="Decision model" v={decisionModelName(config.decision_model)} />}
                {config.decision_rubric && <Row k="Decision rubric" v={config.decision_rubric} />}
                <Row k="Prompt variant" v={config.prompt_variant} />
                <Row k="Agent" v={config.title || 'Shopping Concierge'} />
                <Row k="Build" v={buildDate(config.version)} />
              </tbody>
            </table>
            {config.decision_model && (
              <Note>Decision-1 provides numerical routing, fit ranking and action checks. The coordinator writes explanations. Server-side consent and transaction limits remain mandatory.</Note>
            )}
            <Note>
              {config.mode === 'live'
                ? 'How this build is configured: the hosted model plans each turn and '
                  + 'chooses the tools it needs.'
                : 'How this build is configured: a deterministic rule-based planner runs '
                  + 'the same tools with no model calls, so latency and token figures are '
                  + 'not comparable to live mode.'}
              {' '}The turn below reports the mode it actually ran in, which is the one to
              read its numbers against.
            </Note>
          </section>

          {config.simulated && (
            <section className="kpi-section">
              <h3>What is real here</h3>
              <Note>{config.disclaimer}</Note>
            </section>
          )}

          <section className="kpi-section">
            <h3>Last turn</h3>
            <LastTurn config={config} last={last} />
          </section>

          <section className="kpi-section">
            <h3>Join keys for the trace</h3>
            <table className="kpi-table">
              <tbody>
                <IdRow k="Session" v={session} />
                {last?.turn_id && <IdRow k="Turn" v={last.turn_id} />}
                {last?.trace_id && <IdRow k="Trace" v={last.trace_id} />}
                {last?.span_id && <IdRow k="Root span" v={last.span_id} />}
              </tbody>
            </table>
            <Note>
              Paste these into Application Insights to find the spans behind what is on
              screen. A rating given on an answer is annotated onto the root span above.
            </Note>
          </section>

          <section className="kpi-section">
            <button className="btn" onClick={onKpi}>Business KPIs &amp; ROI</button>
          </section>
          <div className="kpi-section">
            {activityNotice && <Note>{activityNotice}</Note>}
            <ActivityFeed events={activity} busy={busy} />
            {!last?.restored && (
              <ToolTimeline
                tools={last?.tool_calls ?? []}
                guardrails={last?.guardrails ?? []}
                turnMs={last?.metrics?.duration_ms}
              />
            )}
          </div>
        </div>
      </aside>
    </>
  )
}

/**
 * What the last turn cost, or an honest account of why there is no such number.
 *
 * The four branches are four different facts, and the reason they are not collapsed is
 * that this panel used to collapse them. After a reload the browser rebuilds a result
 * object around whatever the server still holds — the cart and the products — because
 * that is what the screen needs to render. Every measurement on that object was a zero
 * nobody had measured, and they were printed here as a duration, a tool count and,
 * worst of it, the sentence "no model ran". A restored cart is not evidence about the
 * model; it is the absence of evidence, and the two have to read differently.
 *
 * The live branch is the same mistake one step further out. Zero tokens is a reason to
 * doubt the usage figure, not proof about the call: a streamed or cached response can
 * arrive with usage missing while the model most certainly ran. Only the offline
 * planner justifies the stronger claim, and there the evidence is the mode, which the
 * server states, rather than the token count, which it merely failed to fill in.
 */
function LastTurn({ config, last }: { config: Config; last: TurnResult | null }) {
  if (!last) return <Note>Nothing has been asked yet.</Note>

  if (last.restored) {
    return (
      <Note>
        This session was restored after a reload, so what is on screen came back from
        the server rather than from a turn measured in this browser. There is no
        duration, token count or tool list to report for it. Ask anything and the next
        turn fills this in.
      </Note>
    )
  }

  const m = last.metrics
  if (!m) return <Note>This turn returned no measurements, so there is nothing to report here.</Note>

  const tools = last.tool_calls?.length ?? 0
  const failed = last.tool_calls?.filter((t) => t.status !== 'ok').length ?? 0
  const liveTurn = last.mode === 'live'
  // Missing usage and zero usage are the same statement: the turn reported none. Read
  // as a presence test rather than as `=== 0`, because a streamed or cached response
  // omits the fields entirely — which is the case the note below exists to explain, and
  // the one an equality check silently drops.
  const hasUsage = m.total_tokens > 0

  return (
    <>
      <table className="kpi-table">
        <tbody>
          {/* First, because it governs how every row under it should be read. */}
          <Row k="Mode this turn ran in" v={liveTurn ? 'Live' : 'Offline'} />
          <Row k="Duration" v={ms(m.duration_ms)} />
          <Row
            k="Tools called"
            v={`${int(tools)}${failed > 0 ? ` · ${int(failed)} failed` : ''}`}
          />
          {hasUsage ? (
            <Row
              k="Tokens"
              v={`${int(m.total_tokens)} · ${int(m.prompt_tokens)} prompt `
                + `+ ${int(m.completion_tokens)} completion`}
            />
          ) : (
            <Row k="Tokens" v={liveTurn ? 'Not reported' : 'None — no model call'} />
          )}
          {m.cost_usd_estimated > 0 ? (
            <Row k="Estimated cost" v={`~${money(m.cost_usd_estimated, true)}`} />
          ) : (
            <Row k="Estimated cost" v={liveTurn ? 'Unknown' : 'None — no model call'} />
          )}
          {(last.guardrails?.length ?? 0) > 0 && (
            <Row k="Safety checks" v={last.guardrails.map((g) => g.name).join(', ')} />
          )}
        </tbody>
      </table>

      {last.mode !== config.mode && (
        <Note>
          This turn ran in {liveTurn ? 'live' : 'offline'} mode although the build is
          configured for {config.mode === 'live' ? 'live' : 'offline'}. Read the figures
          above against the mode in this row, not the one at the top.
        </Note>
      )}

      {!hasUsage && (
        liveTurn ? (
          <Note>
            No token usage came back with this turn. That is not the same as no model
            call — usage can be absent from a streamed or cached response — so the cost
            above is unknown rather than zero.
          </Note>
        ) : (
          <Note>
            No tokens and no cost because the offline planner answers the turn itself
            and calls no model. That follows from the mode, not from the empty token
            count.
          </Note>
        )
      )}

      {m.cost_usd_estimated > 0 && (
        <Note>Estimated from published token prices. It is not a billed amount.</Note>
      )}
    </>
  )
}

function Row({ k, v }: { k: string; v: string }) {
  return <tr><td>{k}</td><td>{v}</td></tr>
}

/**
 * The decision model's display name. Current builds send one; older builds sent the
 * deployment name in the same field, and a deployment is an estate detail that does not
 * belong on a demo screen — so anything that is not already the display name is shown as
 * the model it runs.
 */
function decisionModelName(value: string): string {
  return /decision-1/i.test(value) ? value : 'Microsoft Decision-1'
}

/**
 * When this build was made, and nothing else. The server's version string embeds the
 * deployment environment's name, and the hosted model and agent fields above are
 * deployment and resource names — none of which belongs on a screen shown to customers.
 */
function buildDate(version: string): string {
  const m = /(20\d{2})(\d{2})(\d{2})/.exec(version ?? '')
  return m ? `${m[1]}-${m[2]}-${m[3]}` : '—'
}

function Note({ children }: { children: React.ReactNode }) {
  return <p className="drawer-note">{children}</p>
}

/** A value nobody should have to retype, with the button that saves them from it. */
function IdRow({ k, v }: { k: string; v: string }) {
  const [copied, setCopied] = useState(false)

  async function copy() {
    try {
      await navigator.clipboard.writeText(v)
      setCopied(true)
      setTimeout(() => setCopied(false), 1400)
    } catch {
      // Clipboard access is denied outside a secure context — over plain HTTP on a LAN
      // address, for instance, which is a normal way to show this to someone. The id
      // stays selectable on screen, so failing quietly is the right outcome.
    }
  }

  return (
    <tr>
      <td>{k}</td>
      {/*
        `.kpi-table td:last-child` is `nowrap`, which is right for a duration and wrong
        for a 32-character trace id: the drawer is 94vw on a phone, and a value that
        cannot break pushes the copy button off the edge of the one screen where
        retyping it by hand is least possible. Wrapping is the only option that keeps
        the whole id readable — truncating it would hide the half that distinguishes
        one trace from another.
      */}
      <td style={{ whiteSpace: 'normal', wordBreak: 'break-all' }}>
        <span className="mono" title={v}>{v}</span>
        <button
          className="copy-btn"
          onClick={copy}
          title={`Copy ${v}`}
          aria-label={`Copy ${k.toLowerCase()} id`}
        >
          {copied ? '✓' : '⧉'}
        </button>
      </td>
    </tr>
  )
}
