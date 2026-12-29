import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../App';
import { clientId } from '../api/clientId';
import type { A2uiMessage, BoardComponent, BoardDocument, LiveModel } from '../api/types';
import { CATALOG_ID } from '../a2ui/catalog';
import { ToastProvider } from '../ui/toast';
import { OrchestrationPage } from './OrchestrationPage';

const schemesCurrent = vi.fn();
const manifest = vi.fn();
const operators = vi.fn();
const state = vi.fn();
const board = vi.fn();
const boardMessages = vi.fn();
const commStatus = vi.fn();
const saveDraft = vi.fn();
const publish = vi.fn();
const aiBoard = vi.fn();

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      schemesCurrent: () => schemesCurrent(),
      manifest: () => manifest(),
      nodeParams: async (nodeId: string) => ({ nodeId, schema: [], overrides: {}, recipeParams: {} }),
      operators: () => operators(),
      state: () => state(),
      board: () => board(),
      boardMessages: () => boardMessages(),
      commStatus: () => commStatus(),
      saveDraft: (...args: unknown[]) => saveDraft(...args),
      publish: (...args: unknown[]) => publish(...args),
      aiBoard: (...args: unknown[]) => aiBoard(...args),
    },
  };
});

let onEvent: ((event: Record<string, unknown>) => void) | null = null;

vi.mock('../realtime/useRealtime', () => ({
  useRealtime: (options: { onEvent?: (event: Record<string, unknown>) => void }) => {
    onEvent = options.onEvent ?? null;
    return { status: 'open', lastSeq: 0, refresh: () => {} };
  },
}));

const LIVE: LiveModel = { globals: { ProductTotal: 12 }, nodes: {} };

const BASE: BoardComponent[] = [
  { id: 'root', component: 'BoardGrid', columns: 12, rowHeight: 96, children: ['kpi_total'] },
  {
    id: 'kpi_total',
    component: 'KpiValue',
    label: '产品总数',
    value: { '@path': '/live/globals/ProductTotal' },
    layout: { x: 0, y: 0, w: 6, h: 2 },
  },
];

const WITH_PROBE: BoardComponent[] = [
  { id: 'root', component: 'BoardGrid', columns: 12, rowHeight: 96, children: ['kpi_total', 'probe'] },
  BASE[1],
  {
    id: 'probe',
    component: 'TextValue',
    label: '探针',
    text: { '@path': '/live/nodes/n1/meta/status' },
    layout: { x: 6, y: 0, w: 6, h: 2 },
  },
];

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

function messages(components: BoardComponent[]): A2uiMessage[] {
  return [
    { version: '1.0', createSurface: { surfaceId: 'board', catalogId: CATALOG_ID, components } },
    { version: '1.0', updateDataModel: { surfaceId: 'board', path: '/live', value: LIVE } },
  ];
}

function renderPage(rightTab: 'params' | 'ai' = 'params') {
  render(
    <ToastProvider>
      <OrchestrationPage
        rightTab={rightTab}
        onRightTabChange={vi.fn()}
        selectedNodeId={null}
        onSelectedNodeChange={vi.fn()}
        onEnterProduction={vi.fn()}
      />
    </ToastProvider>,
  );
}

function card(id: string): HTMLElement | null {
  return document.querySelector(`[data-card-id="${id}"]`);
}

beforeEach(() => {
  onEvent = null;
  schemesCurrent.mockResolvedValue({ schemeId: 's1', name: '示例配方', loaded: true, flows: 4, nodes: 51 });
  manifest.mockResolvedValue({
    schemaVersion: '1',
    projectId: 'p1',
    sourceName: '示例配方',
    sizeBytes: 1,
    flows: [],
    queues: [],
    globals: [],
    devices: [],
    receiveEvents: [],
    sendEvents: [],
    triggers: [],
    diagnostics: [],
  });
  operators.mockResolvedValue({ operators: [], count: 0 });
  state.mockResolvedValue({ live: LIVE });
  board.mockResolvedValue({ draft: boardDoc(BASE), published: null, updatedAt: 0, versions: [] });
  boardMessages.mockResolvedValue({ messages: messages(BASE) });
  commStatus.mockResolvedValue({ tcp: {}, queues: [] });
  saveDraft.mockReset();
  publish.mockReset();
  aiBoard.mockReset();
  saveDraft.mockResolvedValue({ board: boardDoc(BASE), validation: { ok: true, errors: [], warnings: [] }, revision: 1 });
  publish.mockResolvedValue({ version: 3, board: boardDoc(BASE), validation: { ok: true, errors: [], warnings: [] } });
});

