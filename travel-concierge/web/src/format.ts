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

/** A probability in 0..1, as a whole percentage: `0.951` → `95%`. */
export function prob(p: number | null | undefined): string {
  if (p === null || p === undefined || Number.isNaN(p)) return '—'
  return `${Math.round(p * 100)}%`
}

/** Seconds as a clock: `582` → `9:42`. */
export function mmss(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

/** A turn's wall-clock time: `88878` → `88.9s`. */
export function secs(n: number | null | undefined): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '—'
  return `${(n / 1000).toFixed(1)}s`
}

/**
 * An estimated model cost. Fractions of a cent are the whole point of the figure, so it
 * keeps three decimals below a dollar rather than rounding every turn to `$0.03`.
 */
export function cost(n: number | null | undefined): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '—'
  return n < 1 ? `$${n.toFixed(3)}` : money(n, true)
}

/** `2.1` hours → `2h 6m`. */
export function hours(n: number | null | undefined): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '—'
  const h = Math.floor(n)
  const m = Math.round((n - h) * 60)
  return m ? (h ? `${h}h ${m}m` : `${m}m`) : `${h}h`
}

/** `2026-11-12` → `Thu 12 Nov`, for places that already say the year. */
export function shortDay(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso.length <= 10 ? `${iso}T00:00:00` : iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' })
}

/** `13:15` plus 2.1 hours → `15:21`, with `+1` when it lands the next day. */
export function arrival(time: string | undefined, durationHours: number | undefined): string {
  const m = /^(\d{1,2}):(\d{2})$/.exec(time ?? '')
  if (!m || durationHours === undefined) return ''
  const start = Number(m[1]) * 60 + Number(m[2])
  const end = start + Math.round(durationHours * 60)
  const days = Math.floor(end / 1440)
  const t = end % 1440
  return `${String(Math.floor(t / 60)).padStart(2, '0')}:${String(t % 60).padStart(2, '0')}${days ? ` +${days}` : ''}`
}
