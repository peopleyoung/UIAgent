import { clientId } from './clientId';
import { invalidateScheme, liveSchemeEpoch, noteSchemeEpoch } from '../realtime/schemeEpoch';
import type {
  A2uiMessage,
  AiBoardResult,
  AssetBrowse,
  AssetRoot,
  BatchRunResult,
  BoardDocument,
  BoardState,
  BoardVersion,
  CommunicationStatus,
  ContinuousState,
  LiveModel,
  Manifest,
  NodeParams,
  OperatorDefinition,
  RunRecord,
  SchemeSummary,
  ValidationReport,
} from './types';

const BASE = '/api/v1';

export type ParamScope = 'none' | 'node' | 'flow' | 'scheme';

export interface NodeParamsResult {
  nodeId: string;
  overrides: Record<string, unknown>;
  scope: ParamScope;
  run?: RunRecord;
  runs?: RunRecord[];
  status?: string;
  summary?: Record<string, number>;
  fallback?: unknown;
  reusedUpstream?: string[];
}

export class ApiError extends Error {
  constructor(
    readonly code: string,
    message: string,
    readonly status: number,
    readonly details: unknown,
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const isForm = typeof FormData !== 'undefined' && init.body instanceof FormData;
  const response = await fetch(`${BASE}${path}`, {
    ...init,
    headers: {
      ...(isForm ? {} : { 'Content-Type': 'application/json' }),
      'X-Client-Id': clientId(),
      ...(init.headers ?? {}),
    },
  });
  if (!response.ok) {
    let payload: { code?: string; message?: string; details?: unknown } | null = null;
    try {
      payload = (await response.json()) as { code?: string; message?: string; details?: unknown };
    } catch {
      payload = null;
    }
    throw new ApiError(
      payload?.code ?? `HTTP_${response.status}`,
      payload?.message ?? response.statusText,
      response.status,
      payload?.details,
    );
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

function json(body: unknown): RequestInit {
  return { method: 'POST', body: JSON.stringify(body) };
}

/** 记录响应里的方案代次：代次推进说明帧缓存已被清空，订阅者会立刻清掉已渲染的旧帧 URL。 */
function withEpoch<T extends { epoch?: unknown }>(result: T): T {
  noteSchemeEpoch(result.epoch);
  return result;
}

export const api = {
  health: () =>
    request<{
      status: string;
      version: string;
      schemeLoaded: boolean;
      schemeId: string | null;
      schemeName: string | null;
      tcp: Record<string, unknown>;
      frames: number;
      llm: { configured: boolean; model: string; allowedHosts: string[] };
    }>('/health'),

  schemesCurrent: () => request<SchemeSummary>('/schemes/current').then(withEpoch),
  importScheme: (file: File) => {
    const form = new FormData();
    form.append('file', file);
    // 请求发出前就作废在途结果：切换完成前取到的 /state 与 /board/messages 仍然带着旧帧 URL。
    invalidateScheme();
    return request<{ schemeId: string; name: string; sourceName: string; flows: number; nodes: number; epoch: number }>(
      '/schemes/import',
      { method: 'POST', body: form },
    ).then(withEpoch);
  },
  examples: () => request<{ root: string; examples: { name: string; sizeBytes: number }[] }>('/examples'),
  importExample: (name: string) => {
    invalidateScheme();
    return request<{ schemeId: string; name: string; sourceName: string; flows: number; nodes: number; epoch: number }>(
      '/schemes/import-example',
      json({ name }),
    ).then(withEpoch);
  },
  restoreScheme: () => {
    invalidateScheme();
    return request<{ schemeId: string; restored: boolean; epoch: number }>('/schemes/restore', json({})).then(withEpoch);
  },
  exportScheme: (original = false) => request<Record<string, unknown>>(`/schemes/export?original=${original}`),

  manifest: () => request<Manifest>('/manifest'),
  operators: () => request<{ operators: OperatorDefinition[]; count: number }>('/operators'),

  run: (body: { mode?: 'node' | 'flow' | 'all' | 'batch'; flowId?: string; flowIds?: string[]; nodeId?: string; trigger?: Record<string, unknown> }) =>
    request<RunRecord | BatchRunResult>('/runs', json(body)),
  startContinuous: (body: { flowIds?: string[]; intervalMs?: number } = {}) =>
    request<ContinuousState>('/runs/continuous', json(body)),
  stopContinuous: () => request<ContinuousState>('/runs/continuous/stop', json({})),
  stopRuns: () => request<ContinuousState>('/runs/stop', json({})),
  recentRuns: (limit = 20) => request<{ runs: RunRecord[] }>(`/runs/recent?limit=${limit}`),
  latestRun: () => request<{ run: RunRecord | null }>('/runs/latest'),
  state: () =>
    request<{ live: LiveModel }>('/state').then((result) => {
      noteSchemeEpoch(liveSchemeEpoch(result.live));
      return result;
    }),
  stats: () => request<Record<string, unknown>>('/stats'),
  resetStats: () => request<Record<string, unknown>>('/stats/reset', json({})),

  nodeParams: (nodeId: string) => request<NodeParams>(`/nodes/${encodeURIComponent(nodeId)}/params`),
  saveNodeParams: (nodeId: string, values: Record<string, unknown>, scope: ParamScope = 'none') =>
    request<NodeParamsResult>(`/nodes/${encodeURIComponent(nodeId)}/params`, {
      method: 'POST',
      body: JSON.stringify({ values, scope }),
    }),
  nodeLatest: (nodeId: string) => request<Record<string, unknown>>(`/nodes/${encodeURIComponent(nodeId)}/latest`),
  resetNodeParams: (nodeId: string, keys?: string[]) =>
    request<{ nodeId: string; overrides: Record<string, unknown> }>(
      `/nodes/${encodeURIComponent(nodeId)}/params${keys && keys.length ? `?keys=${encodeURIComponent(keys.join(','))}` : ''}`,
      { method: 'DELETE' },
    ),

  assetRoots: () => request<{ roots: AssetRoot[] }>('/assets/roots'),
  browseAssets: (path: string) => request<AssetBrowse>(`/assets/browse?path=${encodeURIComponent(path)}`),
  setNodeSource: (nodeId: string, path: string) =>
    request<{ nodeId: string; sourcePath: string }>(`/nodes/${encodeURIComponent(nodeId)}/source`, {
      method: 'PUT',
      body: JSON.stringify({ path }),
    }),
  clearNodeSource: (nodeId: string) =>
    request<{ nodeId: string; sourcePath: string | null }>(`/nodes/${encodeURIComponent(nodeId)}/source`, {
      method: 'DELETE',
    }),

  board: () => request<BoardState>('/board'),
  boardPublished: () => request<{ published: BoardDocument | null; version: number }>('/board/published'),
  boardDraft: () => request<{ draft: BoardDocument | null; revision: number; updatedAt: number }>('/board/draft'),
  boardDefault: () => request<{ board: BoardDocument; validation: ValidationReport }>('/board/default', json({})),
  boardTemplate: () => request<{ board: BoardDocument; validation: ValidationReport }>('/board/template', json({})),
  saveDraft: (board: BoardDocument, recordHistory: boolean) =>
    request<{ board: BoardDocument; validation: ValidationReport; unchanged?: boolean; revision?: number }>('/board/draft', {
      method: 'PUT',
      body: JSON.stringify({ board, recordHistory }),
    }),
  validateBoard: (board: BoardDocument) =>
    request<ValidationReport>('/board/validate', { method: 'POST', body: JSON.stringify({ board }) }),
  publish: (note = '') => request<{ version: number; board: BoardDocument; validation: ValidationReport }>('/board/publish', json({ note })),
  undo: () =>
    request<{ board: BoardDocument; restoredFrom: string; remaining: number; hint: string; validation: ValidationReport }>(
      '/board/undo',
      json({}),
    ),
  rollback: (version: number) =>
    request<{ version: number; restoredFrom: number; board: BoardDocument }>('/board/rollback', json({ version })),
  boardVersions: () => request<{ versions: BoardVersion[] }>('/board/versions'),
  exportBoard: () => request<BoardDocument>('/board/export'),
  importBoard: (document: BoardDocument) => request<{ board: BoardDocument; validation: ValidationReport }>('/board/import', json({ document })),
  boardMessages: (source: 'auto' | 'draft' | 'published', surfaceId: string) =>
    request<{ messages: A2uiMessage[]; epoch: number }>(
      `/board/messages?source=${source}&surfaceId=${encodeURIComponent(surfaceId)}`,
    ).then(withEpoch),

  aiBoard: (body: {
    instruction: string;
    currentBoard?: BoardDocument | null;
    save?: boolean;
    history?: Array<{ role: 'user' | 'assistant'; content: string }>;
  }) => request<AiBoardResult>('/ai/board', json(body)),
  aiPing: (prompt = '只回复 OK 两个字符，不要解释。') => request<{ llm: Record<string, unknown>; content: string }>('/ai/ping', json({ prompt })),

  commStatus: () => request<CommunicationStatus>('/communication/status'),
  commSend: (text: string) => request<{ sent: boolean; recipients: number; bytes: number }>('/communication/send', json({ text })),
  commSimulate: (text: string) => request<{ accepted: boolean; text: string }>('/communication/simulate-receive', json({ text })),
};

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return error.message || error.code;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return String(error);
}

/** AI 编排失败时给用户看的中文说明：带错误码、尝试次数与末次失败摘要。 */
export function describeAiError(error: unknown): string {
  if (!(error instanceof ApiError)) return errorMessage(error);
  const details = (error.details ?? {}) as { attempts?: unknown; lastFailure?: unknown };
  const attempts = typeof details.attempts === 'number' ? `，已重试 ${details.attempts} 次` : '';
  const last = details.lastFailure ? `；最后一次失败：${describeFailure(details.lastFailure)}` : '';
  if (error.status === 502) {
    return `大模型网关调用失败（${error.code}${attempts}）：${error.message}${last}`;
  }
  if (error.status === 422) {
    return `大模型返回的看板未通过校验（${error.code}${attempts}）：${error.message}${last}`;
  }
  return `编排失败（${error.code}）：${error.message}${last}`;
}

function describeFailure(failure: unknown): string {
  if (typeof failure === 'string') return failure.slice(0, 200);
  if (failure && typeof failure === 'object') {
    const record = failure as { message?: unknown; code?: unknown; errors?: unknown };
    if (typeof record.message === 'string' && record.message) {
      return `${typeof record.code === 'string' ? `${record.code}：` : ''}${record.message}`.slice(0, 200);
    }
    if (Array.isArray(record.errors) && record.errors.length > 0) {
      const first = record.errors[0] as { code?: unknown; message?: unknown };
      const text = [first.code, first.message].filter((item) => typeof item === 'string').join('：');
      if (text) return text.slice(0, 200);
    }
    try {
      return JSON.stringify(failure).slice(0, 200);
    } catch {
      return '未知原因';
    }
  }
  return String(failure).slice(0, 200);
}
