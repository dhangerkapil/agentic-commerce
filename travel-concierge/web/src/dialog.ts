import { useLayoutEffect, useRef } from 'react'

/**
 * The part of a drawer that only exists for somebody who is not using a mouse.
 *
 * Both drawers already closed on Escape, which is the half of the dialog contract that
 * is easy to remember. The other half is what happens to focus, and without it a drawer
 * is a trap in the opposite direction from the usual one: opening it leaves focus on the
 * button behind the scrim, so the first Tab walks into a page the reader cannot see,
 * every control on it is still reachable and announced, and closing drops focus on
 * `<body>` — which sends the next Tab back to the top of the document rather than to the
 * button they were standing on. None of that is visible in a screenshot, which is why it
 * survived a UI pass that changed almost everything else about these panels.
 *
 * Three things, in an order that matters:
 *
 *  1. Remember the control that opened the dialog, *before* anything moves.
 *  2. Make everything outside the dialog inert and invisible to assistive technology,
 *     then put focus inside it and keep Tab there.
 *  3. On the way out, un-hide the page first and only then give focus back — focusing a
 *     node inside an `inert` subtree silently does nothing, and the failure looks
 *     exactly like not having written this at all.
 *
 * Nothing here is specific to what a given drawer contains, so it is written once and
 * both use it. That also fixes the transition between them: Details unmounts and hands
 * focus back to the header button, and the KPI drawer mounting a moment later reads that
 * same button as its own opener. The chain arrives at the right place without either
 * component knowing the other exists.
 */

/**
 * What a Tab press can land on.
 *
 * Deliberately not `[contenteditable]`, `audio[controls]` and the rest of the
 * exhaustive list: this covers what these two drawers actually contain — buttons, the
 * copy controls, and anything explicitly given a tab stop — and a selector that claims
 * to be complete but is not is worse than one whose limits are written down.
 */
const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), '
  + 'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

/**
 * `inert` is what actually stops the background being reachable, including by pointer
 * and by screen reader. It is in every browser this UI targets, but the feature check is
 * cheap and the fallback — `aria-hidden` plus the Tab handler below — still leaves the
 * dialog usable rather than half-wired.
 */
const SUPPORTS_INERT =
  typeof HTMLElement !== 'undefined' && 'inert' in HTMLElement.prototype

export interface DialogRefs {
  /** Goes on the dialog element itself, which must carry `tabIndex={-1}`. */
  panel: React.RefObject<HTMLElement>
  /** Goes on the backdrop. Named so it can stay clickable while the rest goes inert. */
  scrim: React.RefObject<HTMLDivElement>
}

export function useDialog(onClose: () => void): DialogRefs {
  const panel = useRef<HTMLElement>(null)
  const scrim = useRef<HTMLDivElement>(null)
  const close = useRef(onClose)

  // Latched through a ref rather than named as a dependency below. `onClose` is a fresh
  // arrow on every render of the parent, so a dependency on it would tear the whole trap
  // down and rebuild it mid-dialog — re-reading `document.activeElement` as the "opener"
  // when it is by then a control *inside* the dialog, and restoring focus on close to a
  // node that was removed with the dialog.
  useLayoutEffect(() => {
    close.current = onClose
  })

  useLayoutEffect(() => {
    const el = panel.current
    if (!el) return

    const opener = document.activeElement as HTMLElement | null
    const show = hide(el, scrim.current)
    el.focus()

    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        close.current()
        return
      }
      if (e.key !== 'Tab') return

      // Re-read on every press. The KPI drawer's contents arrive from a fetch, and the
      // copy buttons in Run details appear as ids do; a list captured at open would be
      // wrong by the time anybody pressed Tab.
      const stops = Array.from(el.querySelectorAll<HTMLElement>(FOCUSABLE))
        .filter((n) => n.getClientRects().length > 0)
      if (stops.length === 0) {
        e.preventDefault()
        el.focus()
        return
      }

      const first = stops[0]
      const last = stops[stops.length - 1]
      const here = document.activeElement
      if (!el.contains(here)) {
        // Focus got out — clicking the scrim puts it on `<body>`, which is not a
        // failure of the trap so much as the browser having nowhere else to put it.
        // Tab pulls it back in rather than starting a walk through the hidden page.
        e.preventDefault()
        ;(e.shiftKey ? last : first).focus()
      } else if (e.shiftKey && (here === first || here === el)) {
        e.preventDefault()
        last.focus()
      } else if (!e.shiftKey && here === last) {
        e.preventDefault()
        first.focus()
      }
    }

    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('keydown', onKey)
      show()
      // `isConnected` because the opener need not have survived. The Business KPIs
      // button lives inside Run details and is gone by the time the KPI drawer closes;
      // there, the chain described above has already moved the opener one step back to
      // the header, and this is the guard that keeps a stale node from being focused.
      if (opener?.isConnected) opener.focus()
    }
  }, [])

  return { panel, scrim }
}

/**
 * Hide everything that is not the dialog, and hand back the undo.
 *
 * Walks up from the dialog marking each level's siblings, which is the only way to do
 * this that does not depend on where in the tree the dialog happens to be rendered. The
 * scrim is spared: it is the click-to-dismiss target, and `inert` suppresses pointer
 * events as well as focus, so muting it would quietly delete that gesture.
 */
function hide(panel: Element, scrim: Element | null): () => void {
  const undo: Array<() => void> = []
  const spare = new Set<Element | null>([panel, scrim])

  for (let node = panel; node.parentElement && node !== document.body; node = node.parentElement) {
    for (const sibling of Array.from(node.parentElement.children)) {
      if (sibling === node || spare.has(sibling)) continue
      undo.push(mute(sibling as HTMLElement))
    }
  }
  return () => undo.forEach((f) => f())
}

/** One element out of reach, and the exact restoration of what was there before. */
function mute(el: HTMLElement): () => void {
  const aria = el.getAttribute('aria-hidden')
  const alreadyInert = el.hasAttribute('inert')

  el.setAttribute('aria-hidden', 'true')
  if (SUPPORTS_INERT && !alreadyInert) el.setAttribute('inert', '')

  return () => {
    if (aria === null) el.removeAttribute('aria-hidden')
    else el.setAttribute('aria-hidden', aria)
    if (SUPPORTS_INERT && !alreadyInert) el.removeAttribute('inert')
  }
}
