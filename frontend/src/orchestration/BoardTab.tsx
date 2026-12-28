import { useMemo, useState, useSyncExternalStore } from 'react';
import { A2uiSurface } from '@a2ui/react';
import type { BoardDocument, GridLayout } from '../api/types';
import type { BoardSurface } from '../a2ui/boardSurface';
import { BoardEditContext, BoardSurfaceContext, type BoardEditApi } from '../a2ui/context';
import { cardsOf } from './boardModel';

export interface BoardTabProps {
  surface: BoardSurface;
  draft: BoardDocument | null;
  busy: boolean;
  onCommitLayout: (cardId: string, layout: GridLayout) => void;
  onOpenEditor: (cardId: string) => void;
  onJumpToNode: (cardId: string) => void;
  onRemoveCard: (cardId: string) => void;
  onTidy: () => void;
  onReset: () => void;
}

/** 可视化看板页签：官方 surface 渲染 + 编辑态拖拽/缩放。 */
export function BoardTab({
  surface,
  draft,
  busy,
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
        <span className="muted">{cards} 张卡片 · 12 列网格</span>
      </div>

      <div className="board-scroll" data-testid="board-scroll">
        {model ? (
          <BoardEditContext.Provider value={editApi}>
            <BoardSurfaceContext.Provider value={surface}>
              <A2uiSurface surface={model} />
            </BoardSurfaceContext.Provider>
          </BoardEditContext.Provider>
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
