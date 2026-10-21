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

export function money(n: number | null | undefined, cents = false): string {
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

/** `2027-04-12` → `Mon 12 Apr 2027`. Returns the input unchanged if it is not a date. */
export function day(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso.length <= 10 ? `${iso}T00:00:00` : iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleDateString('en-GB', {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  })
}

export function dateRange(from: string | null | undefined, to: string | null | undefined): string {
  if (!from && !to) return 'Dates not set'
  if (!to) return day(from)
  return `${day(from)} → ${day(to)}`
}

/** Clock time for the activity feed. Server timestamps are ISO-8601 UTC. */
export function clock(ts: string | undefined): string {
  if (!ts) return ''
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleTimeString('en-GB', { hour12: false })
}

/** `search_flights` → `Search flights`. Used for stage and business event labels. */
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
