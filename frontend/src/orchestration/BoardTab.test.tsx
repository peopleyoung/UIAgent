import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { A2uiMessage, BoardComponent, BoardDocument, LiveModel } from '../api/types';
import { CATALOG_ID } from '../a2ui/catalog';
import { BoardSurface } from '../a2ui/boardSurface';
import { BoardTab } from './BoardTab';

const COMPONENTS: BoardComponent[] = [
  { id: 'root', component: 'BoardGrid', columns: 12, rowHeight: 96, children: ['kpi_total', 'img_1'] },
  {
    id: 'kpi_total',
    component: 'KpiValue',
    label: '产品总数',
    value: { '@path': '/live/globals/ProductTotal' },
    layout: { x: 0, y: 0, w: 6, h: 2 },
  },
  {
    id: 'img_1',
    component: 'VisionImage',
    title: '检测图',
    imageId: { '@path': '/live/nodes/n1/outputs/image/imageId' },
    imageUrl: { '@path': '/live/nodes/n1/outputs/image/imageUrl' },
    layout: { x: 6, y: 0, w: 6, h: 6 },
  },
];

const LIVE: LiveModel = { globals: { ProductTotal: 12 }, nodes: { n1: { outputs: { image: { imageId: 'f1', imageUrl: '/api/v1/frames/f1' } } } } };

function messages(components: BoardComponent[]): A2uiMessage[] {
  return [
    { version: '1.0', createSurface: { surfaceId: 'board', catalogId: CATALOG_ID, components } },
    { version: '1.0', updateDataModel: { surfaceId: 'board', path: '/live', value: LIVE } },
  ];
}

function boardDoc(components: BoardComponent[]): BoardDocument {
  return {
    formatVersion: 1,
    protocolVersion: '1.0',
    catalogId: CATALOG_ID,
    surfaceId: 'board',
    title: '看板',
    note: '',
    components,
    createdAt: 0,
    updatedAt: 0,
  };
}

function setup(components: BoardComponent[] = COMPONENTS) {
  const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
  surface.load(messages(components));
  const props = {
    surface,
    draft: boardDoc(components),
    busy: false,
    operatorCount: 4,
    onOpenComm: vi.fn(),
    onCommitLayout: vi.fn(),
    onOpenEditor: vi.fn(),
    onJumpToNode: vi.fn(),
    onTidy: vi.fn(),
    onReset: vi.fn(),
    onRemoveCard: vi.fn(),
  };
  render(<BoardTab {...props} />);
  return props;
}

function card(id: string): HTMLElement {
  return document.querySelector(`[data-card-id="${id}"]`) as HTMLElement;
}

