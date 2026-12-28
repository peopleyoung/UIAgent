import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ActionPayload } from '@a2ui/web_core';
import { api, errorMessage } from '../api/client';
import { clientId } from '../api/clientId';
import type {
  BatchRunResult,
  BoardComponent,
  BoardDocument,
  BoardVersion,
  CommunicationStatus,
  GridLayout,
  LiveModel,
  Manifest,
  ManifestNode,
  PortSpec,
  RunRecord,
  SchemeSummary,
} from '../api/types';
import { BoardSurface } from '../a2ui/boardSurface';
import { schemeGeneration, subscribeSchemeChange } from '../realtime/schemeEpoch';
import { useRealtime } from '../realtime/useRealtime';
import { useToast } from '../ui/toast';
import type { CenterTab, ProductionSeed, RightTab } from '../App';
import { AiPanel } from './AiPanel';
import { BoardTab } from './BoardTab';
import { CardEditorModal } from './CardEditorModal';
import { CommDrawer } from './CommDrawer';
import { ParamPanel } from './ParamPanel';
import { TopBar } from './TopBar';
import { TopologyView } from './TopologyView';
import {
  buildCardForPort,
  nodeIdOfCard,
  portRefOfCard,
  tidyLayout,
  withCard,
  withoutCard,
  type PortDirection,
} from './boardModel';

export interface OrchestrationPageProps {
  tab: CenterTab;
  onTabChange: (tab: CenterTab) => void;
  rightTab: RightTab;
  onRightTabChange: (tab: RightTab) => void;
  selectedNodeId: string | null;
  onSelectedNodeChange: (nodeId: string | null) => void;
  /** 进入生产监控；刚发布时带上快照，避免生产页闪旧版。 */
  onEnterProduction: (seed: ProductionSeed | null) => void;
}

const SAVE_DEBOUNCE_MS = 400;

function isBatch(result: RunRecord | BatchRunResult): result is BatchRunResult {
  return (result as BatchRunResult).batch === true;
}

function runToast(result: RunRecord | BatchRunResult): string {
  if (isBatch(result)) return `已执行 ${result.runs.length} 个流程：${result.status}`;
  const { ok, ng, error } = result.summary;
  return `已执行 ${result.flowName}：${result.status}（OK ${ok} / NG ${ng} / 错误 ${error}）`;
}

function findNode(manifest: Manifest | null, nodeId: string): ManifestNode | null {
  if (!manifest) return null;
  for (const flow of manifest.flows) {
    const node = flow.nodes.find((item) => item.id === nodeId);
    if (node) return node;
  }
  return null;
}

function publishNote(): string {
  return `编排发布 ${new Date().toLocaleTimeString('zh-CN', { hour12: false })}`;
}

