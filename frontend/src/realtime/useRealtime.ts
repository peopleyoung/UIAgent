import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api/client';
import type { LiveModel } from '../api/types';
import { invalidateScheme, isStaleLive, noteSchemeEpoch } from './schemeEpoch';

export type RealtimeStatus = 'connecting' | 'open' | 'closed';

export interface RealtimeOptions {
  enabled?: boolean;
  onLive: (live: LiveModel) => void;
  onEvent?: (event: Record<string, unknown>) => void;
  /** 额外的定时刷新间隔（毫秒），生产页用 3 秒兜底。 */
  pollMs?: number;
  /** 拉取前后的令牌：期间发生方案切换就丢弃这批旧数据，避免回写已失效的帧 URL。 */
  token?: () => number;
}

export interface RealtimeState {
  status: RealtimeStatus;
  lastSeq: number;
  refresh: () => void;
}

const BACKOFF_MS = [1000, 2000, 5000];
const THROTTLE_MS = 90;
const PING_MS = 25000;

function socketUrl(): string {
  const protocol = window.location.protocol === 'https:' ? 'wss' : 'ws';
  return `${protocol}://${window.location.host}/api/v1/ws?snapshot=false`;
}

/**
 * 实时通道：WebSocket 只做事件通知，真正的数据模型变更走 /state，
 * 并按 ~90ms 合并，避免高频事件把界面打爆。seq 单调递增，乱序与重复消息直接丢弃。
 */
export function useRealtime(options: RealtimeOptions): RealtimeState {
  const { enabled = true, pollMs } = options;
  const [status, setStatus] = useState<RealtimeStatus>('connecting');
  const [lastSeq, setLastSeq] = useState(0);
  const onLiveRef = useRef(options.onLive);
  onLiveRef.current = options.onLive;
  const onEventRef = useRef(options.onEvent);
  onEventRef.current = options.onEvent;
  const tokenRef = useRef(options.token);
  tokenRef.current = options.token;
  const seqRef = useRef(0);
  const timerRef = useRef<number | null>(null);

  const fetchState = useCallback(async () => {
    const before = tokenRef.current?.() ?? 0;
    try {
      const result = await api.state();
      if ((tokenRef.current?.() ?? 0) !== before) return;
      onLiveRef.current(result.live);
    } catch {
      // 实时刷新失败不打断界面，下一次事件或轮询会重试。
    }
  }, []);

  const scheduleRefetch = useCallback(() => {
    if (timerRef.current !== null) return;
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      void fetchState();
    }, THROTTLE_MS);
  }, [fetchState]);

  useEffect(() => {
    if (!enabled) return;
    let socket: WebSocket | null = null;
    let attempt = 0;
    let reconnectTimer: number | null = null;
    let pingTimer: number | null = null;
    let closed = false;

    const connect = () => {
      if (closed) return;
      setStatus('connecting');
      socket = new WebSocket(socketUrl());
      socket.onopen = () => {
        attempt = 0;
        setStatus('open');
        pingTimer = window.setInterval(() => {
          if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: 'ping' }));
        }, PING_MS);
      };
      socket.onmessage = (message) => {
        let payload: Record<string, unknown>;
        try {
          payload = JSON.parse(String(message.data)) as Record<string, unknown>;
        } catch {
          return;
        }
        const seq = typeof payload.seq === 'number' ? payload.seq : 0;
        if (seq > 0) {
          if (seq <= seqRef.current) return;
          seqRef.current = seq;
          setLastSeq(seq);
        }
        if (payload.type === 'snapshot' && payload.dataModel && typeof payload.dataModel === 'object') {
          const model = payload.dataModel as LiveModel;
          // 方案切换后帧缓存已清空：代次落后的快照整份丢弃，绝不回写已失效的帧 URL。
          if (isStaleLive(model)) return;
          noteSchemeEpoch((model as { scheme?: { epoch?: unknown } }).scheme?.epoch);
          onLiveRef.current(model);
          return;
        }
        if (payload.type === 'batch' && Array.isArray(payload.events)) {
          for (const event of payload.events) {
            if (!event || typeof event !== 'object') continue;
            const record = event as Record<string, unknown>;
            if (record.type === 'scheme.changed') {
              // 先作废在途请求再通知页面：切换前取到的数据不能再写回 surface。
              invalidateScheme();
              noteSchemeEpoch(record.epoch);
            }
            onEventRef.current?.(record);
          }
          scheduleRefetch();
        }
      };
      socket.onerror = () => {
        socket?.close();
      };
      socket.onclose = () => {
        if (pingTimer !== null) window.clearInterval(pingTimer);
        pingTimer = null;
        setStatus('closed');
        if (closed) return;
        const delay = BACKOFF_MS[Math.min(attempt, BACKOFF_MS.length - 1)];
        attempt += 1;
        reconnectTimer = window.setTimeout(connect, delay);
      };
    };

    connect();

    return () => {
      closed = true;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      if (pingTimer !== null) window.clearInterval(pingTimer);
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
        timerRef.current = null;
      }
      socket?.close();
    };
  }, [enabled, scheduleRefetch]);

  useEffect(() => {
    if (!enabled || !pollMs) return;
    const timer = window.setInterval(() => {
      void fetchState();
    }, pollMs);
    return () => window.clearInterval(timer);
  }, [enabled, pollMs, fetchState]);

  return { status, lastSeq, refresh: () => void fetchState() };
}
