/** 组件树内部的上下文：当前组件 id、编辑态能力、网格度量。 */

import { createContext, useContext } from 'react';
import type { BoardSurface } from './boardSurface';
import type { GridLayout } from '../api/types';

/** 官方 node.view 不把 componentId 传给渲染函数，这里用包装视图补上。 */
export const ComponentIdContext = createContext<string>('');

export function useComponentId(): string {
  return useContext(ComponentIdContext);
}

/** 当前看板 surface：卡片外壳靠它查绑定节点与「未支持算子」提示。 */
export const BoardSurfaceContext = createContext<BoardSurface | null>(null);

export function useBoardSurface(): BoardSurface | null {
  return useContext(BoardSurfaceContext);
}

export type DragMode = 'move' | 'resize';

export interface BoardEditApi {
  editMode: boolean;
  /** 缩放预览中的布局；移动不改卡片位置，落点由 placeholder 表达。 */
  layoutOf(id: string): GridLayout | null;
  placeholder: { id: string; layout: GridLayout } | null;
  previewLayout(id: string, layout: GridLayout | null, mode: DragMode): void;
  commitLayout(id: string, layout: GridLayout): void;
  openEditor(id: string): void;
  jumpToNodeOfCard(id: string): void;
  removeCard(id: string): void;
}

export const BoardEditContext = createContext<BoardEditApi | null>(null);

export function useBoardEdit(): BoardEditApi | null {
  return useContext(BoardEditContext);
}

/** 行高覆盖：编排页传 null（用组件属性），生产页按可用高度算出行高。 */
export const BoardRowHeightContext = createContext<number | null>(null);

export interface BoardMetrics {
  columns: number;
  rowHeight: number;
  colWidth: number;
  gap: number;
}

export const BoardMetricsContext = createContext<BoardMetrics>({
  columns: 12,
  rowHeight: 96,
  colWidth: 120,
  gap: 10,
});

export function useBoardMetrics(): BoardMetrics {
  return useContext(BoardMetricsContext);
}
