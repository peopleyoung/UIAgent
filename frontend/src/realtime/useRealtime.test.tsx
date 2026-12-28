import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import type { LiveModel } from '../api/types';
import { schemeGeneration } from './schemeEpoch';
import { useRealtime } from './useRealtime';

vi.mock('../api/client', () => ({ api: { state: vi.fn() } }));

class FakeSocket {
  static instances: FakeSocket[] = [];
  static OPEN = 1;
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: (() => void) | null = null;
  sent: string[] = [];

  constructor(readonly url: string) {
    FakeSocket.instances.push(this);
  }

  send(data: string): void {
    this.sent.push(data);
  }

  close(): void {
    this.readyState = 3;
    this.onclose?.();
  }
}

interface ProbeProps {
  enabled?: boolean;
  pollMs?: number;
  onLive: (live: LiveModel) => void;
  onEvent?: (event: Record<string, unknown>) => void;
  token?: () => number;
}

function Probe({ enabled = true, pollMs, onLive, onEvent, token }: ProbeProps) {
  const state = useRealtime({ enabled, pollMs, onLive, onEvent, token });
  return <span data-testid="status">{state.status}</span>;
}

function current(): FakeSocket {
  return FakeSocket.instances[FakeSocket.instances.length - 1];
}

beforeEach(() => {
  FakeSocket.instances = [];
  vi.stubGlobal('WebSocket', FakeSocket);
  vi.mocked(api.state).mockResolvedValue({ live: { globals: { ProductTotal: 1 } } });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe('useRealtime', () => {
  it('连接 /api/v1/ws?snapshot=false，打开后状态变为 open', () => {
    render(<Probe onLive={vi.fn()} />);
    expect(current().url).toContain('/api/v1/ws?snapshot=false');
    expect(screen.getByTestId('status')).toHaveTextContent('connecting');

    act(() => current().onopen?.());
    expect(screen.getByTestId('status')).toHaveTextContent('open');
  });

  it('batch 事件逐条回调，并在节流后拉取 /state', async () => {
    vi.useFakeTimers();
    const onLive = vi.fn();
    const onEvent = vi.fn();
    render(<Probe onLive={onLive} onEvent={onEvent} />);
    act(() => current().onopen?.());

    act(() => {
      current().onmessage?.({
        data: JSON.stringify({ seq: 1, type: 'batch', events: [{ type: 'params.changed' }, { type: 'source.changed' }] }),
      });
    });

    expect(onEvent).toHaveBeenCalledTimes(2);
    expect(api.state).not.toHaveBeenCalled();

    await act(async () => {
      vi.advanceTimersByTime(100);
    });
    expect(api.state).toHaveBeenCalledTimes(1);
    expect(onLive).toHaveBeenCalledWith({ globals: { ProductTotal: 1 } });
  });

  it('重复与乱序 seq 直接丢弃', () => {
    const onEvent = vi.fn();
    render(<Probe onLive={vi.fn()} onEvent={onEvent} />);
    const send = (seq: number) =>
      act(() => {
        current().onmessage?.({ data: JSON.stringify({ seq, type: 'batch', events: [{ type: 'run.finished' }] }) });
      });

    send(5);
    send(5);
    send(3);
    expect(onEvent).toHaveBeenCalledTimes(1);

    send(6);
    expect(onEvent).toHaveBeenCalledTimes(2);
  });

  it('snapshot 直接写入数据模型，非法 JSON 被忽略', () => {
    const onLive = vi.fn();
    render(<Probe onLive={onLive} />);

    act(() => {
      current().onmessage?.({ data: 'not json' });
    });
    act(() => {
      current().onmessage?.({ data: JSON.stringify({ seq: 1, type: 'snapshot', dataModel: { globals: { ProductTotal: 9 } } }) });
    });

    expect(onLive).toHaveBeenCalledTimes(1);
    expect(onLive).toHaveBeenCalledWith({ globals: { ProductTotal: 9 } });
    expect(api.state).not.toHaveBeenCalled();
  });

  it('断线后按 1 秒退避重连', () => {
    vi.useFakeTimers();
    render(<Probe onLive={vi.fn()} />);
    act(() => current().onopen?.());

    act(() => current().close());
    expect(screen.getByTestId('status')).toHaveTextContent('closed');

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(FakeSocket.instances).toHaveLength(2);
  });

  it('pollMs 到点拉取 /state 兜底', async () => {
    vi.useFakeTimers();
    render(<Probe onLive={vi.fn()} pollMs={3000} />);

    await act(async () => {
      vi.advanceTimersByTime(3000);
    });
    expect(api.state).toHaveBeenCalledTimes(1);

    await act(async () => {
      vi.advanceTimersByTime(3000);
    });
    expect(api.state).toHaveBeenCalledTimes(2);
  });

  it('enabled 为 false 时不建立连接', () => {
    render(<Probe enabled={false} onLive={vi.fn()} />);
    expect(FakeSocket.instances).toHaveLength(0);
  });

  it('方案代次落后的 snapshot 整份丢弃', () => {
    const onLive = vi.fn();
    render(<Probe onLive={onLive} />);

    act(() => {
      current().onmessage?.({
        data: JSON.stringify({ seq: 1, type: 'snapshot', dataModel: { scheme: { epoch: 800 } } }),
      });
    });
    act(() => {
      current().onmessage?.({
        data: JSON.stringify({ seq: 2, type: 'snapshot', dataModel: { scheme: { epoch: 799 } } }),
      });
    });

    expect(onLive).toHaveBeenCalledTimes(1);
    expect(onLive).toHaveBeenCalledWith({ scheme: { epoch: 800 } });
  });

  it('scheme.changed 事件作废在途 /state 结果，不回写切换前的帧 URL', async () => {
    vi.useFakeTimers();
    const onLive = vi.fn();
    let resolveState: (value: { live: LiveModel }) => void = () => {};
    vi.mocked(api.state).mockImplementation(
      () =>
        new Promise<{ live: LiveModel }>((resolve) => {
          resolveState = resolve;
        }),
    );
    render(<Probe onLive={onLive} token={schemeGeneration} />);
    act(() => current().onopen?.());

    act(() => {
      current().onmessage?.({ data: JSON.stringify({ seq: 1, type: 'batch', events: [{ type: 'run.finished' }] }) });
    });
    await act(async () => {
      vi.advanceTimersByTime(100);
    });
    expect(api.state).toHaveBeenCalledTimes(1);

    act(() => {
      current().onmessage?.({
        data: JSON.stringify({ seq: 2, type: 'batch', events: [{ type: 'scheme.changed', epoch: 900 }] }),
      });
    });
    await act(async () => {
      resolveState({ live: { scheme: { epoch: 899 } } });
    });

    expect(onLive).not.toHaveBeenCalled();
  });
});
