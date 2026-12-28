/**
 * 看板 surface 存储：官方 MessageProcessor + 官方消息（createSurface / updateComponents / updateDataModel）。
 *
 * 前端不解析任何 A2UI 消息，全部交给官方处理器；这里只负责
 * 1) 整份重载（createSurface），2) 增量组件更新（updateComponents，卡片原地更新不重挂），
 * 3) 实时数据写入 /live（整块或按节点分片），
 * 4) 卡片 → 绑定节点索引与「未支持算子」提示快照（供 CardShell 读取）。
 */

import { MessageProcessor, type ActionPayload, type ProcessableMessage, type SurfaceModel, type ValidationConfig } from '@a2ui/web_core';
import type { ReactCatalogComponent } from '@a2ui/react';
import { boardCatalog } from './catalog';
import { asRecord, asString, nodeIdFromPath } from './values';
import { isStaleLive, liveSchemeEpoch, noteSchemeEpoch, schemeEpoch } from '../realtime/schemeEpoch';
import type { A2uiMessage, BoardComponent, LiveModel } from '../api/types';

export const BOARD_VALIDATION: ValidationConfig = {
  rootId: 'root',
  allowOrphanComponents: true,
  allowDanglingReferences: false,
  allowMissingRoot: false,
  allowUnknownElements: false,
  targetVersion: '1.0',
};

const LIVE_PATH = '/live';
/** 单次整块 /live 更新的体积上限，超过就按节点子树分片。 */
export const LIVE_SINGLE_UPDATE_LIMIT = 150_000;

/** 卡片绑定节点「未支持算子」提示快照；同一节点内容不变时对象引用保持稳定。 */
export interface NodeAlert {
  nodeId: string;
  opId: string;
  status: string;
  errorCode: string;
  message: string;
}

export interface BoardSurfaceOptions {
  surfaceId: string;
  onAction: (payload: ActionPayload) => void | Promise<void>;
  onError?: (message: string) => void;
}

/** 组件任意 `@path` 里绑定的节点 id。 */
function boundNodeId(component: BoardComponent): string | null {
  const stack: unknown[] = [component];
  while (stack.length > 0) {
    const current = stack.pop();
    if (Array.isArray(current)) {
      stack.push(...current);
      continue;
    }
    const record = asRecord(current);
    if (!record) continue;
    for (const [key, value] of Object.entries(record)) {
      if (key === '@path') {
        const nodeId = nodeIdFromPath(value);
        if (nodeId) return nodeId;
      } else {
        stack.push(value);
      }
    }
  }
  return null;
}

function alertOf(nodeId: string, raw: unknown, declaredUnsupported: boolean): NodeAlert | null {
  const meta = asRecord(asRecord(raw)?.meta);
  const status = meta ? asString(meta.status) : '';
  const errorCode = meta ? asString(meta.errorCode) : '';
  const error = meta ? asRecord(meta.error) : null;
  const message = error ? asString(error.message) : '';
  const unsupported = status === 'unsupported' || errorCode === 'UNSUPPORTED_OPERATOR' || message.includes('UNSUPPORTED_OPERATOR');
  if (!unsupported && !declaredUnsupported) return null;
  return {
    nodeId,
    opId: meta ? asString(meta.opId) : '',
    status: status || 'unsupported',
    errorCode: errorCode || 'UNSUPPORTED_OPERATOR',
    message,
  };
}

/**
 * 把仍带 URL 的图像值就地置为失效（与后端 `_expire_missing_frames` 同一语义）。
 * 方案切换会清空后端帧缓存，保留旧 URL 只会让 `<img>` 去请求必然 404 的地址。
 */
export function expireImageUrls(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(expireImageUrls);
  const record = asRecord(value);
  if (!record) return value;
  if (record.kind === 'image' && typeof record.imageId === 'string' && record.imageUrl) {
    return { ...record, imageUrl: null, expired: true };
  }
  const next: Record<string, unknown> = {};
  for (const [key, item] of Object.entries(record)) next[key] = expireImageUrls(item);
  return next;
}

export class BoardSurface {
  readonly surfaceId: string;

  private readonly processor: MessageProcessor<ReactCatalogComponent>;
  private readonly onError?: (message: string) => void;
  private readonly listeners = new Set<() => void>();
  private appliedComponents = new Map<string, string>();
  private appliedRaw = new Map<string, BoardComponent>();
  private appliedNodes = new Map<string, string>();
  private cardNodes = new Map<string, string>();
  private alerts = new Map<string, NodeAlert>();
  private unsupportedNodes = new Set<string>();
  private live: LiveModel | null = null;
  private snapshot: SurfaceModel<ReactCatalogComponent> | undefined = undefined;

