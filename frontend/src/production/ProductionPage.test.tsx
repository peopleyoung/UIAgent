import { render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '../ui/toast';
import { ProductionPage } from './ProductionPage';

const boardPublished = vi.fn();
const schemesCurrent = vi.fn();
const manifest = vi.fn();

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      boardPublished: () => boardPublished(),
      schemesCurrent: () => schemesCurrent(),
      manifest: () => manifest(),
    },
  };
});

vi.mock('../realtime/useRealtime', () => ({ useRealtime: () => undefined }));

describe('ProductionPage', () => {
  it('从未发布时显示「尚未发布看板」，不显示版本徽标也不渲染卡片', async () => {
    boardPublished.mockResolvedValue({ published: null, version: 0 });
    schemesCurrent.mockResolvedValue({ schemeId: 's1', name: '示例配方', loaded: true, flows: 4, nodes: 51 });
    manifest.mockResolvedValue({ flows: [] });

    render(
      <ToastProvider>
        <ProductionPage onBack={vi.fn()} />
      </ToastProvider>,
    );

    await waitFor(() => expect(screen.getByTestId('prod-not-published')).toBeInTheDocument());
    expect(screen.getByText('尚未发布看板')).toBeInTheDocument();
    expect(screen.queryByTestId('prod-version')).toBeNull();
    expect(document.querySelectorAll('[data-card-id]')).toHaveLength(0);
  });
});
