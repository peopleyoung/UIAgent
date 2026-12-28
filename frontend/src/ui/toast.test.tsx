import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider, useToast, type ToastTone } from './toast';

function Pusher({ text, tone }: { text: string; tone?: ToastTone }) {
  const { push } = useToast();
  return (
    <button type="button" onClick={() => push(text, tone)}>
      {text}
    </button>
  );
}

function Burst() {
  const { push } = useToast();
  return (
    <button
      type="button"
      onClick={() => {
        for (let index = 1; index <= 7; index += 1) push(`消息 ${index}`);
      }}
    >
      burst
    </button>
  );
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('ToastProvider', () => {
  it('默认 info 色调，指定色调生效', () => {
    render(
      <ToastProvider>
        <Pusher text="已发布" />
        <Pusher text="保存失败" tone="error" />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByRole('button', { name: '已发布' }));
    fireEvent.click(screen.getByRole('button', { name: '保存失败' }));

    const toasts = screen.getAllByTestId('toast');
    expect(toasts).toHaveLength(2);
    expect(toasts[0].className).toContain('is-info');
    expect(toasts[1].className).toContain('is-error');
  });

  it('最多同时保留 5 条', () => {
    render(
      <ToastProvider>
        <Burst />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByRole('button', { name: 'burst' }));

    const toasts = screen.getAllByTestId('toast');
    expect(toasts).toHaveLength(5);
    expect(toasts[0].textContent).toBe('消息 3');
    expect(toasts[4].textContent).toBe('消息 7');
  });

  it('4.2 秒后自动消失', () => {
    vi.useFakeTimers();
    render(
      <ToastProvider>
        <Pusher text="已撤销" tone="ok" />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByRole('button', { name: '已撤销' }));
    expect(screen.getAllByTestId('toast')).toHaveLength(1);

    act(() => {
      vi.advanceTimersByTime(4200);
    });
    expect(screen.queryAllByTestId('toast')).toHaveLength(0);
  });

  it('在 Provider 外使用会抛出明确错误', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    expect(() => render(<Pusher text="x" />)).toThrow('useToast 必须在 ToastProvider 内使用');
  });
});
