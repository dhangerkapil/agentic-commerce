import type { ReactElement } from 'react'

/*
 * The app's glyphs. Drawn for this project on a 24-unit grid as plain strokes, so one
 * `currentColor` and one stroke width style all of them, and none needs a font, a sprite
 * sheet or a network request.
 */
const GLYPHS = {
  cart: (
    <>
      <path d="M3 4h2.2l2 12.2a1.6 1.6 0 0 0 1.6 1.3h8.9a1.6 1.6 0 0 0 1.6-1.3L21 8H6.1" />
      <circle cx="9.5" cy="20.5" r="1.3" />
      <circle cx="17.5" cy="20.5" r="1.3" />
    </>
  ),
  bag: (
    <>
      <path d="M5 8h14l-1.2 11.2a2 2 0 0 1-2 1.8H8.2a2 2 0 0 1-2-1.8z" />
      <path d="M9 10V6.5a3 3 0 0 1 6 0V10" />
    </>
  ),
  laptop: (
    <>
      <rect x="4.5" y="5" width="15" height="10.5" rx="1.5" />
      <path d="M2.5 19h19M4.5 15.5 3 19M19.5 15.5 21 19" />
    </>
  ),
  monitor: (
    <>
      <rect x="3" y="4" width="18" height="12" rx="1.6" />
      <path d="M12 16v4M8.5 20h7" />
    </>
  ),
  headphones: (
    <>
      <path d="M4.5 15.5V12a7.5 7.5 0 0 1 15 0v3.5" />
      <rect x="3" y="14" width="4.2" height="6.5" rx="1.6" />
      <rect x="16.8" y="14" width="4.2" height="6.5" rx="1.6" />
    </>
  ),
  coffee: (
    <>
      <path d="M5 9.5h11v4.5a5 5 0 0 1-5 5h-1a5 5 0 0 1-5-5z" />
      <path d="M16 11h1.4a2.4 2.4 0 0 1 0 4.8h-1.8" />
      <path d="M8.5 3.5c-.7.9-.7 1.8 0 2.7M12 3.5c-.7.9-.7 1.8 0 2.7M4 21.5h13" />
    </>
  ),
  shoe: (
    <>
      <path d="M3 18V10.5h4.2l2.6 3 4.8 1.3c3 .8 5.4 1.6 6.1 3a1 1 0 0 1-.9 1.2H4a1 1 0 0 1-1-1z" />
      <path d="M3 16.5h11M9.4 12.4l1.3-1.3M12 13.6l1.2-1.3" />
    </>
  ),
  backpack: (
    <>
      <path d="M5.5 10.5a6.5 6.5 0 0 1 13 0V19a2 2 0 0 1-2 2h-9a2 2 0 0 1-2-2z" />
      <path d="M9.5 4.6v-.8a1.3 1.3 0 0 1 1.3-1.3h2.4a1.3 1.3 0 0 1 1.3 1.3v.8" />
      <path d="M8.5 21v-4a1 1 0 0 1 1-1h5a1 1 0 0 1 1 1v4M9 12.5h6" />
    </>
  ),
  watch: (
    <>
      <rect x="6.5" y="6.5" width="11" height="11" rx="3" />
      <path d="M9 6.5l.6-3.5h4.8l.6 3.5M9 17.5l.6 3.5h4.8l.6-3.5M12 9.5V12l1.6 1.2" />
    </>
  ),
  camera: (
    <>
      <path d="M4 7.5h3.2L8.8 5h6.4l1.6 2.5H20a1 1 0 0 1 1 1V18a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V8.5a1 1 0 0 1 1-1z" />
      <circle cx="12" cy="13" r="3.6" />
    </>
  ),
  heart: (
    <path d="M12 20s-7.5-4.6-7.5-10.3A4.2 4.2 0 0 1 12 7.2a4.2 4.2 0 0 1 7.5 2.5C19.5 15.4 12 20 12 20z" />
  ),
  sparkle: (
    <>
      <path d="M12 3.5l1.7 5 5 1.7-5 1.7-1.7 5-1.7-5-5-1.7 5-1.7z" />
      <path d="M18.5 15.5l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7z" />
    </>
  ),
  search: (
    <>
      <circle cx="11" cy="11" r="6.5" />
      <path d="M16 16l4.5 4.5" />
    </>
  ),
  shield: (
    <path d="M12 3l7 2.8v5.5c0 4.3-2.9 8-7 9.7-4.1-1.7-7-5.4-7-9.7V5.8z" />
  ),
  shieldCheck: (
    <>
      <path d="M12 3l7 2.8v5.5c0 4.3-2.9 8-7 9.7-4.1-1.7-7-5.4-7-9.7V5.8z" />
      <path d="M9 12.2l2.1 2.1 4-4.1" />
    </>
  ),
  lock: (
    <>
      <rect x="5" y="10.5" width="14" height="10" rx="2" />
      <path d="M8 10.5V8a4 4 0 0 1 8 0v2.5M12 14.5v2.4" />
    </>
  ),
  check: <path d="M5 12.5l4.2 4.2L19 7" />,
  checkCircle: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M8.2 12.2l2.6 2.6 5-5.2" />
    </>
  ),
  x: <path d="M6.5 6.5l11 11M17.5 6.5l-11 11" />,
  xCircle: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M9 9l6 6M15 9l-6 6" />
    </>
  ),
  ban: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M5.7 5.7l12.6 12.6" />
    </>
  ),
  alert: (
    <>
      <path d="M12 4.2L2.9 19.6a1 1 0 0 0 .9 1.4h16.4a1 1 0 0 0 .9-1.4z" />
      <path d="M12 10v4.5M12 17.6v.01" />
    </>
  ),
  info: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 11v5.2M12 7.9v.01" />
    </>
  ),
  clock: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 7.5V12l3 2" />
    </>
  ),
  user: (
    <>
      <circle cx="12" cy="8" r="4" />
      <path d="M4.5 20.5a7.5 7.5 0 0 1 15 0" />
    </>
  ),
  hub: (
    <>
      <circle cx="12" cy="12" r="2.8" />
      <circle cx="5" cy="5.5" r="2" />
      <circle cx="19" cy="5.5" r="2" />
      <circle cx="5" cy="18.5" r="2" />
      <circle cx="19" cy="18.5" r="2" />
      <path d="M6.6 7l3.3 3M17.4 7l-3.3 3M6.6 17l3.3-3M17.4 17l-3.3-3" />
    </>
  ),
  route: (
    <>
      <circle cx="12" cy="19.5" r="1.8" />
      <circle cx="5.5" cy="5" r="1.8" />
      <circle cx="18.5" cy="5" r="1.8" />
      <path d="M12 17.7V13M12 13 6.6 6.4M12 13l5.4-6.6" />
    </>
  ),
  decision: (
    <>
      <path d="M3.8 16.5a8.2 8.2 0 0 1 16.4 0" />
      <path d="M12 16.5l4.2-5M6.2 10.6l1 .8M12 8.3v1.3M17.8 10.6l-1 .8M3.8 19.5h16.4" />
      <circle cx="12" cy="16.5" r="1.5" />
    </>
  ),
  tag: (
    <>
      <path d="M3.5 12.4V5A1.5 1.5 0 0 1 5 3.5h7.4a1.5 1.5 0 0 1 1.06.44l7.1 7.1a1.5 1.5 0 0 1 0 2.12l-7.4 7.4a1.5 1.5 0 0 1-2.12 0l-7.1-7.1a1.5 1.5 0 0 1-.44-1.06z" />
      <circle cx="8" cy="8" r="1.5" />
    </>
  ),
  box: (
    <>
      <path d="M12 3l8 4.3v9.4L12 21l-8-4.3V7.3z" />
      <path d="M4 7.3l8 4.3 8-4.3M12 11.6V21" />
    </>
  ),
  calc: (
    <>
      <rect x="5" y="3" width="14" height="18" rx="2" />
      <path d="M8.5 7h7M8.5 11.5h.01M12 11.5h.01M15.5 11.5h.01M8.5 14.8h.01M12 14.8h.01M15.5 14.8h.01M8.5 18h.01M12 18h3.5" />
    </>
  ),
  receipt: (
    <>
      <path d="M6 3h12v18l-2-1.3-2 1.3-2-1.3-2 1.3-2-1.3L6 21z" />
      <path d="M9 8h6M9 11.5h6M9 15h3.5" />
    </>
  ),
  memory: (
    <>
      <ellipse cx="12" cy="6" rx="7" ry="2.8" />
      <path d="M5 6v6c0 1.5 3.1 2.8 7 2.8s7-1.3 7-2.8V6M5 12v6c0 1.5 3.1 2.8 7 2.8s7-1.3 7-2.8v-6" />
    </>
  ),
  bolt: <path d="M13 2.5L5 13.5h6l-1 8 8-11h-6z" />,
  bars: <path d="M4 20h16M7 16.5V12M12 16.5V7M17 16.5v-6.5" />,
  arrowRight: <path d="M5 12h14M13 6l6 6-6 6" />,
  chevronDown: <path d="M6 9l6 6 6-6" />,
  panel: (
    <>
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <path d="M14.5 4v16M17 8.5h1.5M17 12h1.5" />
    </>
  ),
  chat: (
    <path d="M4 5.5A1.5 1.5 0 0 1 5.5 4h13A1.5 1.5 0 0 1 20 5.5v9a1.5 1.5 0 0 1-1.5 1.5H10l-4.5 4v-4A1.5 1.5 0 0 1 4 14.5z" />
  ),
  compose: (
    <>
      <path d="M4 5.5A1.5 1.5 0 0 1 5.5 4h13A1.5 1.5 0 0 1 20 5.5v9a1.5 1.5 0 0 1-1.5 1.5H10l-4.5 4v-4A1.5 1.5 0 0 1 4 14.5z" />
      <path d="M12 7.5v5M9.5 10h5" />
    </>
  ),
  list: <path d="M8.5 7h11M8.5 12h11M8.5 17h11M4.5 7h.01M4.5 12h.01M4.5 17h.01" />,
  pulse: <path d="M3 12h4l2.5-6.5 4.5 13 2.5-6.5H21" />,
  truck: (
    <>
      <path d="M3 6.5h11v9H3zM14 9.5h3.6l3.4 3.4v2.6h-7" />
      <circle cx="7" cy="17.5" r="1.8" />
      <circle cx="17" cy="17.5" r="1.8" />
    </>
  ),
  card: (
    <>
      <rect x="3" y="5.5" width="18" height="13" rx="2" />
      <path d="M3 10h18M7 14.5h4" />
    </>
  ),
  store: (
    <>
      <path d="M4 9.5 5.5 4h13L20 9.5" />
      <path d="M4 9.5a2.67 2.67 0 0 0 5.33 0 2.67 2.67 0 0 0 5.34 0 2.67 2.67 0 0 0 5.33 0" />
      <path d="M5.5 11.8V20h13v-8.2M10 20v-4.5h4V20" />
    </>
  ),
  stop: <rect x="6.5" y="6.5" width="11" height="11" rx="2" />,
  send: (
    <>
      <path d="M20 4.5 3.5 11l6.8 2.7L13 20.5z" />
      <path d="M10.3 13.7 20 4.5" />
    </>
  ),
  download: (
    <>
      <path d="M12 4v11" />
      <path d="M7.5 10.5 12 15l4.5-4.5" />
      <path d="M4.5 15.5v2a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-2" />
    </>
  ),
  flask: (
    <>
      <path d="M9.5 3.5h5M10.5 3.5v5.2L5.2 18.2a1.6 1.6 0 0 0 1.4 2.3h10.8a1.6 1.6 0 0 0 1.4-2.3L13.5 8.7V3.5" />
      <path d="M7.6 14h8.8" />
    </>
  ),
} satisfies Record<string, ReactElement>

export type IconName = keyof typeof GLYPHS

interface Props {
  name: IconName
  size?: number
  strokeWidth?: number
  className?: string
  /** An accessible name. Omit it for a glyph that sits beside its own text. */
  title?: string
  filled?: boolean
}

export function Icon({ name, size = 18, strokeWidth = 1.75, className, title, filled = false }: Props) {
  return (
    <svg
      className={className ? `icon ${className}` : 'icon'}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill={filled ? 'currentColor' : 'none'}
      stroke="currentColor"
      strokeWidth={strokeWidth}
      strokeLinecap="round"
      strokeLinejoin="round"
      focusable="false"
      role={title ? 'img' : undefined}
      aria-label={title}
      aria-hidden={title ? undefined : true}
    >
      {GLYPHS[name]}
    </svg>
  )
}
