import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { A2uiSurface } from '@a2ui/react';
import type { ActionPayload } from '@a2ui/web_core';
import { ApiError, api, errorMessage } from '../api/client';
import { clientId } from '../api/clientId';
import type { A2uiMessage, BatchRunResult, BoardComponent, LiveModel, Manifest, RunRecord } from '../api/types';
import { BoardSurface } from '../a2ui/boardSurface';
import { BoardRowHeightContext, BoardSurfaceContext } from '../a2ui/context';
import { schemeGeneration, subscribeSchemeChange } from '../realtime/schemeEpoch';
import { useRealtime } from '../realtime/useRealtime';
import { useToast } from '../ui/toast';
import { boardRows } from '../orchestration/boardModel';
import type { ProductionSeed } from '../App';

export interface ProductionPageProps {
  onBack: () => void;
  /** 刚发布的快照：进入时直接显示该版本号，避免闪旧版。 */
  seed?: ProductionSeed | null;
}

const STATUS_BAR = 48;
const PADDING = 16;
const GAP = 10;
// 默认看板在 1366×768 下约 18 行，行高下限若抬到 44 会破坏「一屏完整展示」约束，保持现状。
const MIN_ROW_HEIGHT = 16;
const MAX_ROW_HEIGHT = 96;
const POLL_MS = 3000;

function componentsOf(messages: A2uiMessage[]): BoardComponent[] {
  for (const message of messages) {
    const components = message.createSurface?.components;
    if (components) return components;
  }
  return [];
}

function unsupportedOf(manifest: Manifest): string[] {
  const ids: string[] = [];
  for (const flow of manifest.flows) {
    for (const node of flow.nodes) if (!node.supported) ids.push(node.id);
  }
  return ids;
}

function clock(): string {
  return new Date().toLocaleTimeString('zh-CN', { hour12: false });
}

function isBatch(result: RunRecord | BatchRunResult): result is BatchRunResult {
  return (result as BatchRunResult).batch === true;
}

function isNotPublished(error: unknown): boolean {
  return error instanceof ApiError && error.code === 'BOARD_NOT_PUBLISHED';
}