describe('编排入口与节点联动', () => {
  it('默认显示可视化看板，并在看板工具栏保留队列与通信入口', async () => {
    render(<App />);
    await waitFor(() => expect(card('kpi_total')).not.toBeNull());

    expect(screen.queryByTestId('tab-topology')).not.toBeInTheDocument();
    expect(screen.queryByText('流程拓扑预览')).not.toBeInTheDocument();
    const openComm = screen.getByTestId('open-comm');
    expect(openComm.closest('.board-toolbar')).not.toBeNull();
    await act(async () => {
      fireEvent.click(openComm);
    });
    expect(screen.getByTestId('comm-drawer')).toBeInTheDocument();
  });

  it('从 AI 编排点击卡片 ⚙ 后选中绑定节点并加载参数', async () => {
    const node = {
      id: 'n1', displayName: '探针节点', supported: true,
      inputPorts: [], outputPorts: [], intermediatePorts: [],
    };
    manifest.mockResolvedValue({ flows: [{ id: 'flow', name: '检测', nodes: [node] }] });
    board.mockResolvedValue({ draft: boardDoc(WITH_PROBE), published: null, updatedAt: 0, versions: [] });
    boardMessages.mockResolvedValue({ messages: messages(WITH_PROBE) });
    render(<App />);
    await waitFor(() => expect(card('probe')).not.toBeNull());
    fireEvent.click(screen.getByTestId('side-tab-ai'));
    expect(screen.queryByTestId('param-node-select')).toBeNull();
    fireEvent.click(card('probe')!.querySelector('[aria-label="节点参数"]')!);
    expect(await screen.findByTestId('param-form')).toBeInTheDocument();
    expect(screen.getByTestId('side-tab-params')).toHaveClass('is-active');
    expect(screen.getByTestId('param-node-select')).toHaveValue('n1');
  });
});

describe('OrchestrationPage 草稿同步', () => {
  it('外部来源改草稿后经 WS 事件同步出新的卡片', async () => {
    renderPage();
    await waitFor(() => expect(card('kpi_total')).not.toBeNull());

    board.mockResolvedValue({ draft: boardDoc(WITH_PROBE), published: null, updatedAt: 0, versions: [] });
    await act(async () => {
      onEvent?.({ type: 'board.draft.updated', origin: null });
    });

    await waitFor(() => expect(card('probe')).not.toBeNull());
  });

  it('本标签页自己写入的回声不重拉草稿', async () => {
    renderPage();
    await waitFor(() => expect(card('kpi_total')).not.toBeNull());
    board.mockClear();

    board.mockResolvedValue({ draft: boardDoc(WITH_PROBE), published: null, updatedAt: 0, versions: [] });
    await act(async () => {
      onEvent?.({ type: 'board.draft.updated', origin: clientId() });
    });

    expect(board).not.toHaveBeenCalled();
    expect(card('probe')).toBeNull();
  });
});

