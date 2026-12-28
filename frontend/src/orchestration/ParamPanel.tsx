import { useCallback, useEffect, useMemo, useState } from 'react';
import { api, errorMessage, type NodeParamsResult, type ParamScope } from '../api/client';
import type { Manifest, ManifestNode, NodeParams, ParamSpec, PortSpec, RunRecord } from '../api/types';
import { useToast } from '../ui/toast';
import { AssetBrowserModal } from './AssetBrowserModal';
import { DIRECTION_LABELS, type PortDirection } from './boardModel';

export interface ParamPanelProps {
  nodeId: string | null;
  manifest: Manifest | null;
  onAddPortToBoard: (nodeId: string, direction: PortDirection, port: PortSpec) => void;
  onEditPortOnCanvas: (nodeId: string, direction: PortDirection, port: PortSpec) => void;
  onChanged: () => void;
}

const DIRECTIONS: PortDirection[] = ['inputs', 'outputs', 'intermediates'];
const RERUN_SCOPES: Array<{ value: ParamScope; label: string }> = [
  { value: 'node', label: '仅该节点' },
  { value: 'flow', label: '所在流程' },
  { value: 'scheme', label: '整个方案' },
];

function findNode(manifest: Manifest | null, nodeId: string | null): ManifestNode | null {
  if (!manifest || !nodeId) return null;
  for (const flow of manifest.flows) {
    const node = flow.nodes.find((item) => item.id === nodeId);
    if (node) return node;
  }
  return null;
}

function initialValue(params: NodeParams, spec: ParamSpec): unknown {
  if (spec.key in params.overrides) return params.overrides[spec.key];
  const recipe = params.recipeParams[spec.key];
  if (recipe && recipe.value !== undefined) return recipe.value;
  return spec.default ?? '';
}

function sameValue(a: unknown, b: unknown): boolean {
  return JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
}

function runSummary(run: RunRecord | undefined): string {
  if (!run) return '';
  const { ok, ng, error } = run.summary;
  return `${run.flowName}：${run.status}（OK ${ok} / NG ${ng} / 错误 ${error}）`;
}

function scopeSummary(result: NodeParamsResult): string {
  if (result.runs && result.runs.length > 0) return `已重跑 ${result.runs.length} 个流程：${result.status ?? ''}`;
  return runSummary(result.run);
}