export function OrchestrationPage({
  tab,
  onTabChange,
  rightTab,
  onRightTabChange,
  selectedNodeId,
  onSelectedNodeChange,
  onEnterProduction,
}: OrchestrationPageProps) {
  const toast = useToast();
  const [scheme, setScheme] = useState<SchemeSummary | null>(null);
  const [manifest, setManifest] = useState<Manifest | null>(null);
  const [operatorCount, setOperatorCount] = useState(0);
  const [draft, setDraft] = useState<BoardDocument | null>(null);
  const [versions, setVersions] = useState<BoardVersion[]>([]);
  const [comm, setComm] = useState<CommunicationStatus | null>(null);
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [editorCardId, setEditorCardId] = useState<string | null>(null);

  const draftRef = useRef<BoardDocument | null>(null);
  const revisionRef = useRef(0);
  const saveTimerRef = useRef<number | null>(null);
  const pendingRef = useRef<{ previous: BoardDocument | null; revision: number } | null>(null);
  const savingRef = useRef(0);
  const resyncRef = useRef(false);
  const actionRef = useRef<(payload: ActionPayload) => Promise<void>>(async () => {});
  const errorRef = useRef<(message: string) => void>(() => {});
  const [surface] = useState(
    () =>
      new BoardSurface({
        surfaceId: 'board',
        onAction: (payload) => actionRef.current(payload),
        onError: (message) => errorRef.current(message),
      }),
  );

  useEffect(() => () => surface.dispose(), [surface]);
  useEffect(() => {
    errorRef.current = (message: string) => toast.push(`看板渲染错误：${message}`, 'error');
  }, [toast]);

  const setDraftBoth = useCallback((next: BoardDocument | null) => {
    draftRef.current = next;
    revisionRef.current += 1;
    setDraft(next);
  }, []);

  /** 取消尚未触发的防抖保存：任何立即写 Draft 的操作都要先走这里，否则旧快照会后到覆盖新草稿。 */
  const cancelPendingSave = useCallback(() => {
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    pendingRef.current = null;
  }, []);

  const refreshManifest = useCallback(async () => {
    try {
      setManifest(await api.manifest());
    } catch {
      // 清单刷新失败时保留上一份，避免界面抖动。
    }
  }, []);

  const refreshComm = useCallback(async () => {
    try {
      setComm(await api.commStatus());
    } catch {
      // 抽屉轮询失败不打扰用户。
    }
  }, []);

  const reload = useCallback(
    async (resetSelection = false) => {
      setBusy(true);
      // 切换方案会清空后端帧缓存：期间若发生切换，这一批响应里的帧 URL 全部作废，绝不写回 surface。
      const generation = schemeGeneration();
      try {
        const [schemeRes, manifestRes, operatorsRes, stateRes, boardRes, messagesRes, commRes] = await Promise.all([
          api.schemesCurrent(),
          api.manifest(),
          api.operators(),
          api.state(),
          api.board(),
          api.boardMessages('draft', 'board'),
          api.commStatus(),
        ]);
        if (schemeGeneration() !== generation) return;
        cancelPendingSave();
        setScheme(schemeRes);
        setManifest(manifestRes);
        setOperatorCount(operatorsRes.count);
        setVersions(boardRes.versions);
        setComm(commRes);
        surface.load(messagesRes.messages);
        surface.applyLive(stateRes.live);
        setDraftBoth(boardRes.draft ?? boardRes.published);
        if (resetSelection) onSelectedNodeChange(null);
        setReady(true);
      } catch (error) {
        toast.push(`载入失败：${errorMessage(error)}`, 'error');
      } finally {
        setBusy(false);
      }
    },
    [cancelPendingSave, onSelectedNodeChange, setDraftBoth, surface, toast],
  );

  useEffect(() => {
    void reload();
  }, [reload]);

  /** 外部来源（别的标签页 / API）改了草稿：本地没有未保存改动时才重拉，避免回声盖掉刚做的修改。 */
  const syncDraftFromServer = useCallback(async () => {
    if (pendingRef.current || saveTimerRef.current !== null || savingRef.current > 0) {
      resyncRef.current = true;
      return;
    }
    const revision = revisionRef.current;
    try {
      const boardRes = await api.board();
      if (pendingRef.current || saveTimerRef.current !== null || savingRef.current > 0 || revisionRef.current !== revision) {
        resyncRef.current = true;
        return;
      }
      const next = boardRes.draft ?? boardRes.published;
      if (!next) return;
      resyncRef.current = false;
      setDraftBoth(next);
      surface.replaceComponents(next.components);
    } catch {
      // 外部同步失败不打扰用户，下一次事件会重试。
    }
  }, [setDraftBoth, surface]);

  /** 本地保存落地后补一次被推迟的外部同步。 */
  const flushResync = useCallback(() => {
    if (resyncRef.current) void syncDraftFromServer();
  }, [syncDraftFromServer]);

  useEffect(() => {
    if (!manifest) return;
    const unsupported: string[] = [];
    for (const flow of manifest.flows) {
      for (const node of flow.nodes) if (!node.supported) unsupported.push(node.id);
    }
    surface.setUnsupportedNodes(unsupported);
  }, [manifest, surface]);

  useEffect(() => {
    if (!manifest || !selectedNodeId) return;
    if (!findNode(manifest, selectedNodeId)) onSelectedNodeChange(null);
  }, [manifest, selectedNodeId, onSelectedNodeChange]);

  /** 方案代次推进（切换/恢复）：立刻把已渲染的旧帧 URL 置为失效，避免 <img> 去请求已被后端清空的帧。 */
  useEffect(() => subscribeSchemeChange(() => surface.expireLiveImages()), [surface]);

  useRealtime({
    enabled: ready,
    token: schemeGeneration,
    onLive: useCallback((live: LiveModel) => surface.applyLive(live), [surface]),
    onEvent: useCallback(
      (event: Record<string, unknown>) => {
        if (event.type === 'scheme.changed') {
          void reload(true);
          return;
        }
        if (event.type === 'params.changed' || event.type === 'source.changed') void refreshManifest();
        if (event.type !== 'board.draft.updated') return;
        const origin = typeof event.origin === 'string' ? event.origin : null;
        // 本标签页自己写入的回声不重拉；外部 API（origin 为 null）或别的标签页才同步。
        if (origin && origin === clientId()) return;
        void syncDraftFromServer();
      },
      [refreshManifest, reload, syncDraftFromServer],
    ),
  });

  /** 拖拽/缩放：本地乐观更新 + 去抖保存，失败回滚。发送时取最新 draftRef，不发闭包旧快照。 */
  const scheduleSave = useCallback(
    (previous: BoardDocument | null, revision: number) => {
      if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current);
      pendingRef.current = { previous, revision };
      saveTimerRef.current = window.setTimeout(() => {
        saveTimerRef.current = null;
        const pending = pendingRef.current;
        pendingRef.current = null;
        const next = draftRef.current;
        if (!pending || !next) return;
        void (async () => {
          savingRef.current += 1;
          try {
            await api.saveDraft(next, true);
          } catch (error) {
            // 只有本地状态没再变过才回滚，否则旧响应会把更新的本地改动盖掉。
            if (revisionRef.current !== pending.revision) return;
            draftRef.current = pending.previous;
            setDraft(pending.previous);
            if (pending.previous) surface.applyComponents(pending.previous.components);
            toast.push(`看板保存失败，已回滚：${errorMessage(error)}`, 'error');
          } finally {
            savingRef.current -= 1;
            flushResync();
          }
        })();
      }, SAVE_DEBOUNCE_MS);
    },
    [flushResync, surface, toast],
  );

  const commitLayout = useCallback(
    (cardId: string, layout: GridLayout) => {
      const current = draftRef.current;
      if (!current) return;
      const components = current.components.map((component) =>
        component.id === cardId ? { ...component, layout } : component,
      );
      const next: BoardDocument = { ...current, components, updatedAt: Date.now() / 1000 };
      setDraftBoth(next);
      surface.applyComponents(components);
      scheduleSave(current, revisionRef.current);
    },
    [surface, scheduleSave, setDraftBoth],
  );

  /** 结构改动（增删卡片、改绑定、整理）：先校验再立即保存。 */
  const persistComponents = useCallback(
    async (components: BoardComponent[], okText: string): Promise<boolean> => {
      cancelPendingSave();
      const current = draftRef.current;
      if (!current) return false;
      const next: BoardDocument = { ...current, components, updatedAt: Date.now() / 1000 };
      savingRef.current += 1;
      try {
        const report = await api.validateBoard(next);
        if (!report.ok) {
          const messages = report.errors.map((item) => item.message ?? item.code ?? '未知错误').slice(0, 3);
          toast.push(`看板校验未通过：${messages.join('；')}`, 'error');
          return false;
        }
        const result = await api.saveDraft(next, true);
        setDraftBoth(result.board);
        surface.applyComponents(result.board.components);
        toast.push(okText, 'ok');
        return true;
      } catch (error) {
        toast.push(`看板保存失败：${errorMessage(error)}`, 'error');
        return false;
      } finally {
        savingRef.current -= 1;
        flushResync();
      }
    },
    [cancelPendingSave, flushResync, surface, setDraftBoth, toast],
  );

  /**
   * 服务端整份替换草稿（AI 编排结果、模板导入、撤销、回滚、重置、外部同步）。
   *
   * 官方 `updateComponents` 删不掉组件，所以这里一律整份重建 surface，
   * 否则被后端删掉的卡片会一直留在画布上。
   */
  const applyServerBoard = useCallback(
    (board: BoardDocument) => {
      cancelPendingSave();
      setDraftBoth(board);
      surface.replaceComponents(board.components);
    },
    [cancelPendingSave, surface, setDraftBoth],
  );

  const handleAction = useCallback(
    async (payload: ActionPayload) => {
      const context = (payload.context ?? {}) as Record<string, unknown>;
      try {
        if (payload.name === 'flow.run') {
          const flowId = typeof context.flowId === 'string' && context.flowId ? context.flowId : undefined;
          toast.push(runToast(await api.run(flowId ? { mode: 'flow', flowId } : { mode: 'all' })), 'ok');
          return;
        }
        if (payload.name === 'stats.reset') {
          await api.resetStats();
          toast.push('统计已清零', 'ok');
          return;
        }
        if (payload.name === 'param.reset') {
          const nodeId = typeof context.nodeId === 'string' ? context.nodeId : '';
          if (!nodeId) {
            toast.push('动作缺少 nodeId', 'error');
            return;
          }
          await api.resetNodeParams(nodeId);
          toast.push(`已重置节点参数：${nodeId}`, 'ok');
          await refreshManifest();
          return;
        }
        toast.push(`未知动作：${payload.name}`, 'error');
      } catch (error) {
        toast.push(`动作执行失败：${errorMessage(error)}`, 'error');
      }
    },
    [refreshManifest, toast],
  );

  useEffect(() => {
    actionRef.current = handleAction;
  }, [handleAction]);

  const refreshVersions = useCallback(async () => {
    try {
      setVersions((await api.boardVersions()).versions);
    } catch {
      // 版本列表刷新失败不影响当前操作。
    }
  }, []);

  const runOnce = useCallback(async () => {
    setBusy(true);
    try {
      toast.push(runToast(await api.run({ mode: 'all' })), 'ok');
    } catch (error) {
      toast.push(`执行失败：${errorMessage(error)}`, 'error');
    } finally {
      setBusy(false);
    }
  }, [toast]);

  const startContinuous = useCallback(async () => {
    setBusy(true);
    try {
      const state = await api.startContinuous({});
      toast.push(`连续运行已启动：${state.flows.length} 个流程，每 ${state.intervalMs ?? 1000} ms`, 'ok');
    } catch (error) {
      toast.push(`启动连续运行失败：${errorMessage(error)}`, 'error');
    } finally {
      setBusy(false);
    }
  }, [toast]);

  const stopContinuous = useCallback(async () => {
    setBusy(true);
    try {
      await api.stopRuns();
      toast.push('连续运行已停止', 'ok');
    } catch (error) {
      toast.push(`停止失败：${errorMessage(error)}`, 'error');
    } finally {
      setBusy(false);
    }
  }, [toast]);

  const resetStats = useCallback(async () => {
    setBusy(true);
    try {
      await api.resetStats();
      toast.push('统计已清零', 'ok');
    } catch (error) {
      toast.push(`统计清零失败：${errorMessage(error)}`, 'error');
    } finally {
      setBusy(false);
    }
  }, [toast]);

  /** 发布前把还没触发的去抖保存立刻落盘：否则最后一次拖拽（<400ms）会被丢掉，发布出去的是旧草稿。 */
  const flushPendingSave = useCallback(async (): Promise<boolean> => {
    const pending = pendingRef.current;
    if (!pending && saveTimerRef.current === null) return true;
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    pendingRef.current = null;
    const next = draftRef.current;
    if (!next) return true;
    savingRef.current += 1;
    try {
      await api.saveDraft(next, true);
      return true;
    } catch (error) {
      if (pending && revisionRef.current === pending.revision) {
        draftRef.current = pending.previous;
        setDraft(pending.previous);
        if (pending.previous) surface.applyComponents(pending.previous.components);
      }
      toast.push(`发布前保存草稿失败，已中止发布：${errorMessage(error)}`, 'error');
      return false;
    } finally {
      savingRef.current -= 1;
      flushResync();
    }
  }, [flushResync, surface, toast]);

  const publish = useCallback(async (): Promise<ProductionSeed | null> => {
    setBusy(true);
    try {
      if (!(await flushPendingSave())) return null;
      const result = await api.publish(publishNote());
      toast.push(`已发布 v${result.version}`, 'ok');
      await refreshVersions();
      return { version: result.version, board: result.board };
    } catch (error) {
      toast.push(`发布失败：${errorMessage(error)}`, 'error');
      return null;
    } finally {
      setBusy(false);
    }
  }, [flushPendingSave, refreshVersions, toast]);

  /** 一键发布：成功后立即切到生产监控模式。 */
  const publishAndEnter = useCallback(async () => {
    const seed = await publish();
    if (seed) onEnterProduction(seed);
  }, [onEnterProduction, publish]);

  /** 生产监控：已有发布版直接进入；从未发布时先确认，确认后发布成功再进入。 */
  const enterProduction = useCallback(async () => {
    setBusy(true);
    let publishedVersion = 0;
    try {
      publishedVersion = (await api.boardPublished()).version;
    } catch (error) {
      toast.push(`读取发布状态失败：${errorMessage(error)}`, 'error');
      return;
    } finally {
      setBusy(false);
    }
    if (publishedVersion > 0) {
      onEnterProduction(null);
      return;
    }
    if (!window.confirm('当前尚未发布看板，是否立即发布并进入生产监控？')) return;
    const seed = await publish();
    if (seed) onEnterProduction(seed);
  }, [onEnterProduction, publish, toast]);

  const importScheme = useCallback(
    async (file: File) => {
      setBusy(true);
      try {
        const result = await api.importScheme(file);
        toast.push(`已导入配方：${result.name}（${result.flows} Flow / ${result.nodes} 节点）`, 'ok');
        await reload(true);
      } catch (error) {
        toast.push(`导入配方失败：${errorMessage(error)}`, 'error');
      } finally {
        setBusy(false);
      }
    },
    [reload, toast],
  );

  const restoreScheme = useCallback(async () => {
    setBusy(true);
    try {
      const { examples } = await api.examples();
      const example = examples[0];
      if (example) {
        await api.importExample(example.name);
      }
      await api.restoreScheme();
      toast.push('已恢复示例配方', 'ok');
      await reload(true);
    } catch (error) {
      toast.push(`恢复示例配方失败：${errorMessage(error)}`, 'error');
    } finally {
      setBusy(false);
    }
  }, [reload, toast]);

  const resetBoard = useCallback(async () => {
    setBusy(true);
    try {
      cancelPendingSave();
      const result = await api.boardDefault();
      applyServerBoard(result.board);
      toast.push('已重置为默认看板', 'ok');
    } catch (error) {
      toast.push(`重置画布失败：${errorMessage(error)}`, 'error');
    } finally {
      setBusy(false);
    }
  }, [applyServerBoard, cancelPendingSave, toast]);

  const addPortToBoard = useCallback(
    async (nodeId: string, direction: PortDirection, port: PortSpec) => {
      const node = findNode(manifest, nodeId);
      const current = draftRef.current;
      if (!node || !current) return;
      const card = buildCardForPort(node, direction, port, current.components);
      const ok = await persistComponents(withCard(current.components, card), `已添加到看板：${card.id}`);
      if (ok) onTabChange('board');
    },
    [manifest, onTabChange, persistComponents],
  );

  const editPortOnCanvas = useCallback(
    async (nodeId: string, direction: PortDirection, port: PortSpec) => {
      const current = draftRef.current;
      const node = findNode(manifest, nodeId);
      if (!current || !node) return;
      const existing = current.components.find((component) => {
        const reference = portRefOfCard(component);
        return reference?.nodeId === nodeId && reference.direction === direction && reference.portId === port.id;
      });
      if (existing) {
        onTabChange('board');
        setEditorCardId(existing.id);
        return;
      }
      const card = buildCardForPort(node, direction, port, current.components);
      const ok = await persistComponents(withCard(current.components, card), `已添加到看板：${card.id}`);
      if (ok) {
        onTabChange('board');
        setEditorCardId(card.id);
      }
    },
    [manifest, onTabChange, persistComponents],
  );

  const openEditor = useCallback((cardId: string) => setEditorCardId(cardId), []);

  const jumpToNodeOfCard = useCallback(
    (cardId: string) => {
      const current = draftRef.current;
      const component = current?.components.find((item) => item.id === cardId);
      const nodeId = component ? nodeIdOfCard(component) : null;
      if (!nodeId) {
        toast.push('该卡片没有绑定节点', 'info');
        return;
      }
      onSelectedNodeChange(nodeId);
      onRightTabChange('params');
    },
    [onRightTabChange, onSelectedNodeChange, toast],
  );

  const removeCard = useCallback(
    (cardId: string) => {
      const current = draftRef.current;
      if (!current) return;
      if (editorCardId === cardId) setEditorCardId(null);
      void persistComponents(withoutCard(current.components, cardId), `已移除卡片：${cardId}`);
    },
    [editorCardId, persistComponents],
  );

  const tidy = useCallback(() => {
    const current = draftRef.current;
    if (!current) return;
    void persistComponents(tidyLayout(current.components), '已自动整理');
  }, [persistComponents]);

  const editorCard = useMemo(
    () => (editorCardId ? draft?.components.find((component) => component.id === editorCardId) ?? null : null),
    [draft, editorCardId],
  );

  const saveCard = useCallback(
    async (next: BoardComponent) => {
      const current = draftRef.current;
      if (!current) return false;
      const components = current.components.map((component) => (component.id === next.id ? next : component));
      return persistComponents(components, '卡片已更新');
    },
    [persistComponents],
  );

  const undo = useCallback(async () => {
    try {
      const result = await api.undo();
      applyServerBoard(result.board);
      toast.push(result.hint, 'ok');
    } catch (error) {
      toast.push(`撤销失败：${errorMessage(error)}`, 'error');
    }
  }, [applyServerBoard, toast]);

  const rollback = useCallback(
    async (version: number) => {
      try {
        const result = await api.rollback(version);
        applyServerBoard(result.board);
        toast.push(`已回滚到 v${version}，并发布为 v${result.version}`, 'ok');
        await refreshVersions();
      } catch (error) {
        toast.push(`回滚失败：${errorMessage(error)}`, 'error');
      }
    },
    [applyServerBoard, refreshVersions, toast],
  );

  const flowCount = manifest?.flows.length ?? scheme?.flows ?? 0;
  const nodeCount = useMemo(
    () => manifest?.flows.reduce((sum, flow) => sum + flow.nodes.length, 0) ?? scheme?.nodes ?? 0,
    [manifest, scheme],
  );

  return (
    <div className="page" data-testid="orchestration-page">
      <TopBar
        schemeName={scheme?.name ?? '未载入配方'}
        flowCount={flowCount}
        nodeCount={nodeCount}
        busy={busy}
        onImport={(file) => void importScheme(file)}
        onRestore={() => void restoreScheme()}
        onRunOnce={() => void runOnce()}
        onStartContinuous={() => void startContinuous()}
        onStop={() => void stopContinuous()}
        onResetStats={() => void resetStats()}
        onPublish={() => void publishAndEnter()}
        onProduction={() => void enterProduction()}
      />

      <div className="workspace">
        <main className="center">
          <div className="tabs">
            <div className="tab-buttons">
              <button
                type="button"
                className={tab === 'board' ? 'is-active' : ''}
                onClick={() => onTabChange('board')}
                data-testid="tab-board"
              >
                可视化看板
              </button>
              <button
                type="button"
                className={tab === 'topology' ? 'is-active' : ''}
                onClick={() => onTabChange('topology')}
                data-testid="tab-topology"
              >
                流程拓扑预览
              </button>
            </div>
            <div className="tab-tools">
              {tab === 'board' ? null : <span className="muted">已注册 {operatorCount} 个算子</span>}
              <button type="button" onClick={() => setDrawerOpen(true)} data-testid="open-comm">
                队列与通信
              </button>
            </div>
          </div>

          <div className="center-body">
            {tab === 'board' ? (
              <BoardTab
                surface={surface}
                draft={draft}
                busy={busy}
                onCommitLayout={commitLayout}
                onOpenEditor={openEditor}
                onJumpToNode={jumpToNodeOfCard}
                onRemoveCard={removeCard}
                onTidy={tidy}
                onReset={() => void resetBoard()}
              />
            ) : manifest ? (
              <TopologyView manifest={manifest} selectedNodeId={selectedNodeId} onSelectNode={onSelectedNodeChange} />
            ) : (
              <div className="muted center-empty">正在读取拓扑…</div>
            )}
          </div>
        </main>

        <aside className="side">
          <div className="side-tabs">
            <button
              type="button"
              className={rightTab === 'params' ? 'is-active' : ''}
              onClick={() => onRightTabChange('params')}
              data-testid="side-tab-params"
            >
              节点参数
            </button>
            <button
              type="button"
              className={rightTab === 'ai' ? 'is-active' : ''}
              onClick={() => onRightTabChange('ai')}
              data-testid="side-tab-ai"
            >
              AI 编排
            </button>
          </div>

          <div className="side-body">
            {rightTab === 'params' ? (
              <ParamPanel
                nodeId={selectedNodeId}
                manifest={manifest}
                onAddPortToBoard={(nodeId, direction, port) => void addPortToBoard(nodeId, direction, port)}
                onEditPortOnCanvas={(nodeId, direction, port) => void editPortOnCanvas(nodeId, direction, port)}
                onChanged={() => void refreshManifest()}
              />
            ) : (
              <AiPanel
                draft={draft}
                versions={versions}
                onBoardReplaced={(board) => applyServerBoard(board)}
                onUndo={() => void undo()}
                onRollback={(version) => void rollback(version)}
                onImported={(board) => applyServerBoard(board)}
                onRefreshVersions={() => void refreshVersions()}
              />
            )}
          </div>
        </aside>
      </div>

      <CommDrawer open={drawerOpen} onClose={() => setDrawerOpen(false)} status={comm} onRefresh={() => void refreshComm()} />

      {editorCard && manifest ? (
        <CardEditorModal
          card={editorCard}
          manifest={manifest}
          onClose={() => setEditorCardId(null)}
          onSave={saveCard}
        />
      ) : null}
    </div>
  );
}