  constructor(options: BoardSurfaceOptions) {
    this.surfaceId = options.surfaceId;
    this.onError = options.onError;
    this.processor = new MessageProcessor<ReactCatalogComponent>([boardCatalog()], options.onAction, {
      version: '1.0',
      validationConfig: BOARD_VALIDATION,
      errorHandler: (error) => this.onError?.(error.error.message),
    });
  }

  get surface(): SurfaceModel<ReactCatalogComponent> | undefined {
    return this.snapshot;
  }

  getSnapshot = (): SurfaceModel<ReactCatalogComponent> | undefined => this.snapshot;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  dispose(): void {
    this.listeners.clear();
    this.processor.dispose();
  }

  /** 卡片绑定的主节点 id；没有 `/live/nodes/...` 绑定时为 null。 */
  cardNodeId(componentId: string): string | null {
    return this.cardNodes.get(componentId) ?? null;
  }

  /** 节点「未支持算子」提示；支持或未命中时为 null。 */
  nodeAlert(nodeId: string): NodeAlert | null {
    return this.alerts.get(nodeId) ?? null;
  }

  /** 清单里 `supported=false` 的节点：尚未运行也提前给出提示。 */
  setUnsupportedNodes(nodeIds: Iterable<string>): void {
    this.unsupportedNodes = new Set(nodeIds);
    this.rebuildIndex();
    this.publishChange();
  }

  /** 整份重载：先删旧 surface，再把后端给的消息原样交给官方处理器。 */
  load(messages: A2uiMessage[]): void {
    this.appliedComponents = new Map();
    this.appliedRaw = new Map();
    this.appliedNodes = new Map();
    this.live = null;
    const usable = messages.filter((message) => this.acceptMessage(message));
    for (const message of usable) {
      const update = message.updateDataModel;
      if (update && (update.path ?? LIVE_PATH) === LIVE_PATH && update.value && typeof update.value === 'object') {
        this.live = update.value as LiveModel;
      }
    }
    this.run(() => {
      if (this.processor.getSurface(this.surfaceId)) {
        this.processor.processMessages([
          { version: '1.0', deleteSurface: { surfaceId: this.surfaceId } } as ProcessableMessage,
        ]);
      }
      this.processor.processMessages(usable as ProcessableMessage[]);
    });
    for (const message of usable) {
      for (const component of message.createSurface?.components ?? message.updateComponents?.components ?? []) {
        this.appliedComponents.set(component.id, JSON.stringify(component));
        this.appliedRaw.set(component.id, component);
      }
    }
    this.rebuildIndex();
    this.publishChange();
  }

  /**
   * 增量更新：只发送发生变化的组件，官方处理器原地更新，卡片不重挂。
   *
   * 官方 `updateComponents` 只能新增或覆盖、不能删除组件，所以一旦新列表少了任何
   * 已应用的 id（删卡/换卡），就必须整份重建 surface，否则被删的卡片会永远留在画布上。
   */
  applyComponents(components: BoardComponent[]): void {
    const ids = new Set(components.map((component) => component.id));
    for (const id of this.appliedComponents.keys()) {
      if (!ids.has(id)) {
        this.replaceComponents(components);
        return;
      }
    }
    const changed: BoardComponent[] = [];
    const next = new Map<string, string>();
    const nextRaw = new Map<string, BoardComponent>();
    for (const component of components) {
      const json = JSON.stringify(component);
      next.set(component.id, json);
      nextRaw.set(component.id, component);
      if (this.appliedComponents.get(component.id) !== json) changed.push(component);
    }
    this.appliedComponents = next;
    this.appliedRaw = nextRaw;
    if (changed.length > 0 && this.processor.getSurface(this.surfaceId)) {
      this.run(() =>
        this.processor.processMessages([
          { version: '1.0', updateComponents: { surfaceId: this.surfaceId, components: changed } } as ProcessableMessage,
        ]),
      );
    }
    this.rebuildIndex();
    this.publishChange();
  }

  /** 写入实时数据：小于阈值整块写 /live，否则按节点子树分片（同一节点的图像与状态原子到达）。 */
  applyLive(live: LiveModel): void {
    if (isStaleLive(live)) return;
    this.noteEpoch(live);
    this.writeLive(live);
  }

