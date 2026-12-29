export type DiagramTheme = 'dark' | 'light'
export type DiagramStatus = 'idle' | 'error'

function textOf(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(textOf).join('')
  return ''
}

export function extractMermaidSource(props: {
  className?: unknown
  children?: unknown
}): string | null {
  const className = typeof props.className === 'string' ? props.className : ''
  const langs = className.split(/\s+/).filter(Boolean)
  if (!langs.includes('language-mermaid')) return null
  const source = textOf(props.children).replace(/\n$/, '')
  return source.trim() ? source : null
}

export function mermaidCacheKey(source: string, theme: DiagramTheme): string {
  return `${theme}\u0000${source.trim()}`
}

export function mermaidViewState(source: string, streaming: boolean, status: DiagramStatus): {
  mode: 'diagram' | 'code'
} {
  if (streaming || status === 'error' || !source.trim()) return { mode: 'code' }
  return { mode: 'diagram' }
}

/**
 * Mermaid bakes its root id into the SVG (id attr, marker/filter refs, embedded
 * <style> selectors). The same source renders to the same cached SVG, so reuse
 * would duplicate DOM ids; rewrite them to a per-instance namespaced id.
 */
export function namespaceMermaidSvg(svg: string, instanceId: string): string {
  const root = /<svg[^>]*\sid="([^"]+)"/.exec(svg)
  if (!root) return svg
  const original = root[1]
  return svg.split(original).join(instanceId)
}
