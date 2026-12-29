import { useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { A2uiSurface } from '@a2ui/react';
import type { BoardDocument, GridLayout } from '../api/types';
import type { BoardSurface } from '../a2ui/boardSurface';
import { BoardEditContext, BoardRowHeightContext, BoardSurfaceContext, type BoardEditApi } from '../a2ui/context';
import { boardRows, cardsOf } from './boardModel';

const GAP = 10;
const MIN_ROW_HEIGHT = 16;
const MAX_ROW_HEIGHT = 96;

export interface BoardTabProps {
  surface: BoardSurface;
  draft: BoardDocument | null;
  busy: boolean;
  operatorCount: number;
  onOpenComm: () => void;
  onCommitLayout: (cardId: string, layout: GridLayout) => void;
  onOpenEditor: (cardId: string) => void;
  onJumpToNode: (cardId: string) => void;
  onRemoveCard: (cardId: string) => void;
  onTidy: () => void;
  onReset: () => void;
}

/** 可视化看板：官方 surface 渲染 + 编辑态拖拽/缩放。 */
export function BoardTab({
  surface,
  draft,
  busy,
  operatorCount,
  onOpenComm,
  onCommitLayout,
  onOpenEditor,
  onJumpToNode,
  onRemoveCard,
  onTidy,
  onReset,
}: BoardTabProps) {
  const model = useSyncExternalStore(surface.subscribe, surface.getSnapshot);
  const [previews, setPreviews] = useState<Record<string, GridLayout>>({});
  const [placeholder, setPlaceholder] = useState<{ id: string; layout: GridLayout } | null>(null);
  const boardRef = useRef<HTMLDivElement | null>(null);
  const [boardHeight, setBoardHeight] = useState<number | null>(null);

  useLayoutEffect(() => {
    const node = boardRef.current;
    if (!node) return;
    const style = getComputedStyle(node);
    const padding = (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0);
    if (node.clientHeight > padding) setBoardHeight(node.clientHeight - padding);
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(([entry]) => {
      // contentRect 已剔除画布的上下内边距。
      if (entry.contentRect.height > 0) setBoardHeight(entry.contentRect.height);
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  // 移动期间原卡仍在原位。预览只扩展网格，松手后再按新草稿收缩。
  const draftRows = useMemo(() => boardRows(draft?.components ?? []), [draft]);
  const rows = Math.max(
    1,
    draftRows,
    placeholder ? placeholder.layout.y + placeholder.layout.h : 0,
    ...Object.values(previews).map(({ y, h }) => y + h),
  );
  const available = (boardHeight ?? 0) - GAP * (rows - 1);
  const rowHeight = boardHeight === null
    ? MAX_ROW_HEIGHT
    : Math.max(MIN_ROW_HEIGHT, Math.min(MAX_ROW_HEIGHT, Math.floor(available / rows)));

  const editApi = useMemo<BoardEditApi>(
    () => ({
      editMode: true,
      layoutOf: (id) => previews[id] ?? null,
      placeholder,
      previewLayout: (id, layout, mode) => {
        if (mode === 'move') {
          setPlaceholder(layout ? { id, layout } : null);
          return;
        }
        setPreviews((current) => {
          const next = { ...current };
          if (layout) next[id] = layout;
          else delete next[id];
          return next;
        });
      },
      commitLayout: (id, layout) => {
        setPlaceholder(null);
        setPreviews((current) => {
          if (!(id in current)) return current;
          const next = { ...current };
          delete next[id];
          return next;
        });
        onCommitLayout(id, layout);
      },
      openEditor: onOpenEditor,
      jumpToNodeOfCard: onJumpToNode,
      removeCard: onRemoveCard,
    }),
    [previews, placeholder, onCommitLayout, onOpenEditor, onJumpToNode, onRemoveCard],
  );

  const cards = draft ? cardsOf(draft.components).length : 0;

  return (
    <div className="board-tab">
      <div className="board-toolbar">
        <button type="button" onClick={onTidy} disabled={busy || cards === 0} data-testid="board-tidy">
          自动整理
        </button>
        <button type="button" onClick={onReset} disabled={busy} data-testid="board-reset">
          重置画布
        </button>
        <span className="muted">{cards} 张卡片 · 12 列网格 · 已注册 {operatorCount} 个算子</span>
        <button type="button" onClick={onOpenComm} data-testid="open-comm">
          队列与通信
        </button>
      </div>

      <div className="board-scroll" data-testid="board-scroll" ref={boardRef}>
        {model ? (
          <BoardRowHeightContext.Provider value={rowHeight}>
            <BoardEditContext.Provider value={editApi}>
              <BoardSurfaceContext.Provider value={surface}>
                <A2uiSurface surface={model} />
              </BoardSurfaceContext.Provider>
            </BoardEditContext.Provider>
          </BoardRowHeightContext.Provider>
        ) : (
          <div className="muted">正在载入看板…</div>
        )}
        {model && cards === 0 ? (
          <div className="board-empty">画布为空：用右侧端口契约的「+ 加到看板」或 AI 编排添加卡片。</div>
        ) : null}
      </div>
    </div>
  );
}
