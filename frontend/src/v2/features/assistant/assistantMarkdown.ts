/**
 * AI 助手安全 Markdown 渲染器（防 XSS）+ 可点击实体芯片识别。
 * 支持：代码块、行内代码、加粗、标题、无序/有序列表、换行，以及自动识别
 * 「任务 #123」「批次 #45」「素材 #789」为可点击按钮（data-entity-type / data-entity-id）。
 */

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function linkifyEntities(html: string): string {
  return html
    .replace(
      /(任务|Task)\s*#(\d+)/gi,
      '<button type="button" class="iris-entity-chip" data-entity-type="task" data-entity-id="$2">任务 #$2</button>',
    )
    .replace(
      /(批次|Batch)\s*#(\d+)/gi,
      '<button type="button" class="iris-entity-chip" data-entity-type="batch" data-entity-id="$2">批次 #$2</button>',
    )
    .replace(
      /(素材|资源|Resource)\s*#(\d+)/gi,
      '<button type="button" class="iris-entity-chip" data-entity-type="resource" data-entity-id="$2">素材 #$2</button>',
    )
}

function renderInline(text: string): string {
  let out = escapeHtml(text)
  // 行内代码
  out = out.replace(/`([^`]+)`/g, '<code class="iris-inline-code">$1</code>')
  // 加粗
  out = out.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
  // 实体芯片
  out = linkifyEntities(out)
  return out
}

export function renderAssistantMarkdown(source: string): string {
  if (!source) return ''
  const blocks: string[] = []
  const codeBlockRe = /```(\w*)\n([\s\S]*?)```/g
  let lastIndex = 0
  let match: RegExpExecArray | null

  const pushTextPart = (part: string) => {
    const lines = part.split('\n')
    let inUl = false
    let inOl = false
    const closeLists = () => {
      if (inUl) { blocks.push('</ul>'); inUl = false }
      if (inOl) { blocks.push('</ol>'); inOl = false }
    }
    for (const rawLine of lines) {
      const line = rawLine.trimEnd()
      const ulMatch = /^\s*[-*•]\s+(.+)$/.exec(line)
      const olMatch = /^\s*\d+[.)]\s+(.+)$/.exec(line)
      const hMatch = /^(#{1,3})\s+(.+)$/.exec(line)
      if (ulMatch) {
        if (inOl) { blocks.push('</ol>'); inOl = false }
        if (!inUl) { blocks.push('<ul class="iris-md-list">'); inUl = true }
        blocks.push(`<li>${renderInline(ulMatch[1])}</li>`)
      } else if (olMatch) {
        if (inUl) { blocks.push('</ul>'); inUl = false }
        if (!inOl) { blocks.push('<ol class="iris-md-list">'); inOl = true }
        blocks.push(`<li>${renderInline(olMatch[1])}</li>`)
      } else if (hMatch) {
        closeLists()
        const level = Math.min(4, hMatch[1].length + 2)
        blocks.push(`<h${level} class="iris-md-h">${renderInline(hMatch[2])}</h${level}>`)
      } else if (line.trim() === '') {
        closeLists()
      } else {
        closeLists()
        blocks.push(`<p class="iris-md-p">${renderInline(line)}</p>`)
      }
    }
    closeLists()
  }

  while ((match = codeBlockRe.exec(source)) !== null) {
    if (match.index > lastIndex) {
      pushTextPart(source.slice(lastIndex, match.index))
    }
    const lang = escapeHtml(match[1] || 'text')
    const code = escapeHtml(match[2].replace(/\n$/, ''))
    blocks.push(
      `<pre class="iris-code-block" data-lang="${lang}"><code>${code}</code></pre>`,
    )
    lastIndex = match.index + match[0].length
  }
  if (lastIndex < source.length) {
    pushTextPart(source.slice(lastIndex))
  }
  return blocks.join('')
}
