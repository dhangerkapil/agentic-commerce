import type { ToolCall, Guardrail } from '../types'
import { ms } from '../format'

interface Props {
  tools: ToolCall[]
  guardrails: Guardrail[]
  turnMs: number | undefined
}

/**
 * The completed turn's tool calls, in order, with outcomes.
 *
 * The activity feed answers "what is happening"; this answers "what happened", which
 * is the question asked after the fact by someone deciding whether the agent chose
 * the right tools. Tool *selection* is a first-class evaluation dimension in this
 * project, so it gets a first-class surface rather than living only in a trace
 * backend nobody opens during a demo.
 */
export function ToolTimeline({ tools, guardrails, turnMs }: Props) {
  const failed = tools.filter((t) => t.status !== 'ok').length
  const total = tools.reduce((n, t) => n + (t.duration_ms ?? 0), 0)

  return (
    <section className="panel" style={{ maxHeight: '46%' }}>
      <div className="panel-head">
        <h2>Last turn · tool calls</h2>
        <div className="spacer" />
        {tools.length > 0 && (
          <>
            <span className="chip chip-mono" title="Time inside tools">{ms(total)} in tools</span>
            {turnMs !== undefined && (
              <span className="chip chip-mono" title="Wall-clock time for the turn">{ms(turnMs)} total</span>
            )}
            <span className={`chip ${failed ? 'chip-sim' : 'chip-live'}`}>
              {tools.length - failed}/{tools.length} ok
            </span>
          </>
        )}
      </div>

      <div className="panel-body flush">
        {tools.length === 0 ? (
          <p className="empty">No tools have run yet.</p>
        ) : (
          <table className="tools">
            <thead>
              <tr>
                <th>Tool</th>
                <th>Result</th>
                <th style={{ textAlign: 'right' }}>Time</th>
              </tr>
            </thead>
            <tbody>
              {tools.map((t, i) => {
                const pill = t.status === 'ok' ? 'ok' : t.error_code || t.status
                return (
                  <tr key={`${t.name}-${i}`}>
                    <td className="t-name" title={t.capability}>{t.name}</td>
                    <td className="t-summary">
                      <span className={`status-pill ${t.status === 'ok' ? 'status-ok' : t.status === 'error' ? 'status-error' : 'status-other'}`}>
                        {pill}
                      </span>{' '}
                      {/*
                        The pill carries the code; the text carries the sentence. When a
                        tool has no better summary than its own error code the server
                        sends the code for both, and printing it twice reads like a
                        rendering bug. Suppressing the echo here means the column stays
                        correct whatever the server decides to put in `summary`.
                      */}
                      {t.summary !== pill && t.summary}
                    </td>
                    <td className="t-ms">{ms(t.duration_ms)}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}

        {guardrails.length > 0 && (
          <div style={{ padding: '12px 12px 4px' }}>
            {guardrails.map((g, i) => (
              <div className="guardrail" key={`${g.name}-${i}`}>
                <span aria-hidden="true">⛨</span>
                <div>
                  <div className="g-name">{g.name}</div>
                  <div>{g.detail || g.action}</div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  )
}
