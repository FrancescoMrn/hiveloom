type Block =
  | { kind: 'code'; lang: string; text: string }
  | { kind: 'para' | 'bullet' | 'h1' | 'h2'; text: string }

/**
 * The reply, rendered as the small subset of Markdown a harness actually
 * emits: fenced code, headings, bullets, and inline emphasis, bold and code.
 *
 * A subset rather than a library on purpose. Everything outside these forms
 * stays verbatim, so text a harness never meant as markup is not silently
 * restyled, and there is no HTML path at all — every leaf is a React text
 * node, which is what makes a reply from a model incapable of injecting
 * markup into this window.
 */
export function MessageBody({ text }: { text: string }) {
  return (
    <div className="msg-body">
      {parseBlocks(text).map((block, index) =>
        block.kind === 'code' ? (
          <div className="code-block" key={index}>
            <div className="code-block-head">
              <span className="mono">{block.lang || 'text'}</span>
              <button
                className="msg-action"
                onClick={() => void navigator.clipboard?.writeText(block.text)}
              >
                <i className="ph ph-copy" />
                Copy
              </button>
            </div>
            <pre>{block.text}</pre>
          </div>
        ) : block.kind === 'bullet' ? (
          <div className="md-bullet" key={index}>
            <span>•</span>
            <p>
              <Inline text={block.text} />
            </p>
          </div>
        ) : block.kind === 'para' ? (
          <p key={index}>
            <Inline text={block.text} />
          </p>
        ) : (
          <div className={`md-${block.kind}`} key={index}>
            <Inline text={block.text} />
          </div>
        ),
      )}
    </div>
  )
}

function parseBlocks(text: string): Block[] {
  const blocks: Block[] = []
  const chunks = text.split('```')
  chunks.forEach((chunk, index) => {
    // Odd chunks are inside a fence. An unterminated fence leaves a final odd
    // chunk, which is still code — the model was mid-block, not mid-prose.
    if (index % 2 === 1) {
      const newline = chunk.indexOf('\n')
      blocks.push({
        kind: 'code',
        lang: newline === -1 ? '' : chunk.slice(0, newline).trim(),
        text: (newline === -1 ? chunk : chunk.slice(newline + 1)).replace(/\n$/, ''),
      })
      return
    }
    for (const line of chunk.split('\n')) {
      const raw = line.trim()
      if (!raw) continue
      const heading = /^(#{1,6})\s+(.*)$/.exec(raw)
      if (heading) {
        blocks.push({ kind: heading[1].length === 1 ? 'h1' : 'h2', text: heading[2] })
        continue
      }
      const bullet = /^[-*]\s+(.*)$/.exec(raw)
      if (bullet) {
        blocks.push({ kind: 'bullet', text: bullet[1] })
        continue
      }
      blocks.push({ kind: 'para', text: raw })
    }
  })
  return blocks
}

const INLINE = /(\*\*[^*]+\*\*|__[^_]+__|`[^`]+`|\*[^*]+\*|_[^_]+_|\[[^\]]+\]\([^)]+\))/g

function Inline({ text }: { text: string }) {
  const parts: React.ReactNode[] = []
  let cursor = 0
  let match: RegExpExecArray | null
  INLINE.lastIndex = 0
  while ((match = INLINE.exec(text)) !== null) {
    if (match.index > cursor) parts.push(text.slice(cursor, match.index))
    const token = match[0]
    const key = `${match.index}`
    if (token.startsWith('**') || token.startsWith('__')) {
      parts.push(<strong key={key}>{token.slice(2, -2)}</strong>)
    } else if (token.startsWith('`')) {
      parts.push(
        <code className="md-code" key={key}>
          {token.slice(1, -1)}
        </code>,
      )
    } else if (token.startsWith('[')) {
      // The label only. A reply's URL is data, not something this window
      // should turn into a click target on the model's say-so.
      parts.push(
        <span className="md-link" key={key} title={token.slice(token.indexOf('(') + 1, -1)}>
          {token.slice(1, token.indexOf(']'))}
        </span>,
      )
    } else {
      parts.push(<em key={key}>{token.slice(1, -1)}</em>)
    }
    cursor = match.index + token.length
  }
  if (cursor < text.length) parts.push(text.slice(cursor))
  return <>{parts}</>
}
