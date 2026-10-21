import { Fragment, type ReactNode } from 'react'

/**
 * The small slice of Markdown the concierge actually emits: `**bold**`, `_italic_`,
 * `- ` bullets, and blank-line-separated paragraphs.
 *
 * Hand-written rather than pulled from a library, for one reason that matters more
 * than bundle size: this builds React elements directly and never touches
 * `dangerouslySetInnerHTML`. The reply is assembled from catalogue data — hotel names,
 * activity titles — and while that data is generated here today, the whole point of
 * the prompt-injection handling elsewhere in this codebase is that text arriving from
 * a tool is treated as untrusted. Rendering it through `innerHTML` would undo that at
 * the last step, in the one place nobody thinks to look.
 *
 * Unrecognised syntax degrades to literal text, which is the right failure: a stray
 * backtick shows up as a backtick rather than swallowing the rest of the message.
 */
export function Markdown({ text }: { text: string }) {
  return <>{blocks(text)}</>
}

function blocks(text: string): ReactNode[] {
  const lines = text.split('\n')
  const out: ReactNode[] = []
  let para: string[] = []
  let bullets: string[] = []

  const flushPara = () => {
    if (!para.length) return
    out.push(
      <p key={`p${out.length}`} className="md-p">
        {inline(para.join(' '))}
      </p>,
    )
    para = []
  }

  const flushList = () => {
    if (!bullets.length) return
    out.push(
      <ul key={`u${out.length}`} className="md-ul">
        {bullets.map((b, i) => <li key={i}>{inline(b)}</li>)}
      </ul>,
    )
    bullets = []
  }

  for (const raw of lines) {
    const line = raw.trimEnd()

    if (!line.trim()) {
      flushPara()
      flushList()
      continue
    }

    const bullet = /^\s*[-*•]\s+(.*)$/.exec(line)
    if (bullet) {
      flushPara()
      bullets.push(bullet[1])
      continue
    }

    const heading = /^\s*(#{1,4})\s+(.*)$/.exec(line)
    if (heading) {
      flushPara()
      flushList()
      out.push(<p key={`h${out.length}`} className="md-h">{inline(heading[2])}</p>)
      continue
    }

    flushList()
    para.push(line.trim())
  }

  flushPara()
  flushList()
  return out
}

//: `**bold**` first so that `_x_` inside a bold run is still reached by recursion.
const INLINE = /(\*\*[^*]+\*\*|__[^_]+__|\*[^*\s][^*]*\*|_[^_\s][^_]*_|`[^`]+`)/

function inline(text: string): ReactNode[] {
  const parts = text.split(INLINE).filter((s) => s !== '')
  return parts.map((part, i) => {
    if (/^(\*\*|__).+(\*\*|__)$/.test(part)) {
      return <strong key={i}>{inline(part.slice(2, -2))}</strong>
    }
    if (/^`.+`$/.test(part)) {
      return <code key={i} className="md-code">{part.slice(1, -1)}</code>
    }
    if (/^[*_].+[*_]$/.test(part)) {
      return <em key={i}>{inline(part.slice(1, -1))}</em>
    }
    return <Fragment key={i}>{part}</Fragment>
  })
}
