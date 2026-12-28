import { useMemo, useState } from 'react';
import type { BoardComponent, Manifest, ManifestNode } from '../api/types';
import {
  DIRECTION_LABELS,
  applyBinding,
  componentAcceptsValueType,
  componentForValueType,
  firstBindingPath,
  portPath,
  portRefOfCard,
  portsOf,
  rebindCard,
  usesTitleProp,
  type PortDirection,
} from './boardModel';

export interface CardEditorModalProps {
  card: BoardComponent;
  manifest: Manifest;
  onClose: () => void;
  /** 返回 true 表示已保存并生效，弹窗据此关闭。 */
  onSave: (next: BoardComponent) => Promise<boolean>;
}

const DIRECTIONS: PortDirection[] = ['inputs', 'outputs', 'intermediates'];

function flowOfNode(manifest: Manifest, nodeId: string | null): string {
  if (!nodeId) return manifest.flows[0]?.id ?? '';
  return manifest.flows.find((flow) => flow.nodes.some((node) => node.id === nodeId))?.id ?? manifest.flows[0]?.id ?? '';
}

export function CardEditorModal({ card, manifest, onClose, onSave }: CardEditorModalProps) {
  const reference = useMemo(() => portRefOfCard(card), [card]);
  const currentPath = useMemo(() => firstBindingPath(card), [card]);
  const titleProp = usesTitleProp(card.component);
  const rawTitle = titleProp ? card.title : card.label;
  const initialTitle = typeof rawTitle === 'string' ? rawTitle : '';
  const [title, setTitle] = useState(initialTitle);
  const [flowId, setFlowId] = useState(() => flowOfNode(manifest, reference?.nodeId ?? null));
  const [nodeId, setNodeId] = useState(reference?.nodeId ?? manifest.flows[0]?.nodes[0]?.id ?? '');
  const [direction, setDirection] = useState<PortDirection>(reference?.direction ?? 'outputs');
  const [portId, setPortId] = useState(reference?.portId ?? '');
  const [touched, setTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const flow = manifest.flows.find((item) => item.id === flowId) ?? null;
  const node: ManifestNode | null = flow?.nodes.find((item) => item.id === nodeId) ?? null;
  const ports = node ? portsOf(node, direction) : [];
  const port = ports.find((item) => item.id === portId) ?? null;
  const bindable = card.component !== 'ActionButton';
  // 绑定不在节点端口上（全局变量 / 队列 / 趋势）时，用户没动过下拉框就保持原绑定。
  const keepBinding = bindable && reference === null && !touched;
  const willSwitch = bindable && !keepBinding && port !== null && !componentAcceptsValueType(card.component, port.valueType);
  const switchTarget = port ? componentForValueType(port.valueType) : null;

  const selectFlow = (nextFlowId: string) => {
    setTouched(true);
    setFlowId(nextFlowId);
    const nextFlow = manifest.flows.find((item) => item.id === nextFlowId);
    const nextNode = nextFlow?.nodes[0] ?? null;
    setNodeId(nextNode?.id ?? '');
    setPortId(nextNode ? portsOf(nextNode, direction)[0]?.id ?? '' : '');
  };

  const selectNode = (nextNodeId: string) => {
    setTouched(true);
    setNodeId(nextNodeId);
    const nextNode = flow?.nodes.find((item) => item.id === nextNodeId) ?? null;
    setPortId(nextNode ? portsOf(nextNode, direction)[0]?.id ?? '' : '');
  };

  const selectDirection = (nextDirection: PortDirection) => {
    setTouched(true);
    setDirection(nextDirection);
    setPortId(node ? portsOf(node, nextDirection)[0]?.id ?? '' : '');
  };

  const submit = async () => {
    setError(null);
    const finalTitle = title.trim() || card.id;
    let next: BoardComponent = { ...card };
    if (bindable && !keepBinding) {
      if (!node || !port) {
        setError('请先选择要绑定的节点与端口');
        return;
      }
      if (componentAcceptsValueType(card.component, port.valueType)) {
        next = applyBinding(next, portPath(node.id, direction, port.id), node.id);
        if (title !== initialTitle) {
          next = usesTitleProp(next.component) ? { ...next, title: finalTitle } : { ...next, label: finalTitle };
        }
      } else {
        const rebuilt = rebindCard(card, finalTitle, node, direction, port);
        if (!rebuilt) {
          setError(`${card.component} 卡片不能绑定 ${port.valueType} 端口，请换一张卡片`);
          return;
        }
        next = rebuilt;
      }
    } else if (title !== initialTitle) {
      next = usesTitleProp(next.component) ? { ...next, title: finalTitle } : { ...next, label: finalTitle };
    }
    setBusy(true);
    const ok = await onSave(next);
    setBusy(false);
    if (ok) onClose();
    else setError('保存未通过看板校验，请检查绑定后重试');
  };

  return (
    <div className="modal-backdrop" role="dialog" aria-label="编辑卡片">
      <div className="modal" data-testid="card-editor">
        <header className="modal-head">
          <h3>编辑卡片</h3>
          <button type="button" className="modal-close" onClick={onClose}>
            关闭
          </button>
        </header>

        <div className="modal-body">
          <label className="field">
            <span>标题</span>
            <input
              type="text"
              value={title}
              placeholder={typeof rawTitle === 'string' ? card.id : '当前标题来自数据绑定'}
              onChange={(event) => setTitle(event.target.value)}
              data-testid="card-title-input"
            />
          </label>

          {bindable ? (
            <>
              <div className="field-note">数据绑定</div>
              <label className="field">
                <span>流程</span>
                <select value={flowId} onChange={(event) => selectFlow(event.target.value)} data-testid="card-flow-select">
                  {manifest.flows.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name || item.id}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span>节点</span>
                <select value={nodeId} onChange={(event) => selectNode(event.target.value)} data-testid="card-node-select">
                  {(flow?.nodes ?? []).map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.displayName || item.id}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span>方向</span>
                <select
                  value={direction}
                  onChange={(event) => selectDirection(event.target.value as PortDirection)}
                  data-testid="card-direction-select"
                >
                  {DIRECTIONS.map((item) => (
                    <option key={item} value={item}>
                      {DIRECTION_LABELS[item]}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span>端口</span>
                <select
                  value={portId}
                  onChange={(event) => {
                    setTouched(true);
                    setPortId(event.target.value);
                  }}
                  data-testid="card-port-select"
                >
                  {ports.length === 0 ? <option value="">该方向没有端口</option> : null}
                  {ports.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.label || item.id}（{item.valueType}）
                    </option>
                  ))}
                </select>
              </label>
              <div className="field-note" data-testid="card-binding-path">
                {keepBinding ? currentPath ?? '未选择端口' : node && portId ? portPath(node.id, direction, portId) : '未选择端口'}
              </div>
              {keepBinding ? (
                <div className="field-note is-warn" data-testid="card-keep-binding">
                  当前绑定不在节点端口上，不改动上方选择时保存会保留原绑定。
                </div>
              ) : null}
              {willSwitch && switchTarget ? (
                <div className="field-note is-warn" data-testid="card-switch-hint">
                  端口类型为 {port?.valueType}，保存时会自动把卡片换成 {switchTarget}。
                </div>
              ) : null}
            </>
          ) : (
            <div className="field-note">动作按钮不绑定数据，只执行动作。</div>
          )}

          {error ? (
            <div className="field-error" data-testid="card-editor-error" role="alert">
              {error}
            </div>
          ) : null}
        </div>

        <footer className="modal-foot">
          <button type="button" onClick={onClose} disabled={busy}>
            取消
          </button>
          <button type="button" className="is-primary" onClick={() => void submit()} disabled={busy} data-testid="card-save">
            保存
          </button>
        </footer>
      </div>
    </div>
  );
}
