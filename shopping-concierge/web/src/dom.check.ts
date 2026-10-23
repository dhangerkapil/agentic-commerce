/*
 * A browser for `app.check.ts`: happy-dom's window, installed on the globals React and the
 * app read, before either is loaded. Imported first by that check and by nothing in the
 * app, so it never reaches the bundle.
 */

import { Window } from 'happy-dom'

export const browser = new Window({ url: 'https://shopping.check/', width: 1440, height: 900 })

const g = globalThis as unknown as Record<string, unknown>
const w = browser as unknown as Record<string, unknown>
for (const name of [
  'window', 'document', 'navigator', 'location', 'history', 'sessionStorage', 'localStorage',
  'Node', 'Element', 'HTMLElement', 'HTMLButtonElement', 'HTMLTextAreaElement', 'HTMLInputElement',
  'SVGElement', 'Text', 'DocumentFragment', 'Event', 'MouseEvent', 'KeyboardEvent', 'FocusEvent',
  'InputEvent', 'CustomEvent', 'MutationObserver', 'getComputedStyle', 'requestAnimationFrame',
  'cancelAnimationFrame', 'matchMedia',
]) {
  const value = w[name]
  const bound = typeof value === 'function' && /^[a-z]/.test(name) ? (value as (...a: unknown[]) => unknown).bind(browser) : value
  Object.defineProperty(g, name, { value: bound, configurable: true, writable: true })
}
g.IS_REACT_ACT_ENVIRONMENT = true

// The conversation scrolls its last message into view; a no-op here if happy-dom lacks it.
const proto = (browser as unknown as { HTMLElement: { prototype: Record<string, unknown> } }).HTMLElement.prototype
if (typeof proto.scrollIntoView !== 'function') proto.scrollIntoView = () => undefined
