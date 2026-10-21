/** Shared formatting. Small, but the alternative is four inconsistent money helpers. */

const USD = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  maximumFractionDigits: 0,
})

const USD_CENTS = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
})

/**
 * Money. `cents` defaults to *true* here, unlike the travel app.
 *
 * A trip quoted at "$3,840" reads as an estimate and is one. A basket quoted at "$304"
 * when the card will be charged $303.75 reads as the price and is not. Every figure in
 * a cart is a figure somebody is about to pay, so rounding it away is not a formatting
 * choice — it is a different number.
 */
export function money(n: number | null | undefined, cents = true): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '—'
  return cents ? USD_CENTS.format(n) : USD.format(n)
}

export function ms(n: number | null | undefined): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '—'
  return n >= 1000 ? `${(n / 1000).toFixed(2)}s` : `${Math.round(n)}ms`
}

export function int(n: number | null | undefined): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '—'
  return n.toLocaleString('en-US')
}

/** `4.6` → `4.6 ★`. Returns an em dash for an unrated row rather than `0 ★`. */
export function stars(n: number | null | undefined): string {
  if (!n || Number.isNaN(n)) return '—'
  return `${n.toFixed(1)} ★`
}

/** `3` → `3 days`, `1` → `next day`, `0` → `today`. */
export function days(n: number | null | undefined): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '—'
  if (n <= 0) return 'today'
  if (n === 1) return 'next day'
  return `${n} days`
}

/** Clock time for the activity feed. Server timestamps are ISO-8601 UTC. */
export function clock(ts: string | undefined): string {
  if (!ts) return ''
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleTimeString('en-GB', { hour12: false })
}

/** `search_catalog` → `Search catalog`. Used for stage and business event labels. */
export function humanise(name: string): string {
  const s = name.replace(/[_-]+/g, ' ').trim()
  return s.charAt(0).toUpperCase() + s.slice(1)
}

/**
 * A rate the server already expressed in percent — every `*_rate_pct` field.
 *
 * Returns an em dash for `null`, which is how `kpi._pct` reports a rate with nothing
 * in its base. That distinction is the point: `0%` means every session that got here
 * failed, `—` means none got here, and rendering the second as the first turns an
 * absence of data into a flattering result.
 *
 * This used to scale its input by 100 when it was `<= 1`, guessing whether it had been
 * handed a fraction or a percentage. Under that rule a real 0.5% conversion rendered as
 * 50%. Percent in, percent out — the server's field name says which it is.
 */
export function pct(n: number | null | undefined, digits = 1): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '—'
  return `${n.toFixed(digits)}%`
}
