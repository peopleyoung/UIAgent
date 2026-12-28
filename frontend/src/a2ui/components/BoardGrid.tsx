import { Fragment, useContext, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactA2uiComponentProps } from '@a2ui/react';
import { asArray } from '../values';
import { BoardMetricsContext, BoardRowHeightContext, useBoardEdit } from '../context';

export interface BoardGridProps {
  columns?: number;
  rowHeight?: number;
  children?: unknown;
}

const GAP = 10;

function childIdOf(item: unknown): string {
  if (typeof item === 'string') return item;
  if (item && typeof item === 'object') {
    const node = item as { componentId?: unknown; id?: unknown };
    if (typeof node.componentId === 'string') return node.componentId;
    if (typeof node.id === 'string') return node.id;
  }
  return '';
}

/** 12 列网格容器：卡片自身用 gridColumn / gridRow 定位，容器只负责轨道与度量。 */
export function BoardGridView({ props, buildChild }: ReactA2uiComponentProps<BoardGridProps>) {
  const columns = typeof props.columns === 'number' ? props.columns : 12;
  const declaredRowHeight = typeof props.rowHeight === 'number' ? props.rowHeight : 96;
  const override = useContext(BoardRowHeightContext);
  const rowHeight = override ?? declaredRowHeight;
  const edit = useBoardEdit();
  const ref = useRef<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(0);

  useEffect(() => {
    const node = ref.current;
    if (!node) return;
    const measure = () => setWidth(node.clientWidth);
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  const colWidth = width > 0 ? Math.max(24, (width - GAP * (columns - 1)) / columns) : 120;
  const metrics = useMemo(
    () => ({ columns, rowHeight, colWidth, gap: GAP }),
    [columns, rowHeight, colWidth],
  );
  const childIds = asArray(props.children).map(childIdOf).filter((id) => id !== '');
  const placeholder = edit?.placeholder ?? null;

  return (
    <BoardMetricsContext.Provider value={metrics}>
      <div
        className="board-grid"
        ref={ref}
        data-columns={columns}
        data-row-height={rowHeight}
        style={{
          gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
          gridAutoRows: `${rowHeight}px`,
          gap: `${GAP}px`,
        }}
      >
        {childIds.map((id) => (
          <Fragment key={id}>{buildChild(id)}</Fragment>
        ))}
        {placeholder ? (
          <div
            className="board-placeholder"
            data-placeholder-id={placeholder.id}
            style={{
              gridColumn: `${placeholder.layout.x + 1} / span ${placeholder.layout.w}`,
              gridRow: `${placeholder.layout.y + 1} / span ${placeholder.layout.h}`,
            }}
          />
        ) : null}
      </div>
    </BoardMetricsContext.Provider>
  );
}