describe('OrchestrationPage 一键发布', () => {
  it('未决拖拽必须先落盘再发布：saveDraft 先于 publish 且带最新坐标', async () => {
    renderPage();
    await waitFor(() => expect(card('kpi_total')).not.toBeNull());

    const head = card('kpi_total')?.querySelector('.card-head') as HTMLElement;
    act(() => {
      head.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, button: 0, clientX: 10, clientY: 10 }));
    });
    act(() => {
      window.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: 400, clientY: 300 }));
    });
    act(() => {
      window.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }));
    });

    // 拖拽已乐观更新到画布，但去抖保存还没触发；此刻立刻点发布。
    const committed = card('kpi_total') as HTMLElement;
    const column = Number(committed.style.gridColumn.split('/')[0].trim()) - 1;
    const row = Number(committed.style.gridRow.split('/')[0].trim()) - 1;
    expect({ x: column, y: row }).not.toEqual({ x: 0, y: 0 });

    await act(async () => {
      fireEvent.click(screen.getByTestId('publish-button'));
    });

    expect(saveDraft).toHaveBeenCalledTimes(1);
    expect(publish).toHaveBeenCalledTimes(1);
    expect(saveDraft.mock.invocationCallOrder[0]).toBeLessThan(publish.mock.invocationCallOrder[0]);
    const saved = saveDraft.mock.calls[0][0] as BoardDocument;
    expect(saved.components.find((item) => item.id === 'kpi_total')?.layout).toEqual({
      x: column,
      y: row,
      w: 6,
      h: 2,
    });
  });

  it('发布前落盘失败时中止发布，绝不发布旧草稿', async () => {
    renderPage();
    await waitFor(() => expect(card('kpi_total')).not.toBeNull());

    const head = card('kpi_total')?.querySelector('.card-head') as HTMLElement;
    act(() => {
      head.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, button: 0, clientX: 10, clientY: 10 }));
    });
    act(() => {
      window.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: 400, clientY: 300 }));
    });
    act(() => {
      window.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }));
    });

    saveDraft.mockRejectedValueOnce(new Error('boom'));
    await act(async () => {
      fireEvent.click(screen.getByTestId('publish-button'));
    });

    expect(saveDraft).toHaveBeenCalledTimes(1);
    expect(publish).not.toHaveBeenCalled();
  });
});

describe('OrchestrationPage AI 编排结果整份替换画布', () => {
  it('AI 返回删掉卡片的看板后，被删卡片从画布上真正消失，未提及卡片原样保留', async () => {
    board.mockResolvedValue({ draft: boardDoc(WITH_PROBE), published: null, updatedAt: 0, versions: [] });
    boardMessages.mockResolvedValue({ messages: messages(WITH_PROBE) });
    aiBoard.mockResolvedValue({
      board: boardDoc(BASE),
      validation: { ok: true, errors: [], warnings: [] },
      attempts: 1,
      llm: null,
      source: 'rule',
      reply: '已删除探针卡片。',
      appliedCount: 1,
    });

    renderPage('ai');
    await waitFor(() => expect(card('probe')).not.toBeNull());

    await act(async () => {
      fireEvent.change(document.querySelector('.ai-composer textarea') as HTMLTextAreaElement, {
        target: { value: '删掉探针' },
      });
      fireEvent.click(document.querySelector('.ai-composer button.is-primary') as HTMLElement);
    });

    await waitFor(() => expect(screen.getByTestId('ai-receipt')).toBeInTheDocument());
    await waitFor(() => expect(card('probe')).toBeNull());
    expect(card('kpi_total')).not.toBeNull();
    expect(screen.getByText(/已删除探针卡片/)).toBeInTheDocument();
  });

  it('AI 回复「看板未变化」时不重拉也不重建画布', async () => {
    board.mockResolvedValue({ draft: boardDoc(BASE), published: null, updatedAt: 0, versions: [] });
    aiBoard.mockResolvedValue({
      board: boardDoc(BASE),
      validation: { ok: true, errors: [], warnings: [] },
      attempts: 1,
      llm: null,
      source: 'llm',
      reply: '你好，我可以帮你增删改看板卡片。',
      appliedCount: 0,
      unchanged: true,
    });

    renderPage('ai');
    await waitFor(() => expect(card('kpi_total')).not.toBeNull());
    saveDraft.mockClear();

    await act(async () => {
      fireEvent.change(document.querySelector('.ai-composer textarea') as HTMLTextAreaElement, {
        target: { value: '你好，你能做什么' },
      });
      fireEvent.click(document.querySelector('.ai-composer button.is-primary') as HTMLElement);
    });

    await waitFor(() => expect(screen.getByTestId('ai-receipt')).toBeInTheDocument());
    expect(saveDraft).not.toHaveBeenCalled();
    expect(card('kpi_total')).not.toBeNull();
  });
});
