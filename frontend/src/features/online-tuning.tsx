export type WritableParameter = {
  key: string
  label?: string
  type?: string
  current?: unknown
  writable: boolean
  previewable?: boolean
  minimum?: number
  maximum?: number
  step?: number
  enum?: unknown[]
}
export type TuningNode = { uuid: string; flowId: string; name: string; parameters: WritableParameter[] }
type OnlineTuningProps = {
  nodes: TuningNode[]
  drafts: Record<string, string>
  busy: boolean
  status: string
  onDraft: (node: TuningNode, parameter: WritableParameter, value: string) => void
  onApply: (node: TuningNode, parameter: WritableParameter) => void
  onPreview: (node: TuningNode) => void
}

const draftKey = (node: TuningNode, parameter: WritableParameter) => `${node.uuid}:${parameter.key}`
const valueText = (value: unknown) => typeof value === 'string' ? value : value === undefined || value === null ? '' : String(value)

export function OnlineTuningPanel({ nodes, drafts, busy, status, onDraft, onApply, onPreview }: OnlineTuningProps) {
  const configurable = nodes.filter((node) => node.parameters.some((parameter) => parameter.writable))
  return (
    <section className="online-tuning" aria-label="在线调参">
      <div className="tuning-intro"><strong>方案可写参数</strong><p>参数来自当前导入方案。下发使用方案与参数版本校验；独立试算不会修改生产状态。</p></div>
      {status ? <div className="tuning-status" role="status">{status}</div> : null}
      {!configurable.length ? <div className="empty-state">当前方案没有可写参数</div> : configurable.map((node) => (
        <section className="tuning-node" key={node.uuid} aria-label={`${node.name} 参数`}>
          <header><div><strong>{node.name}</strong><small>{node.parameters.filter((parameter) => parameter.writable).length} 项可写</small></div><button type="button" disabled={busy || !node.parameters.some((parameter) => parameter.previewable)} onClick={() => onPreview(node)}>独立试算</button></header>
          {node.parameters.filter((parameter) => parameter.writable).map((parameter) => {
            const key = draftKey(node, parameter)
            const current = valueText(parameter.current)
            const value = drafts[key] ?? current
            const options = parameter.enum
            return <div className="tuning-parameter" key={parameter.key}>
              <label>{parameter.label || parameter.key}
                {Array.isArray(options) && options.length ? <select aria-label={`${node.name} ${parameter.label || parameter.key}`} value={value} onChange={(event) => onDraft(node, parameter, event.target.value)}>{options.map((option) => <option key={String(option)} value={String(option)}>{String(option)}</option>)}</select> : <input aria-label={`${node.name} ${parameter.label || parameter.key}`} type={parameter.type === 'integer' || parameter.type === 'number' ? 'number' : parameter.type === 'boolean' ? 'checkbox' : 'text'} checked={parameter.type === 'boolean' ? value === 'true' : undefined} value={parameter.type === 'boolean' ? undefined : value} min={parameter.minimum} max={parameter.maximum} step={parameter.step ?? (parameter.type === 'integer' ? 1 : 'any')} onChange={(event) => onDraft(node, parameter, parameter.type === 'boolean' ? String(event.target.checked) : event.target.value)} />}
              </label>
              <button type="button" disabled={busy || value === current} onClick={() => onApply(node, parameter)}>下发</button>
            </div>
          })}
        </section>
      ))}
    </section>
  )
}
