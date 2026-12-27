import type { Citation } from '../types'

export function Source({ source }: { source: Citation }) {
  return <details className="source" data-source={source.index}>
    <summary>[{source.index}] {source.document_title}{source.document_version && ` v${source.document_version}`} · {source.locator}</summary>
    {source.snippet}
  </details>
}
