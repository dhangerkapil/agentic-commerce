import { Fragment, type ReactNode } from 'react'

/**
 * The small slice of Markdown the concierge actually emits: `**bold**`, `_italic_`,
 * `- ` bullets, `1. ` numbered lists, and blank-line-separated paragraphs.
 *
 * Numbered lists are not decoration here. The concierge ranks products and then refers
 * back to the ranks in prose — "#2 is $20.00 cheaper" — so a renderer that loses the
 * numbering produces text that cites positions the reader can no longer see. Worse, the
 * paragraph path joins its lines with a space, so three ranked products silently become
 * one run-on sentence. The list is rendered with `start` taken from the first item's own
 * number rather than left to the browser's default, so a list that begins at 2 still
 * says 2.
 *
 * Hand-written rather than pulled from a library, for one reason that matters more than
 * bundle size: this builds React elements directly and never touches
 * `dangerouslySetInnerHTML`. The reply is assembled from catalogue data — product
 * titles, review quotes — and while that data is generated here today, the whole point
 * of the prompt-injection handling elsewhere in this codebase is that text arriving from
 * a tool is treated as untrusted. One of the seeded reviews in this very catalogue
 * contains an injection payload on purpose. Rendering it through `innerHTML` would undo
 * every defence at the last step, in the one place nobody thinks to look.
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
  let numbered: Array<[number, string]> = []

  const flushPara = () => {
    if (!para.length) return
    // A short line ending in a colon introduces what follows — "Why it wins:" above a
    // list. Set as a label so a long reply scans as sections rather than as one wall.
    const lead = para.length === 1 && para[0].length <= 64 && para[0].endsWith(':')
    // Consecutive "Label: value" lines are a record, not prose — "Order reference: …",
    // "Status: …" — and joining them with spaces turns them into one run-on sentence.
    const record = para.length > 1 && para.every((l) => FIELD.test(l))
    out.push(
      <p key={`p${out.length}`} className={lead ? 'md-p md-lead' : 'md-p'}>
        {record
          ? para.map((l, i) => <Fragment key={i}>{i > 0 && <br />}{inline(l)}</Fragment>)
          : inline(para.join(' '))}
      </p>,
    )
    para = []
  }

  const flushList = () => {
    if (bullets.length) {
      out.push(
        <ul key={`u${out.length}`} className="md-ul">
          {bullets.map((b, i) => <li key={i}>{inline(b)}</li>)}
        </ul>,
      )
      bullets = []
    }
    if (numbered.length) {
      out.push(
        <ol key={`o${out.length}`} className="md-ul md-ol" start={numbered[0][0]}>
          {numbered.map(([, b], i) => <li key={i}>{inline(b)}</li>)}
        </ol>,
      )
      numbered = []
    }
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
      // A bullet interrupting a numbered list ends it; the two never interleave in
      // anything the concierge writes, and merging them would renumber silently.
      if (numbered.length) flushList()
      bullets.push(bullet[1])
      continue
    }

    const item = /^\s*(\d{1,3})[.)]\s+(.*)$/.exec(line)
    if (item) {
      flushPara()
      if (bullets.length) flushList()
      numbered.push([Number(item[1]), item[2]])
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

//: `**bold**` first so that `_x_` inside a bold run is still reached by recursion. Underscore
//: emphasis needs a word boundary on both sides, or `add_to_itinerary` turns italic.
const INLINE = /(\*\*[^*]+\*\*|(?<!\w)__[^_]+__(?!\w)|\*[^*\s][^*]*\*|(?<!\w)_[^_\s][^_]*_(?!\w)|`[^`]+`)/

//: A short label, a colon, then a value: one field of a record.
const FIELD = /^[^\s:][^:]{0,40}:\s+\S/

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