  /** 结构整体替换（新增/删除卡片等）时用：重建 surface 后把实时数据原样写回，避免整版闪空。 */
  replaceComponents(components: BoardComponent[]): void {
    const live = this.live;
    this.load([
      {
        version: '1.0',
        createSurface: { surfaceId: this.surfaceId, catalogId: boardCatalog().id, components },
      },
    ]);
    if (live) this.applyLive(live);
  }

  /** 方案切换后调用：立刻把已渲染的旧帧 URL 置为失效，避免 <img> 去请求已被后端清空的帧。 */
  expireLiveImages(): void {
    if (this.live) this.writeLive(expireImageUrls(this.live) as LiveModel);
  }

  /** 记录模型携带的方案代次；代次推进时整份重发节点分片，避免沿用上一代次的子树。 */
  private noteEpoch(live: LiveModel): void {
    const epoch = liveSchemeEpoch(live);
    if (epoch === null || epoch <= schemeEpoch()) return;
    noteSchemeEpoch(epoch);
    this.appliedNodes = new Map();
  }

  /** 整块 /live 消息里的旧代次数据整条丢弃，绝不让切换前的帧 URL 重新挂到卡片上。 */
  private acceptMessage(message: A2uiMessage): boolean {
    const update = message.updateDataModel;
    if (!update || (update.path ?? LIVE_PATH) !== LIVE_PATH || !update.value || typeof update.value !== 'object') {
      return true;
    }
    const live = update.value as LiveModel;
    if (isStaleLive(live)) return false;
    this.noteEpoch(live);
    return true;
  }

  private writeLive(live: LiveModel): void {
    this.live = live;
    if (!this.processor.getSurface(this.surfaceId)) {
      this.rebuildIndex();
      this.publishChange();
      return;
    }
    const size = JSON.stringify(live).length;
    if (size <= LIVE_SINGLE_UPDATE_LIMIT) {
      this.appliedNodes = new Map();
      this.run(() =>
        this.processor.processMessages([
          { version: '1.0', updateDataModel: { surfaceId: this.surfaceId, path: LIVE_PATH, value: live } } as ProcessableMessage,
        ]),
      );
      this.rebuildIndex();
      this.publishChange();
      return;
    }

    const messages: ProcessableMessage[] = [];
    const nodes = asRecord(live.nodes) ?? {};
    const seen = new Set<string>();
    for (const [nodeId, node] of Object.entries(nodes)) {
      const json = JSON.stringify(node);
      seen.add(nodeId);
      if (this.appliedNodes.get(nodeId) === json) continue;
      this.appliedNodes.set(nodeId, json);
      messages.push({
        version: '1.0',
        updateDataModel: { surfaceId: this.surfaceId, path: `${LIVE_PATH}/nodes/${nodeId}`, value: node },
      } as ProcessableMessage);
    }
    for (const nodeId of [...this.appliedNodes.keys()]) {
      if (!seen.has(nodeId)) this.appliedNodes.delete(nodeId);
    }
    for (const [key, value] of Object.entries(live)) {
      if (key === 'nodes') continue;
      messages.push({
        version: '1.0',
        updateDataModel: { surfaceId: this.surfaceId, path: `${LIVE_PATH}/${key}`, value },
      } as ProcessableMessage);
    }
    if (messages.length > 0) this.run(() => this.processor.processMessages(messages));
    this.rebuildIndex();
    this.publishChange();
  }

  private rebuildIndex(): void {
    const cardNodes = new Map<string, string>();
    for (const component of this.appliedRaw.values()) {
      const nodeId = boundNodeId(component);
      if (nodeId) cardNodes.set(component.id, nodeId);
    }
    this.cardNodes = cardNodes;

    const nodes = asRecord(this.live?.nodes) ?? {};
    const ids = new Set<string>([...Object.keys(nodes), ...this.unsupportedNodes]);
    const next = new Map<string, NodeAlert>();
    for (const nodeId of ids) {
      const alert = alertOf(nodeId, nodes[nodeId], this.unsupportedNodes.has(nodeId));
      if (!alert) continue;
      const previous = this.alerts.get(nodeId);
      next.set(nodeId, previous && JSON.stringify(previous) === JSON.stringify(alert) ? previous : alert);
    }
    this.alerts = next;
  }

  private run(action: () => void): void {
    try {
      action();
    } catch (error) {
      this.onError?.(error instanceof Error ? error.message : String(error));
    }
  }

  private publishChange(): void {
    this.snapshot = this.processor.getSurface(this.surfaceId);
    for (const listener of this.listeners) listener();
  }
}