function observeBoard() {
  let notify: (height: number) => void;
  vi.stubGlobal('ResizeObserver', class {
    constructor(private readonly callback: ResizeObserverCallback) {}
    observe(target: Element) {
      if (!target.classList.contains('board-scroll')) return;
      notify = (height) => {
        this.callback([{ target, contentRect: { height: height - 20 } } as ResizeObserverEntry], this as unknown as ResizeObserver);
      };
    }
    disconnect() {}
  });
  return (height: number) => act(() => notify(height));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('BoardTab', () => {
  it('渲染官方 surface 的卡片并统计卡片数', () => {
    setup();
    expect(document.querySelector('.board-grid')).toHaveAttribute('data-row-height', '96');
    expect(screen.getByText('产品总数')).toBeInTheDocument();
    expect(screen.getByText('12')).toBeInTheDocument();
    expect(screen.getByText('2 张卡片 · 12 列网格 · 已注册 4 个算子')).toBeInTheDocument();
    expect(document.querySelectorAll('[data-card-id]').length).toBe(2);
  });

  it('空画布给出提示且自动整理不可用', () => {
    setup([{ id: 'root', component: 'BoardGrid', columns: 12, rowHeight: 96, children: [] }]);
    expect(screen.getByText(/画布为空/)).toBeInTheDocument();
    expect(screen.getByTestId('board-tidy')).toBeDisabled();
  });

  it('自动整理与重置画布回调各自的处理函数', () => {
    const props = setup();
    fireEvent.click(screen.getByTestId('board-tidy'));
    fireEvent.click(screen.getByTestId('board-reset'));
    expect(props.onTidy).toHaveBeenCalledTimes(1);
    expect(props.onReset).toHaveBeenCalledTimes(1);
  });

  it('✎ 与 ⚙ 分别触发编辑弹窗与跳转节点参数', () => {
    const props = setup();
    const tools = card('kpi_total').querySelectorAll('.card-tool');
    fireEvent.click(tools[0]);
    fireEvent.click(tools[1]);
    expect(props.onOpenEditor).toHaveBeenCalledWith('kpi_total');
    expect(props.onJumpToNode).toHaveBeenCalledWith('kpi_total');
  });

  it('✕ 把卡片 id 交给 onRemoveCard', () => {
    const props = setup();
    fireEvent.click(card('img_1').querySelector('[data-testid="card-remove"]') as HTMLElement);
    expect(props.onRemoveCard).toHaveBeenCalledTimes(1);
    expect(props.onRemoveCard).toHaveBeenCalledWith('img_1');
  });

  it('移动时卡片留在原位，占位块表达落点，松开后提交布局', () => {
    const props = setup();
    const head = card('kpi_total').querySelector('.card-head') as HTMLElement;

    act(() => {
      head.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, button: 0, clientX: 10, clientY: 10 }));
    });
    act(() => {
      window.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: 400, clientY: 300 }));
    });

    const placeholder = document.querySelector('.board-placeholder') as HTMLElement;
    expect(placeholder).not.toBeNull();
    expect(placeholder.dataset.placeholderId).toBe('kpi_total');
    expect(placeholder.style.gridColumn).toBe('4 / span 6');
    expect(placeholder.style.gridRow).toBe('4 / span 2');
    expect(card('kpi_total').style.gridColumn).toBe('1 / span 6');
    expect(card('kpi_total').className).toContain('is-dragging');
    expect(card('kpi_total').querySelector('.card-badge')?.textContent).toBe('列 3, 行 3');

    act(() => {
      window.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }));
    });

    expect(props.onCommitLayout).toHaveBeenCalledTimes(1);
    expect(props.onCommitLayout).toHaveBeenCalledWith('kpi_total', { x: 3, y: 3, w: 6, h: 2 });
    expect(document.querySelector('.board-placeholder')).toBeNull();
  });

  it('缩放时卡片实时改变尺寸，松开后提交并恢复占位', () => {
    const props = setup();
    const handle = card('kpi_total').querySelector('.card-resize') as HTMLElement;

    act(() => {
      handle.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, button: 0, clientX: 10, clientY: 10 }));
    });
    act(() => {
      window.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: 400, clientY: 300 }));
    });

    expect(card('kpi_total').style.gridColumn).toBe('1 / span 9');
    expect(card('kpi_total').style.gridRow).toBe('1 / span 5');
    expect(document.querySelector('.board-placeholder')).toBeNull();

    act(() => {
      window.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }));
    });

    expect(props.onCommitLayout).toHaveBeenCalledWith('kpi_total', { x: 0, y: 0, w: 9, h: 5 });
  });

  it('按画布可用高度计算固定行高，并将移动预览的最大行计入行高', () => {
    const resize = observeBoard();
    const props = setup();
    resize(500);
    const grid = document.querySelector('.board-grid') as HTMLElement;
    expect(grid.dataset.rowHeight).toBe('71');

    const head = card('kpi_total').querySelector('.card-head') as HTMLElement;
    act(() => {
      head.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, button: 0, clientX: 10, clientY: 10 }));
      window.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: 10, clientY: 600 }));
    });

    const placeholder = document.querySelector('.board-placeholder') as HTMLElement;
    expect(placeholder).not.toBeNull();
    expect(placeholder.style.gridRow).toBe('8 / span 2');
    expect(grid.dataset.rowHeight).toBe('44');
    // 预览压缩后，相同指针位置不能继续向下漂移。
    fireEvent(window, new MouseEvent('pointermove', { clientX: 10, clientY: 600 }));
    fireEvent.pointerUp(window);
    expect(props.onCommitLayout).toHaveBeenCalledWith('kpi_total', { x: 0, y: 7, w: 6, h: 2 });

    const handle = card('kpi_total').querySelector('.card-resize') as HTMLElement;
    act(() => {
      handle.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, button: 0, clientX: 10, clientY: 10 }));
      window.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: 10, clientY: 600 }));
    });
    expect(card('kpi_total').style.gridRow).toBe('1 / span 9');
    expect(grid.dataset.rowHeight).toBe('44');
    fireEvent.pointerUp(window);
    expect(props.onCommitLayout).toHaveBeenLastCalledWith('kpi_total', { x: 0, y: 0, w: 6, h: 9 });
  });

  it('上移最底部卡片时保留原位行数，画布尺寸改变时按上下限重新计算', () => {
    const resize = observeBoard();
    setup(COMPONENTS.map((item) => item.id === 'img_1' ? { ...item, layout: { x: 6, y: 3, w: 6, h: 6 } } : item));
    const grid = document.querySelector('.board-grid') as HTMLElement;
    resize(500);
    expect(grid.dataset.rowHeight).toBe('44');
    const head = card('img_1').querySelector('.card-head') as HTMLElement;
    fireEvent(head, new MouseEvent('pointerdown', { bubbles: true, button: 0, clientY: 180 }));
    fireEvent(window, new MouseEvent('pointermove', { clientY: 18 }));
    expect((document.querySelector('.board-placeholder') as HTMLElement).style.gridRow).toBe('1 / span 6');
    expect(grid.dataset.rowHeight).toBe('44');
    fireEvent.pointerUp(window);
    resize(200);
    expect(grid.dataset.rowHeight).toBe('16');
    resize(1000);
    expect(grid.dataset.rowHeight).toBe('96');
  });
});
