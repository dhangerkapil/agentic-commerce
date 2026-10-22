import { useNow } from '../hooks'

/** Whole seconds since `since`, ticking while mounted. */
export function Elapsed({ since }: { since: number }) {
  const now = useNow(since > 0)
  const s = since > 0 ? Math.max(0, Math.floor((now - since) / 1000)) : 0
  return <span className="num">{s}s</span>
}