export function ParamPanel({ nodeId, manifest, onAddPortToBoard, onEditPortOnCanvas, onChanged }: ParamPanelProps) {
  const toast = useToast();
  const node = useMemo(() => findNode(manifest, nodeId), [manifest, nodeId]);
  const [params, setParams] = useState<NodeParams | null>(null);
  const [values, setValues] = useState<Record<string, unknown>>({});
  const [baseline, setBaseline] = useState<Record<string, unknown>>({});
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const [sourceOverride, setSourceOverride] = useState<string | null>(null);
  const [rerunScope, setRerunScope] = useState<ParamScope>('flow');

  const load = useCallback(async (id: string) => {
    setLoading(true);
    try {
      const result = await api.nodeParams(id);
      const next: Record<string, unknown> = {};
      for (const spec of result.schema) next[spec.key] = initialValue(result, spec);
      setParams(result);
      setValues(next);
      setBaseline(next);
    } catch (error) {
      toast.push(`读取节点参数失败：${errorMessage(error)}`, 'error');
      setParams(null);
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    if (!nodeId) {
      setParams(null);
      setValues({});
      setBaseline({});
      return;
    }
    void load(nodeId);
  }, [nodeId, load]);

  useEffect(() => {
    setSourceOverride(node?.sourceOverride ?? null);
  }, [node]);

  const dirtyKeys = useMemo(() => {
    if (!params) return [];
    return params.schema.map((spec) => spec.key).filter((key) => !sameValue(values[key], baseline[key]));
  }, [params, values, baseline]);

  const save = async (scope: ParamScope) => {
    if (!nodeId || !params) return;
    const payload: Record<string, unknown> = {};
    for (const key of dirtyKeys) payload[key] = values[key];
    if (Object.keys(payload).length === 0) {
      toast.push('没有需要保存的修改', 'info');
      return;
    }
    setBusy(true);
    try {
      const result = await api.saveNodeParams(nodeId, payload, scope);
      toast.push(scope === 'none' ? '参数已保存' : `参数已保存并重跑，${scopeSummary(result)}`, 'ok');
      await load(nodeId);
      onChanged();
    } catch (error) {
      toast.push(`保存参数失败：${errorMessage(error)}`, 'error');
    } finally {
      setBusy(false);
    }
  };

  const reset = async () => {
    if (!nodeId) return;
    setBusy(true);
    try {
      await api.resetNodeParams(nodeId);
      toast.push('已恢复配方默认值', 'ok');
      await load(nodeId);
      onChanged();
    } catch (error) {
      toast.push(`重置参数失败：${errorMessage(error)}`, 'error');
    } finally {
      setBusy(false);
    }
  };

  if (!nodeId) {
    return (
      <div className="panel-empty">
        在左侧拓扑或看板中点击一个节点，这里会显示它的参数与端口契约。
      </div>
    );
  }

  return (
    <div className="param-panel">
      <div className="panel-node-head">
        <div>
          <div className="panel-node-name">{node?.displayName ?? params?.displayName ?? nodeId}</div>
          <div className="panel-node-op">{node?.opId ?? params?.opId ?? ''}</div>
        </div>
        {node && !node.supported ? <span className="topo-badge">未支持算子</span> : null}
      </div>

      {loading ? <div className="muted">正在读取参数…</div> : null}

      {params ? (
        <div className="param-form" data-testid="param-form">
          {params.schema.map((spec) => {
            const value = values[spec.key];
            const dirty = dirtyKeys.includes(spec.key);
            const inputId = `param-${spec.key}`;
            return (
              <label key={spec.key} className={`param-row${dirty ? ' is-dirty' : ''}`} htmlFor={inputId}>
                <span className="param-label">
                  {spec.label || spec.key}
                  {spec.unit ? <em>{spec.unit}</em> : null}
                  {dirty ? <b className="param-dirty">已修改</b> : null}
                </span>
                {spec.type === 'boolean' ? (
                  <input
                    id={inputId}
                    type="checkbox"
                    checked={value === true}
                    onChange={(event) => setValues((current) => ({ ...current, [spec.key]: event.target.checked }))}
                  />
                ) : spec.type === 'enum' ? (
                  <select
                    id={inputId}
                    value={String(value ?? '')}
                    onChange={(event) => setValues((current) => ({ ...current, [spec.key]: event.target.value }))}
                  >
                    {(spec.enumValues ?? []).map((option) => (
                      <option key={option} value={option}>
                        {option}
                      </option>
                    ))}
                  </select>
                ) : spec.type === 'integer' || spec.type === 'float' ? (
                  <input
                    id={inputId}
                    type="number"
                    step={spec.type === 'integer' ? 1 : 'any'}
                    min={spec.min ?? undefined}
                    max={spec.max ?? undefined}
                    value={value === null || value === undefined ? '' : String(value)}
                    onChange={(event) => {
                      const raw = event.target.value;
                      const parsed = raw === '' ? '' : Number(raw);
                      setValues((current) => ({ ...current, [spec.key]: parsed }));
                    }}
                  />
                ) : (
                  <input
                    id={inputId}
                    type="text"
                    value={String(value ?? '')}
                    onChange={(event) => setValues((current) => ({ ...current, [spec.key]: event.target.value }))}
                  />
                )}
                {spec.description ? <span className="param-hint">{spec.description}</span> : null}
              </label>
            );
          })}
        </div>
      ) : null}

      {node?.opId === 'indusmind.image-load' ? (
        <section className="panel-section">
          <h4>图像来源</h4>
          <div className="source-current" data-testid="source-current">
            {sourceOverride ?? '配方默认目录'}
          </div>
          <div className="panel-actions">
            <button type="button" onClick={() => setBrowsing(true)}>
              选择图像目录
            </button>
          </div>
        </section>
      ) : null}

      <div className="panel-actions is-sticky">
        <button type="button" className="is-primary" onClick={() => void save('none')} disabled={busy || dirtyKeys.length === 0}>
          应用参数
        </button>
        <select
          value={rerunScope}
          onChange={(event) => setRerunScope(event.target.value as ParamScope)}
          disabled={busy}
          data-testid="param-rerun-scope"
          aria-label="重跑范围"
        >
          {RERUN_SCOPES.map((item) => (
            <option key={item.value} value={item.value}>
              重跑：{item.label}
            </option>
          ))}
        </select>
        <button type="button" onClick={() => void save(rerunScope)} disabled={busy || dirtyKeys.length === 0} data-testid="param-apply-rerun">
          应用并重跑
        </button>
        <button type="button" onClick={() => void reset()} disabled={busy}>
          重置
        </button>
      </div>

      {node ? (
        <section className="panel-section">
          <h4>端口契约</h4>
          {DIRECTIONS.map((direction) => {
            const ports = direction === 'inputs' ? node.inputPorts : direction === 'outputs' ? node.outputPorts : node.intermediatePorts;
            return (
              <div key={direction} className="port-group" data-testid={`ports-${direction}`}>
                <div className="port-group-title">{DIRECTION_LABELS[direction]}（{ports.length}）</div>
                {ports.length === 0 ? <div className="muted">无</div> : null}
                {ports.map((port) => (
                  <div key={port.id} className="port-row">
                    <span className="port-name">{port.label || port.id}</span>
                    <span className="port-type">{port.valueType}</span>
                    <button type="button" className="port-add" onClick={() => onAddPortToBoard(node.id, direction, port)}>
                      + 加到看板
                    </button>
                    <button type="button" className="port-edit" onClick={() => onEditPortOnCanvas(node.id, direction, port)}>
                      在画布编辑
                    </button>
                  </div>
                ))}
              </div>
            );
          })}
        </section>
      ) : null}

      {browsing && nodeId ? (
        <AssetBrowserModal
          nodeId={nodeId}
          currentPath={sourceOverride}
          onClose={() => setBrowsing(false)}
          onSelected={(path) => {
            setSourceOverride(path);
            onChanged();
          }}
        />
      ) : null}
    </div>
  );
}
