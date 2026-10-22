import { useEffect, useRef, useState } from 'react'

/** Whether a media query matches, kept current as the window is resized. */
export function useMedia(query: string): boolean {
  const [matches, setMatches] = useState(
    () => typeof window !== 'undefined' && window.matchMedia(query).matches,
  )

  useEffect(() => {
    const list = window.matchMedia(query)
    const update = () => setMatches(list.matches)
    update()
    list.addEventListener('change', update)
    return () => list.removeEventListener('change', update)
  }, [query])

  return matches
}

/**
 * The current time, re-read every `every` ms while `active`.
 *
 * Used by the small clocks (elapsed time, approval countdown) so that only the component
 * showing a clock re-renders each second, not the app around it.
 */
export function useNow(active: boolean, every = 1000): number {
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    if (!active) return
    setNow(Date.now())
    const id = window.setInterval(() => setNow(Date.now()), every)
    return () => window.clearInterval(id)
  }, [active, every])

  return now
}

export function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

/**
 * Scrolls the nearest scrolling ancestor so `el` is fully in view, aligned to its top.
 *
 * Sets that ancestor's offset directly rather than calling `scrollIntoView`: Chromium runs
 * one smooth `scrollIntoView` at a time, so a reveal issued in the same commit as the
 * conversation's own follow scroll would cancel it, or be cancelled by it.
 */
export function reveal(el: HTMLElement | null, margin = 6): void {
  if (!el) return
  let box = el.parentElement
  while (box && !(/(auto|scroll)/.test(getComputedStyle(box).overflowY) && box.scrollHeight > box.clientHeight)) {
    box = box.parentElement
  }
  if (!box) return
  const top = el.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop
  const visible = top >= box.scrollTop && top + el.offsetHeight <= box.scrollTop + box.clientHeight
  if (!visible) box.scrollTop = Math.max(0, top - margin)
}

/** Reveals the element carrying the returned ref when it first mounts. */
export function useRevealOnMount<T extends HTMLElement>() {
  const node = useRef<T>(null)
  useEffect(() => { reveal(node.current) }, [])
  return node
}