/** 生产监控：独立 surface，只渲染已发布快照，没有任何编排 chrome。 */
export function ProductionPage({ onBack, seed = null }: ProductionPageProps) {
  const toast = useToast();
  const [schemeName, setSchemeName] = useState('');
  const [version, setVersion] = useState(seed?.version ?? 0);
  const [rows, setRows] = useState(1);
  const [ready, setReady] = useState(false);
  const [notPublished, setNotPublished] = useState(false);
  const [refreshedAt, setRefreshedAt] = useState('');
  const [viewportHeight, setViewportHeight] = useState(() => window.innerHeight);
  const actionRef = useRef<(payload: ActionPayload) => Promise<void>>(async () => {});
  const versionRef = useRef(seed?.version ?? 0);
  versionRef.current = version;
  const [surface] = useState(
    () =>
      new BoardSurface({
        surfaceId: 'board-prod',
        onAction: (payload) => actionRef.current(payload),
        onError: (message) => toast.push(`看板渲染错误：${message}`, 'error'),
      }),
  );
  const model = useSyncExternalStore(surface.subscribe, surface.getSnapshot);

  useEffect(() => () => surface.dispose(), [surface]);

  useEffect(() => {
    const measure = () => setViewportHeight(window.innerHeight);
    window.addEventListener('resize', measure);
    return () => window.removeEventListener('resize', measure);
  }, []);

  /** 拉取已发布快照；从未发布时进入干净的「尚未发布」态，绝不渲染默认看板冒充已发布。 */
  const loadPublished = useCallback(async () => {
    // 切换方案会清空后端帧缓存：期间若发生切换，这一批响应里的帧 URL 全部作废，绝不写回 surface。
    const generation = schemeGeneration();
    try {
      const published = await api.boardPublished();
      if (!published.published || published.version <= 0) {
        setNotPublished(true);
        setVersion(0);
        return;
      }
      const messagesRes = await api.boardMessages('published', 'board-prod');
      if (schemeGeneration() !== generation) return;
      surface.load(messagesRes.messages);
      setRows(Math.max(1, boardRows(componentsOf(messagesRes.messages))));
      setVersion(Math.max(published.version, versionRef.current));
      setNotPublished(false);
      setRefreshedAt(clock());
    } catch (error) {
      if (isNotPublished(error)) {
        setNotPublished(true);
        setVersion(0);
        return;
      }
      toast.push(`载入生产看板失败：${errorMessage(error)}`, 'error');
    }
  }, [surface, toast]);

  /** 方案代次推进（切换/恢复）：立刻把已渲染的旧帧 URL 置为失效，避免 <img> 去请求已被后端清空的帧。 */
  useEffect(() => subscribeSchemeChange(() => surface.expireLiveImages()), [surface]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const [schemeRes, manifestRes] = await Promise.all([api.schemesCurrent(), api.manifest()]);
        if (cancelled) return;
        setSchemeName(schemeRes.name);
        surface.setUnsupportedNodes(unsupportedOf(manifestRes));
      } catch (error) {
        if (!cancelled) toast.push(`载入生产看板失败：${errorMessage(error)}`, 'error');
      }
      if (cancelled) return;
      await loadPublished();
      if (!cancelled) setReady(true);
    })();
    return () => {
      cancelled = true;
    };
  }, [loadPublished, surface, toast]);

  useRealtime({
    enabled: ready,
    pollMs: POLL_MS,
    token: schemeGeneration,
    onLive: useCallback(
      (live: LiveModel) => {
        surface.applyLive(live);
        setRefreshedAt(clock());
      },
      [surface],
    ),
    onEvent: useCallback(
      (event: Record<string, unknown>) => {
        if (event.type === 'scheme.changed') {
          void loadPublished();
          return;
        }
        if (event.type !== 'board.published') return;
        const origin = typeof event.origin === 'string' ? event.origin : null;
        // 本标签页自己发布的回声不重复刷新；其它来源或更高版本才重拉。
        if (origin && origin === clientId()) return;
        const incoming = typeof event.version === 'number' ? event.version : 0;
        if (incoming <= versionRef.current) return;
        void loadPublished();
      },
      [loadPublished],
    ),
  });

  useEffect(() => {
    actionRef.current = async (payload: ActionPayload) => {
      const context = (payload.context ?? {}) as Record<string, unknown>;
      try {
        if (payload.name === 'flow.run') {
          const flowId = typeof context.flowId === 'string' && context.flowId ? context.flowId : undefined;
          const result = await api.run(flowId ? { mode: 'flow', flowId } : { mode: 'all' });
          toast.push(isBatch(result) ? `已执行 ${result.runs.length} 个流程` : `已执行 ${result.flowName}`, 'ok');
          return;
        }
        if (payload.name === 'stats.reset') {
          await api.resetStats();
          toast.push('统计已清零', 'ok');
          return;
        }
        if (payload.name === 'param.reset' && typeof context.nodeId === 'string') {
          await api.resetNodeParams(context.nodeId);
          toast.push(`已重置节点参数：${context.nodeId}`, 'ok');
        }
      } catch (error) {
        toast.push(`动作执行失败：${errorMessage(error)}`, 'error');
      }
    };
  }, [toast]);

  const rowHeight = useMemo(() => {
    const available = viewportHeight - STATUS_BAR - PADDING - GAP * (rows - 1);
    return Math.max(MIN_ROW_HEIGHT, Math.min(MAX_ROW_HEIGHT, Math.floor(available / rows)));
  }, [viewportHeight, rows]);

  return (
    <div className="prod-page" data-testid="production-page">
      <header className="prod-status" data-testid="prod-status">
        <span className="prod-recipe">{schemeName}</span>
        {version > 0 ? (
          <span className="prod-version" data-testid="prod-version">
            已发布 v{version}
          </span>
        ) : null}
        <span className="prod-refresh">
          <i className={`dot ${notPublished ? '' : 'is-ok is-breathing'}`} />
          最后刷新 {refreshedAt || '--:--:--'}
        </span>
        <button type="button" className="prod-back" onClick={onBack} data-testid="prod-back">
          返回编排
        </button>
      </header>

      <div className="prod-board" data-testid="prod-board">
        {notPublished ? (
          <div className="prod-empty" data-testid="prod-not-published">
            <div className="prod-empty-title">尚未发布看板</div>
            <div className="prod-empty-text">当前方案还没有任何已发布版本，请回到编排页点「一键发布」后再进入生产监控。</div>
            <button type="button" className="prod-back" onClick={onBack} data-testid="prod-back-empty">
              返回编排
            </button>
          </div>
        ) : (
          <BoardRowHeightContext.Provider value={rowHeight}>
            <BoardSurfaceContext.Provider value={surface}>
              {model ? <A2uiSurface surface={model} /> : <div className="muted">正在载入生产看板…</div>}
            </BoardSurfaceContext.Provider>
          </BoardRowHeightContext.Provider>
        )}
      </div>
    </div>
  );
}
