import { useEffect, useState } from 'react'
import { failureOf, getKpi } from '../api'
import { useDialog } from '../dialog'
import { int, money, ms, pct } from '../format'

/**
 * Business KPIs and simulated ROI, read live from the same event log the committed
 * reports are generated from.
 *
 * Every field name below was taken from an actual `kpi.report()` payload rather than
 * from memory. That is not fussiness: three separate probe scripts in this project have
 * reported confident nonsense because they read a field that did not exist and got
 * `undefined`, and a dashboard that renders `—` for a real number is the same failure
 * with better styling.
 *
 * The "simulated" labelling is load-bearing. These are real measurements of a real
 * system over generated inventory; the funnel, the tool outcomes and the latency are
 * genuine, and the revenue is arithmetic on invented prices. Both facts are stated on
 * screen rather than left for the reader to work out.
 *
 * Every rate is shown with the denominator the server declares for it. Rates are the
 * easiest number in a deck to misread — "100% checkout completion" means something very
 * different over all sessions than over sessions that asked to check out — and the
 * server already knows which it is, so there is no reason to make the reader guess.
 */
interface Props {
  onClose: () => void
  onRecover: (status: number, code: string, detail: string) => boolean
}

export function KpiDrawer({ onClose, onRecover }: Props) {
  const [data, setData] = useState<any>(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    setData(null)
    setError('')
    getKpi(controller.signal)
      .then((report) => {
        if (!controller.signal.aborted) setData(report)
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return
        const failure = failureOf(err)
        // An aggregate-report 403 says nothing about ownership of the open cart.
        if (failure.status === 401 && onRecover(failure.status, failure.code, failure.message)) {
          onClose()
          return
        }
        setError(failure.message)
      })
    return () => controller.abort()
  }, [attempt, onClose, onRecover])

  // Escape, the Tab trap, background inertness and focus restoration. Opened from
  // inside Run details, which unmounts as this mounts — see `useDialog` for why that
  // still returns focus to the header button rather than to a node that no longer
  // exists.
  const { panel, scrim } = useDialog(onClose)

  const b = data?.business_kpis
  const t = data?.technical
  const roi = data?.roi
  const prov = data?.provenance
  const human = data?.human_feedback

  return (
    <>
      <div className="drawer-scrim" ref={scrim} onClick={onClose} />
      <aside
        className="drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby="kpi-title"
        tabIndex={-1}
        ref={panel}
      >
        <div className="drawer-head">
          <h2 id="kpi-title">Business KPIs &amp; model-only economics</h2>
          <div style={{ flex: 1 }} />
          <span className="chip chip-sim">Simulated business metrics</span>
          <button className="btn btn-quiet" onClick={onClose}>Close</button>
        </div>

        <div className="drawer-body" aria-busy={!data && !error}>
          {error && (
            <div className="error-bar" role="alert" style={{ margin: '0 0 14px' }}>
              <span>Could not load business metrics: {error}</span>
              <button className="btn btn-quiet error-bar-action" onClick={() => setAttempt((n) => n + 1)}>
                Try again
              </button>
            </div>
          )}
          {!data && !error && (
            <div className="boot" role="status">
              <div className="spinner" aria-hidden="true" /><p>Reading the event log…</p>
            </div>
          )}

          {data && (
            <>
              {prov && (
                <p style={{ fontSize: 12, color: 'var(--ink-3)', margin: '0 0 16px' }}>
                  {int(prov.events)} events over {int(prov.sessions)} session
                  {prov.sessions === 1 ? '' : 's'} · mode{' '}
                  <span className="mono">{(prov.execution_modes ?? []).join(', ') || '—'}</span>
                  {prov.instance && !prov.shared && (
                    <>
                      {' · '}
                      {/*
                        `title` is a desktop-hover affordance and nothing else. It never
                        appears on a phone or a tablet, which are two of the three device
                        classes this drawer has to read correctly on, and it is announced
                        inconsistently by screen readers on a non-interactive span. On its
                        own it would leave a reader holding `instance-1a2b3c4d` with no way
                        to find out what that is. So the token carries an `aria-label` too,
                        and the one-line explanation below is visible to everybody.
                      */}
                      <span
                        className="mono"
                        aria-label={`Reported by server process ${prov.instance}`}
                        title="Which server process produced these counts. The deployment runs more than one, and each counts only the traffic it handled, so two readings with different tokens are different populations rather than a change."
                      >
                        {prov.instance}
                      </span>
                    </>
                  )}
                  {prov.mixed_modes && (
                    <strong style={{ color: 'var(--warn)' }}> · mixed modes — latency and cost are not comparable across these rows</strong>
                  )}
                  {prov.shared ? (
                    <>
                      <br />
                      Counted from the shared event store: every server process&apos;s activity
                      over the last {int(prov.window_days)} day{prov.window_days === 1 ? '' : 's'}.
                    </>
                  ) : prov.instance && (
                    <>
                      <br />
                      Counted by one of several server processes — each counts only the traffic
                      it handled, so a different token means a different set of activity.
                    </>
                  )}
                </p>
              )}

              {/*
                The defect banner, above everything. Every other figure in this drawer is
                a business observation; this one is a bug report — the agent put something
                in a cart that it had never shown the shopper, which is the failure mode
                a shopping agent must not have. Loud, or it will be read as a statistic.
              */}
              {b?.unshown_product_adds > 0 && (
                <div className="alert alert-danger" style={{ margin: '0 0 16px' }}>
                  <strong>{int(b.unshown_product_adds)} product{b.unshown_product_adds === 1 ? '' : 's'} added without being shown first.</strong>{' '}
                  The agent added something the shopper had not seen. Investigate before
                  reading anything below as a success rate.
                </div>
              )}

              {b && (
                <section className="kpi-section">
                  <h3>Funnel outcomes</h3>
                  <div className="kpi-grid">
                    <Card k="Discovery success" v={`${pct(b.discovery_success_rate_pct)}`} d={b.discovery_success_denominator} />
                    <Card k="Cart creation" v={`${pct(b.cart_creation_rate_pct)}`} d={b.cart_creation_denominator} />
                    <Card k="Checkout completion" v={`${pct(b.checkout_completion_rate_pct)}`} d={b.checkout_completion_denominator} />
                    <Card k="Conversion" v={`${pct(b.conversion_rate_pct)}`} d={b.conversion_denominator} />
                    <Card k="Cart abandonment" v={`${pct(b.abandonment_rate_pct)}`} d={b.abandonment_denominator} />
                    <Card k="Comparison rate" v={`${pct(b.comparison_rate_pct)}`} d={b.comparison_denominator} />
                  </div>
                </section>
              )}

              {data.funnel?.length > 0 && (
                <section className="kpi-section">
                  <h3>Stage by stage</h3>
                  <table className="kpi-table">
                    <tbody>
                      {data.funnel.map((f: any) => (
                        <tr key={f.key}>
                          <td>{f.label}</td>
                          <td>
                            {int(f.sessions)} · {pct(f.share_of_all_pct)} of all
                            {f.dropped > 0 && ` · −${int(f.dropped)}`}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </section>
              )}

              {b && (
                <section className="kpi-section">
                  <h3>Value and unit cost <span style={{ textTransform: 'none', letterSpacing: 0, color: 'var(--warn)' }}>(simulated)</span></h3>
                  <table className="kpi-table">
                    <tbody>
                      <Row k="Orders" v={int(b.orders)} />
                      {/*
                        Shown only when the two diverge. A session can place a second
                        order, and when it has, "2 orders" over "1 session that ordered"
                        is the difference between the value metrics below and the
                        conversion rate above — both correct, in different units.
                        Printing it unconditionally would be noise on every other run,
                        where the two are equal by construction.
                      */}
                      {b.ordering_sessions !== b.orders && (
                        <Row k="Sessions that ordered" v={int(b.ordering_sessions)} />
                      )}
                      <Row k="Total order value" v={money(b.total_order_value_usd)} />
                      <Row k="Average order value" v={money(b.average_order_value_usd)} />
                      <Row k="Median order value" v={money(b.median_order_value_usd)} />
                      <Row k="Items per order" v={String(b.average_items_per_order)} />
                      <Row k="Cost per session" v={money(b.cost_per_session_usd)} />
                      <Row k="Cost per cart" v={money(b.cost_per_cart_usd)} />
                      <Row k="Cost per completed order" v={money(b.cost_per_order_usd)} />
                      <Row k="Budget overruns flagged" v={int(b.budget_overruns_flagged)} />
                      <Row
                        k="Promotions applied"
                        v={b.promotions_applied > 0
                          ? `${int(b.promotions_applied)} · ${money(b.promotion_savings_usd)} saved`
                          : '0'}
                      />
                    </tbody>
                  </table>
                  {b.note && <p style={{ fontSize: 11.5, color: 'var(--ink-3)', margin: '-8px 0 18px' }}>{b.note}</p>}
                </section>
              )}

              {b?.top_categories?.length > 0 && (
                <section className="kpi-section">
                  <h3>What sold <span style={{ textTransform: 'none', letterSpacing: 0, color: 'var(--warn)' }}>(simulated)</span></h3>
                  <table className="kpi-table">
                    <tbody>
                      {b.top_categories.map((c: any) => (
                        <tr key={c.category}>
                          <td>{c.category}</td>
                          <td>
                            {int(c.units)} unit{c.units === 1 ? '' : 's'} ·{' '}
                            {money(c.merchandise_value_usd)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <p style={{ fontSize: 11.5, color: 'var(--ink-3)', margin: '-8px 0 18px' }}>
                    Merchandise value before order-level discount, shipping and tax — it
                    does not reconcile to total order value, deliberately.
                  </p>
                </section>
              )}

              {/*
                Beside the funnel, not inside it. Satisfaction is not a stage a session
                reaches: a shopper can complete an order and dislike the experience, and
                a funnel cannot hold both facts about the same person.
              */}
              {human && (
                <section className="kpi-section">
                  <h3>
                    Human feedback{' '}
                    <span style={{ textTransform: 'none', letterSpacing: 0, color: 'var(--ink-3)' }}>
                      (thumbs, ratings and comments — annotated onto the traces)
                    </span>
                  </h3>

                  {human.responses === 0 ? (
                    <p style={{ fontSize: 12, color: 'var(--ink-3)', margin: '0 0 18px' }}>
                      No turn in this window was rated by a person. Everything above is the
                      system's account of itself; nothing here is corroborated.
                    </p>
                  ) : (
                    <>
                      <div className="kpi-grid">
                        <Card k="Annotations" v={int(human.responses)} />
                        <Card
                          k="Response rate"
                          v={`${pct(human.response_rate_pct)}`}
                          d={`${int(human.turns)} turns`}
                        />
                        {Object.entries(human.by_metric ?? {}).map(([name, m]: [string, any]) => (
                          <Card
                            key={name}
                            k={label(name)}
                            // A pass rate answers a yes/no question. A graded question
                            // gets its mean and the top of its scale, because "3.5"
                            // means nothing without knowing whether 4 or 10 was the
                            // best available answer.
                            v={m.scale === 'boolean'
                              ? `${pct(m.pass_rate_pct)}`
                              : `${m.mean_score} / ${m.max ?? '?'}`}
                            d={`${int(m.responses)} response${m.responses === 1 ? '' : 's'}`}
                          />
                        ))}
                      </div>

                      <table className="kpi-table">
                        <tbody>
                          {Object.entries(human.by_source ?? {}).map(([src, n]: [string, any]) => (
                            <Row key={src} k={`From ${src.replace(/_/g, ' ')}`} v={int(n)} />
                          ))}
                          {Object.entries(human.by_prompt_variant ?? {}).map(([v, s]: [string, any]) => (
                            <Row
                              key={v}
                              k={`Prompt "${v}"`}
                              v={`${pct(s.pass_rate_pct)} of ${int(s.responses)}`}
                            />
                          ))}
                          {human.machine_scores > 0 && (
                            <Row k="Automated judge scores" v={int(human.machine_scores)} />
                          )}
                          {human.agreement?.compared > 0 && (
                            <Row
                              k="Judge agrees with people"
                              v={`${pct(human.agreement.agreement_pct)} of ${int(human.agreement.compared)}`}
                            />
                          )}
                        </tbody>
                      </table>

                      {/*
                        Caveats travel with the numbers. A pass rate over four opinions
                        and one over four hundred render identically, and the difference
                        is the entire meaning of the figure.
                      */}
                      {human.agreement?.note && (
                        <p style={{ fontSize: 11.5, color: 'var(--warn)', margin: '-8px 0 6px' }}>
                          {/*
                            Labelled, because the row this explains is hidden when there
                            is nothing to compare. Unlabelled it reads as an orphan
                            sentence about nothing in particular, and a reader who cannot
                            tell which number a caveat belongs to ignores the caveat.
                          */}
                          Judge agreement: {human.agreement.note}.
                        </p>
                      )}
                      {human.outside_window > 0 && (
                        <p style={{ fontSize: 11.5, color: 'var(--ink-3)', margin: '0 0 18px' }}>
                          {int(human.outside_window)} annotation
                          {human.outside_window === 1 ? ' names' : 's name'} a turn from
                          outside this window; counted above, excluded from the response
                          rate.
                        </p>
                      )}
                    </>
                  )}
                </section>
              )}

              {t && (
                <section className="kpi-section">
                  <h3>Technical</h3>
                  <table className="kpi-table">
                    <tbody>
                      <Row k="Turns" v={int(t.turns)} />
                      <Row k="Turn success rate" v={`${pct(t.turn_success_rate_pct)}`} />
                      <Row k="Turns per session" v={String(t.turns_per_session)} />
                      <Row k="Tool calls" v={int(t.tool_calls)} />
                      <Row k="Tool success rate" v={`${pct(t.tool_success_rate_pct)}`} />
                      <Row k="Tool calls per turn" v={String(t.tool_calls_per_turn)} />
                      {t.guardrail_events > 0 && (
                        <Row
                          k="Guardrails fired"
                          v={`${int(t.guardrail_events)} · ${Object.keys(t.guardrails_by_name ?? {}).join(', ')}`}
                        />
                      )}
                      {Object.entries(t.latency_ms_by_mode ?? {}).map(([mode, s]: [string, any]) => (
                        <Row key={mode} k={`Latency (${mode}) p50 / p95`} v={`${ms(s.p50)} / ${ms(s.p95)}`} />
                      ))}
                    </tbody>
                  </table>
                </section>
              )}

              {roi && (
                <section className="kpi-section">
                  <h3>Model-only economics <span style={{ textTransform: 'none', letterSpacing: 0, color: 'var(--warn)' }}>(simulated hypothesis — not a net ROI)</span></h3>
                  <table className="kpi-table">
                    <tbody>
                      <Row k="Gross order value" v={money(roi.gross_order_value_usd)} />
                      <Row k="Returns deducted" v={`−${money(roi.returns_deducted_usd)}`} />
                      <Row k="Gross margin" v={money(roi.gross_margin_usd)} />
                      <Row k="Handling time avoided" v={`${roi.handling_time_avoided_hours} h`} />
                      <Row k="Handling cost avoided" v={money(roi.handling_cost_avoided_usd)} />
                      <Row k="Total benefit" v={money(roi.total_benefit_usd)} />
                      <Row k="Estimated model cost" v={money(roi.agent_cost_usd)} />
                      <Row k="Benefit less estimated model cost" v={money(roi.net_benefit_usd)} />
                      <Row
                        k="Multiple on estimated model cost"
                        v={roi.return_multiple === null ? '—' : `${roi.return_multiple}×`}
                      />
                    </tbody>
                  </table>
                  <p style={{ fontSize: 11.5, color: 'var(--ink-3)', margin: '-8px 0 6px' }}>
                    {roi.return_multiple === null ? roi.return_multiple_note : roi.note}
                  </p>
                  <p style={{ fontSize: 11.5, color: 'var(--ink-3)', margin: '0 0 6px' }}>
                    Excluded, not zero: infrastructure, operations, integration and payment costs.
                  </p>
                  {roi.assumptions && (
                    <p style={{ fontSize: 11.5, color: 'var(--ink-3)', margin: '0 0 18px' }}>
                      Assumes {roi.assumptions.margin_pct}% gross margin,{' '}
                      {roi.assumptions.return_rate_pct}% returns,{' '}
                      {roi.assumptions.human_minutes_per_order} minutes of assisted
                      selling at {money(roi.assumptions.human_hourly_usd, false)}/hour.
                      Change them with <span className="mono">AC_KPI_*</span>.
                    </p>
                  )}
                </section>
              )}
            </>
          )}
        </div>
      </aside>
    </>
  )
}

function Card({ k, v, d }: { k: string; v: string; d?: string }) {
  return (
    <div className="kpi-card" title={d ? `Denominator: ${d}` : undefined}>
      <div className="k">{k}</div>
      <div className="v">{v}</div>
      {d && <div className="d">of {d.replace(/^all /, '')}</div>}
    </div>
  )
}

function Row({ k, v }: { k: string; v: string }) {
  return <tr><td>{k}</td><td>{v}</td></tr>
}

/** `task_completion` → `Task completion`. Metric names are keys, not labels. */
function label(name: string): string {
  const s = name.replace(/[_-]+/g, ' ').trim()
  return s.charAt(0).toUpperCase() + s.slice(1)
}
