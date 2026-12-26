import type { ReactNode } from 'react'

type Block =
  | { kind: 'paragraph'; lines: string[] }
  | { kind: 'list'; ordered: boolean; items: string[] }

function inlineMarkdown(text: string, keyPrefix: string): ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*|__[^_]+__)/g)
  return parts.map((part, index) => {
    const bold = part.match(/^(?:\*\*|__)(.+)(?:\*\*|__)$/)
    return bold
      ? <strong key={`${keyPrefix}-${index}`}>{bold[1]}</strong>
      : part
  })
}

function parseBlocks(content: string): Block[] {
  const blocks: Block[] = []
  let paragraph: string[] = []
  let list: { ordered: boolean; items: string[] } | null = null
  const flushParagraph = () => {
    if (paragraph.length) blocks.push({ kind: 'paragraph', lines: paragraph })
    paragraph = []
  }
  const flushList = () => {
    if (list) blocks.push({ kind: 'list', ...list })
    list = null
  }

  for (const line of content.replace(/\r\n?/g, '\n').split('\n')) {
    const match = line.match(/^\s*(?:([-*+])|(\d+[.)]))\s+(.+)$/)
    if (match) {
      flushParagraph()
      const ordered = Boolean(match[2])
      if (list && list.ordered !== ordered) flushList()
      list ??= { ordered, items: [] }
      list.items.push(match[3])
    } else if (!line.trim()) {
      flushParagraph()
      flushList()
    } else {
      flushList()
      paragraph.push(line)
    }
  }
  flushParagraph()
  flushList()
  return blocks
}

export function SafeMarkdown({ content }: { content: string }) {
  return <div className="assistant-markdown">
    {parseBlocks(content).map((block, index) => block.kind === 'paragraph'
      ? <p key={`p-${index}`}>{block.lines.map((line, lineIndex) => <span key={lineIndex}>{lineIndex > 0 && <br />}{inlineMarkdown(line, `p-${index}-${lineIndex}`)}</span>)}</p>
      : block.ordered
        ? <ol key={`l-${index}`}>{block.items.map((item, itemIndex) => <li key={itemIndex}>{inlineMarkdown(item, `l-${index}-${itemIndex}`)}</li>)}</ol>
        : <ul key={`l-${index}`}>{block.items.map((item, itemIndex) => <li key={itemIndex}>{inlineMarkdown(item, `l-${index}-${itemIndex}`)}</li>)}</ul>)}
  </div>
}
