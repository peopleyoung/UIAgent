import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../api/client';
import type { AiBoardResult, BoardDocument } from '../api/types';
import { ToastProvider } from '../ui/toast';
import { AiPanel } from './AiPanel';

const aiBoard = vi.fn();
const exportBoard = vi.fn();
const importBoard = vi.fn();

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      aiBoard: (...args: unknown[]) => aiBoard(...args),
      exportBoard: (...args: unknown[]) => exportBoard(...args),
      importBoard: (...args: unknown[]) => importBoard(...args),
    },
  };
});

const EMPTY_BOARD: BoardDocument = {
  formatVersion: 1,
  protocolVersion: '1.0',
  catalogId: 'https://uiagent.local/catalogs/vision/v1',
  surfaceId: 'board',
  title: '看板',
  note: '',
  components: [],
  createdAt: 0,
  updatedAt: 0,
};

function result(reply: string): AiBoardResult {
  return { board: EMPTY_BOARD, source: 'rule', attempts: 1, appliedCount: 1, reply, llm: { latencyMs: 12 } } as AiBoardResult;
}

function renderPanel() {
  const onUndo = vi.fn();
  render(
    <ToastProvider>
      <AiPanel
        draft={null}
        versions={[]}
        onBoardReplaced={vi.fn()}
        onUndo={onUndo}
        onRollback={vi.fn()}
        onImported={vi.fn()}
        onRefreshVersions={vi.fn()}
      />
    </ToastProvider>,
  );
  return { onUndo };
}

async function sendChip(label: string): Promise<void> {
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: label }));
  });
}

describe('AiPanel', () => {
  beforeEach(() => {
    aiBoard.mockReset();
    exportBoard.mockReset();
    importBoard.mockReset();
  });

  it('只有最新一条回执带撤销按钮，撤销走服务端撤销栈', async () => {
    aiBoard.mockResolvedValueOnce(result('已添加 KPI')).mockResolvedValueOnce(result('已删除卡片'));
    const { onUndo } = renderPanel();

    await sendChip('加一张产品总数 KPI');
    expect(screen.getAllByTestId('receipt-undo').length).toBe(1);

    await sendChip('删除第 3 张卡片');

    const receipts = screen.getAllByTestId('ai-receipt');
    expect(receipts.length).toBe(2);
    expect(screen.getAllByTestId('receipt-undo').length).toBe(1);
    expect(receipts[0].querySelector('[data-testid="receipt-undo"]')).toBeNull();
    expect(receipts[1].querySelector('[data-testid="receipt-undo"]')).not.toBeNull();

    await act(async () => {
      fireEvent.click(screen.getByTestId('receipt-undo'));
    });
    expect(onUndo).toHaveBeenCalledTimes(1);
  });

  it('大模型校验失败时给出中文原因而不是原始 JSON', async () => {
    aiBoard.mockRejectedValueOnce(
      new ApiError('BOARD_GENERATION_FAILED', '看板未通过校验', 422, { attempts: 3, lastFailure: '缺少 root 组件' }),
    );
    renderPanel();

    await sendChip('把焊接面和皇冠面的检测图并排对比');

    expect(screen.getByTestId('toast').textContent).toContain('大模型返回的看板未通过校验');
    expect(screen.getByTestId('toast').textContent).toContain('已重试 3 次');
    expect(screen.getByTestId('toast').textContent).toContain('缺少 root 组件');
  });

  it('网关失败时给出中文原因', async () => {
    aiBoard.mockRejectedValueOnce(new ApiError('AI_GATEWAY_FAILED', 'upstream timeout', 502, {}));
    renderPanel();

    await sendChip('清空画布');

    expect(screen.getByTestId('toast').textContent).toContain('大模型网关调用失败');
    expect(screen.getByTestId('toast').textContent).toContain('AI_GATEWAY_FAILED');
  });

  it('请求里带上最近几轮对话历史，且不超过 6 条', async () => {
    aiBoard.mockResolvedValue(result('已处理'));
    renderPanel();

    const chips = ['加一张产品总数 KPI', '删除第 3 张卡片', '清空画布', '把焊接面和皇冠面的检测图并排对比'];
    for (const chip of chips) await sendChip(chip);

    const first = aiBoard.mock.calls[0][0] as { history?: Array<{ role: string; content: string }> };
    expect(first.history).toEqual([]);

    const body = aiBoard.mock.calls.at(-1)?.[0] as { history?: Array<{ role: string; content: string }> };
    expect(body.history).toBeDefined();
    expect(body.history?.length).toBeGreaterThan(0);
    expect(body.history?.length).toBeLessThanOrEqual(6);
    expect(body.history?.[0]).toEqual({ role: 'user', content: '加一张产品总数 KPI' });
    expect(body.history?.every((turn) => turn.role === 'user' || turn.role === 'assistant')).toBe(true);
    expect(body.history?.every((turn) => typeof turn.content === 'string' && turn.content.length > 0)).toBe(true);
  });

  it('导出模板文件名固定为 uiagent-board.imui.json', async () => {
    exportBoard.mockResolvedValueOnce(EMPTY_BOARD);
    const anchors: HTMLAnchorElement[] = [];
    const createElement = document.createElement.bind(document);
    vi.spyOn(document, 'createElement').mockImplementation(((tag: string) => {
      const element = createElement(tag);
      if (tag === 'a') anchors.push(element as HTMLAnchorElement);
      return element;
    }) as typeof document.createElement);
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    Object.defineProperty(URL, 'createObjectURL', { value: vi.fn(() => 'blob:mock'), configurable: true });
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true });

    renderPanel();
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '导出模板' }));
    });

    expect(anchors.length).toBe(1);
    expect(anchors[0].download).toBe('uiagent-board.imui.json');
    expect(screen.getByTestId('toast').textContent).toContain('uiagent-board.imui.json');
    vi.restoreAllMocks();
  });
});
