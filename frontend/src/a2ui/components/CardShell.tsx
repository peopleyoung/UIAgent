import { useEffect, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent, type ReactNode } from 'react';
import type { GridLayout } from '../../api/types';
import type { NodeAlert } from '../boardSurface';
import { useBoardEdit, useBoardMetrics, useBoardSurface, useComponentId, type BoardEditApi } from '../context';

export interface CardShellProps {
  title: string;
  subtitle?: string;
  layout?: GridLayout;
  className?: string;
  children: ReactNode;
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

/** 卡片外壳：网格定位 + 编辑态工具（✎ / ⚙ / ✕ / 拖拽 / 缩放）。生产模式下没有任何编辑 chrome。 */
export function CardShell({ title, subtitle, layout, className, children }: CardShellProps) {
  const id = useComponentId();
  const edit = useBoardEdit();
  const metrics = useBoardMetrics();
  const surface = useBoardSurface();
  const editMode = edit?.editMode === true;
  const preview = edit ? edit.layoutOf(id) : null;
  const dragging = Boolean(preview) || edit?.placeholder?.id === id;
  const effective = preview ?? layout;
  const [badge, setBadge] = useState<string | null>(null);
  const [alert, setAlert] = useState<NodeAlert | null>(null);

  const editRef = useRef<BoardEditApi | null>(edit);
  editRef.current = edit;
  const metricsRef = useRef(metrics);
  metricsRef.current = metrics;

  useEffect(() => {
    if (!surface) {
      setAlert(null);
      return;
    }
    const read = () => {
      const nodeId = surface.cardNodeId(id);
      setAlert(nodeId ? surface.nodeAlert(nodeId) : null);
    };
    read();
    return surface.subscribe(read);
  }, [surface, id]);

  const begin = (mode: 'move' | 'resize') => (event: ReactPointerEvent<HTMLElement>) => {
    const api = editRef.current;
    if (!api?.editMode || !effective || event.button !== 0) return;
    if ((event.target as HTMLElement).closest('.card-tools')) return;
    event.preventDefault();
    const origin = effective;
    const startX = event.clientX;
    const startY = event.clientY;
    // 每次按下读取最新网格，单次拖动始终以起点的行高换算总位移，避免预览压缩反复改变落点。
    const { columns, colWidth, rowHeight, gap } = metricsRef.current;
    let active = false;
    let current: GridLayout | null = null;

    const move = (pointer: PointerEvent) => {
      const dx = pointer.clientX - startX;
      const dy = pointer.clientY - startY;
      if (!active && Math.abs(dx) + Math.abs(dy) < 4) return;
      active = true;
      const dCols = Math.round(dx / (colWidth + gap));
      const dRows = Math.round(dy / (rowHeight + gap));
      current =
        mode === 'move'
          ? {
              ...origin,
              x: clamp(origin.x + dCols, 0, Math.max(0, columns - origin.w)),
              y: Math.max(0, origin.y + dRows),
            }
          : {
              ...origin,
              w: clamp(origin.w + dCols, 1, Math.max(1, columns - origin.x)),
              h: clamp(origin.h + dRows, 1, 24),
            };
      api.previewLayout(id, current, mode);
      setBadge(mode === 'move' ? `列 ${current.x}, 行 ${current.y}` : `列 ${current.x}, 行 ${current.y} · ${current.w}×${current.h}`);
    };

    const end = () => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', end);
      window.removeEventListener('pointercancel', end);
      setBadge(null);
      if (active && current) api.commitLayout(id, current);
      else api.previewLayout(id, null, mode);
    };

    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', end);
    window.addEventListener('pointercancel', end);
  };

  const style: CSSProperties = effective
    ? { gridColumn: `${effective.x + 1} / span ${effective.w}`, gridRow: `${effective.y + 1} / span ${effective.h}` }
    : {};

  return (
    <section
      className={`card ${className ?? ''}${editMode ? ' is-editable' : ''}${dragging ? ' is-dragging' : ''}${alert ? ' is-unsupported' : ''}`}
      style={style}
      data-card-id={id}
    >
      <header className="card-head" onPointerDown={begin('move')}>
        <div className="card-titles">
          <span className="card-title">{title || id}</span>
          {subtitle ? <span className="card-sub">{subtitle}</span> : null}
        </div>
        {editMode ? (
          <span className="card-tools">
            <button type="button" className="card-tool" title="编辑卡片" aria-label="编辑卡片" onClick={() => edit?.openEditor(id)}>
              ✎
            </button>
            <button
              type="button"
              className="card-tool"
              title="节点参数"
              aria-label="节点参数"
              onClick={() => edit?.jumpToNodeOfCard(id)}
            >
              ⚙
            </button>
            <button
              type="button"
              className="card-tool"
              title="移除卡片"
              aria-label="移除卡片"
              data-testid="card-remove"
              onClick={() => edit?.removeCard(id)}
            >
              ✕
            </button>
          </span>
        ) : null}
      </header>
      <div className="card-body">
        {alert ? (
          <div className="card-alert" data-testid="card-unsupported" role="status">
            未支持算子：{alert.opId || '未注册算子'}
            <span className="card-alert-code">{alert.errorCode}</span>
          </div>
        ) : null}
        {children}
      </div>
      {editMode ? <span className="card-resize" onPointerDown={begin('resize')} aria-hidden="true" /> : null}
      {badge ? <span className="card-badge">{badge}</span> : null}
    </section>
  );
}
