/** 后端 REST 契约的 TypeScript 视图（字段名与 `docs/api-contract.md` 一致）。 */

export interface GridLayout {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface BoardComponent {
  id: string;
  component: string;
  layout?: GridLayout;
  [key: string]: unknown;
}

export interface BoardDocument {
  formatVersion: number;
  protocolVersion: string;
  catalogId: string;
  surfaceId: string;
  title: string;
  note: string;
  components: BoardComponent[];
  createdAt: number;
  updatedAt: number;
}

export interface BoardVersion {
  version: number;
  note: string;
  createdAt: number;
}

export interface BoardState {
  draft: BoardDocument | null;
  published: BoardDocument | null;
  updatedAt: number;
  versions: BoardVersion[];
}

export interface ValidationReport {
  ok: boolean;
  errors: Array<{ code?: string; message?: string; [key: string]: unknown }>;
  warnings: Array<{ code?: string; message?: string; [key: string]: unknown }>;
}

export interface PortSpec {
  id: string;
  label: string;
  valueType: string;
  description?: string;
}

export interface ParamSpec {
  key: string;
  label: string;
  type: string;
  default?: unknown;
  min?: number | null;
  max?: number | null;
  enumValues?: string[];
  description?: string;
  unit?: string | null;
}

export interface ManifestParam extends ParamSpec {
  recipeValue?: unknown;
  value?: unknown;
  overridden?: boolean;
  declared?: boolean;
}

export interface ResolvedEdge {
  sourceNodeId: string;
  declaredSourcePortId: string;
  sourcePortId: string;
  targetNodeId: string;
  targetPortId: string;
  fallback: boolean;
  note: string;
}

export interface ManifestNode {
  id: string;
  displayName: string;
  opId: string;
  contractVersion: number;
  recipeContractVersion: number;
  registryContractVersion: number | null;
  enabled: boolean;
  instanceNumber: number;
  supported: boolean;
  params: ManifestParam[];
  inputPorts: PortSpec[];
  outputPorts: PortSpec[];
  intermediatePorts: PortSpec[];
  layout: { x: number; y: number } | null;
  sourceOverride: string | null;
  edges: ResolvedEdge[];
}

export interface ExecutionConnection {
  id?: string;
  sourceNodeId: string;
  targetNodeId: string;
}

export interface ManifestFlow {
  id: string;
  name: string;
  nodeCount: number;
  nodes: ManifestNode[];
  executionConnections: ExecutionConnection[];
  order: string[];
  cyclic: string[];
  diagnostics: unknown[];
}

export interface ManifestQueue {
  id: string;
  name: string;
  cacheRows: number;
  asyncTrigger: boolean;
  triggerFlowIds: string[];
  columns: unknown[];
}

export interface ManifestGlobal {
  name: string;
  type: string;
  initialValue?: unknown;
  comment?: string;
}

export interface Manifest {
  schemaVersion: string;
  projectId: string;
  sourceName: string;
  sizeBytes: number;
  flows: ManifestFlow[];
  queues: ManifestQueue[];
  globals: ManifestGlobal[];
  devices: unknown[];
  receiveEvents: unknown[];
  sendEvents: unknown[];
  triggers: unknown[];
  diagnostics: unknown[];
}

export interface SchemeSummary {
  schemeId: string;
  name: string;
  loaded: boolean;
  /** 方案代次：每次导入/恢复都会加一并清空帧缓存，前端据此丢弃旧代次的数据。 */
  epoch: number;
  flows: number;
  nodes: number;
}

export interface OperatorDefinition {
  opId: string;
  contractVersion: number;
  displayName: string;
  description: string;
  paramsSchema: ParamSpec[];
  inputPorts: PortSpec[];
  outputPorts: PortSpec[];
  intermediatePorts: PortSpec[];
}

export interface NodeParams {
  nodeId: string;
  opId: string;
  displayName: string;
  recipeParams: Record<string, { type?: string; value?: unknown }>;
  overrides: Record<string, unknown>;
  schema: ParamSpec[];
}

export interface RunRecord {
  runId: string;
  schemeId: string;
  flowId: string;
  flowName: string;
  trigger: Record<string, unknown>;
  status: string;
  startedAt: number;
  finishedAt: number;
  durationMs: number;
  summary: { total: number; ok: number; ng: number; error: number; skipped: number; empty: number };
  nodes: unknown[];
  diagnostics: unknown[];
}

export interface BatchRunResult {
  batch: true;
  flowIds: string[];
  runs: RunRecord[];
  status: string;
  summary: Record<string, number>;
  trigger: Record<string, unknown>;
}

export interface ContinuousState {
  running: boolean;
  flows: string[];
  intervalMs?: number;
}

export interface ImagePortValue {
  kind: 'image';
  imageId: string;
  imageUrl: string;
  width: number;
  height: number;
  channels: number;
  overlays?: OverlayShape[];
}

export interface RegionsPortValue {
  kind: 'regions';
  count: number;
  truncated: boolean;
  items: Array<Record<string, unknown>>;
}

export interface OverlayShape {
  kind: 'rect' | 'polygon' | 'point' | 'label';
  x?: number;
  y?: number;
  w?: number;
  h?: number;
  points?: Array<[number, number]>;
  text?: string;
  tone?: 'ok' | 'ng' | 'info';
}

export interface QueueSnapshot {
  id: string;
  name: string;
  depth: number;
  cacheRows: number;
  asyncTrigger: boolean;
  triggerFlowIds: string[];
  columns: unknown[];
  pushed: number;
  taken: number;
  dropped: number;
}

export interface CommRecord {
  at?: number;
  source?: string;
  peer?: string;
  text?: string;
  [key: string]: unknown;
}

export interface TcpStatus {
  running: boolean;
  host: string;
  port: number;
  hostPort: number;
  connections: number;
  maxConnections: number;
  rejected: number;
  errors: number;
  startedAt: number;
  lastReceived: string | null;
  rx: CommRecord[];
  tx: CommRecord[];
}

export interface CommunicationStatus {
  tcp: TcpStatus;
  queues: QueueSnapshot[];
}

export interface AssetRoot {
  path: string;
  exists: boolean;
  imageCount: number;
  subdirCount: number;
}

export interface AssetBrowse {
  path: string;
  directories: Array<{ name: string; path: string; imageCount: number }>;
  imageCount: number;
  allowedRoots: string[];
}

export interface AiBoardResult {
  board: BoardDocument;
  validation: ValidationReport;
  attempts: number;
  llm: { statusCode: number; model: string; latencyMs: number; usage?: Record<string, number>; finishReason?: string } | null;
  source: 'rule' | 'llm';
  reply: string;
  appliedCount: number;
  diff?: { added: number; removed: number; changed: number; total: number; applied: number };
  unchanged?: boolean;
  saved?: { draft: boolean; validation?: ValidationReport; unchanged?: boolean };
}

export interface A2uiMessage {
  version: string;
  createSurface?: { surfaceId: string; catalogId?: string; components: BoardComponent[] };
  updateComponents?: { surfaceId: string; components: BoardComponent[] };
  updateDataModel?: { surfaceId: string; path?: string; value: unknown };
  deleteSurface?: { surfaceId: string };
}

export type LiveModel = Record<string, unknown>;
