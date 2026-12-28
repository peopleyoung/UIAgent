/** 看板文档的纯函数工具：卡片 id、布局、绑定路径与增删改。 */

import type { BoardComponent, GridLayout, ManifestNode, PortSpec } from '../api/types';

export type PortDirection = 'inputs' | 'outputs' | 'intermediates';

export const DIRECTION_LABELS: Record<PortDirection, string> = {
  inputs: '输入',
  outputs: '输出',
  intermediates: '中间',
};

export const COLUMNS = 12;

const DEFAULT_SIZE: Record<string, { w: number; h: number }> = {
  VisionImage: { w: 4, h: 6 },
  RegionTable: { w: 6, h: 4 },
  KpiValue: { w: 4, h: 2 },
  OkNgLamp: { w: 4, h: 2 },
  TextValue: { w: 4, h: 2 },
  JsonValue: { w: 6, h: 4 },
  TrendChart: { w: 6, h: 3 },
  ActionButton: { w: 4, h: 2 },
};

export function bind(path: string): { '@path': string } {
  return { '@path': path };
}

export function portPath(nodeId: string, direction: PortDirection, portId: string): string {
  return `/live/nodes/${nodeId}/${direction}/${portId}`;
}

export function componentForValueType(valueType: string): string {
  switch (valueType) {
    case 'image':
    case 'gray_image':
      return 'VisionImage';
    case 'regions':
      return 'RegionTable';
    case 'boolean':
      return 'OkNgLamp';
    case 'number':
    case 'integer':
      return 'KpiValue';
    case 'string':
      return 'TextValue';
    default:
      return 'JsonValue';
  }
}

export function defaultSize(component: string): { w: number; h: number } {
  return DEFAULT_SIZE[component] ?? { w: 4, h: 2 };
}

/** 组件当前绑定属性能否直接吃下目标端口的 valueType。 */
export function componentAcceptsValueType(component: string, valueType: string): boolean {
  switch (component) {
    case 'VisionImage':
      return valueType === 'image' || valueType === 'gray_image';
    case 'RegionTable':
      return valueType === 'regions';
    case 'KpiValue':
      return valueType === 'number' || valueType === 'integer';
    case 'OkNgLamp':
      return valueType === 'boolean';
    case 'TextValue':
      return valueType === 'string';
    case 'TrendChart':
      return valueType === 'number' || valueType === 'integer' || valueType === 'json';
    case 'JsonValue':
      return valueType === 'json';
    default:
      return false;
  }
}

export function sanitizeId(value: string): string {
  return value.replace(/[^0-9A-Za-z_]/g, '_');
}

export function makeCardId(prefix: string, nodeId: string, portId: string, existing: Iterable<string>): string {
  const taken = new Set(existing);
  const base = `${sanitizeId(prefix)}_${sanitizeId(nodeId)}_${sanitizeId(portId)}`.replace(/^([0-9])/, '_$1');
  if (!taken.has(base)) return base;
  let index = 2;
  while (taken.has(`${base}_${index}`)) index += 1;
  return `${base}_${index}`;
}

export function cardsOf(components: BoardComponent[]): BoardComponent[] {
  return components.filter((component) => component.id !== 'root' && component.layout);
}

export function rootOf(components: BoardComponent[]): BoardComponent | undefined {
  return components.find((component) => component.id === 'root');
}

function overlaps(a: GridLayout, b: GridLayout): boolean {
  return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}

/** 找到第一个放得下的空位：按行扫描。 */
export function findSlot(components: BoardComponent[], w: number, h: number): GridLayout {
  const occupied = cardsOf(components).map((component) => component.layout as GridLayout);
  for (let y = 0; y < 400; y += 1) {
    for (let x = 0; x + w <= COLUMNS; x += 1) {
      const candidate = { x, y, w, h };
      if (!occupied.some((layout) => overlaps(candidate, layout))) return candidate;
    }
  }
  return { x: 0, y: 0, w, h };
}

/** 自动整理：按视觉顺序做货架式排布，保留每张卡片的宽高。 */
export function tidyLayout(components: BoardComponent[]): BoardComponent[] {
  const cards = cardsOf(components)
    .map((component, index) => ({ component, index }))
    .sort((a, b) => {
      const la = a.component.layout as GridLayout;
      const lb = b.component.layout as GridLayout;
      return la.y - lb.y || la.x - lb.x || a.index - b.index;
    });
  const layouts = new Map<string, GridLayout>();
  let x = 0;
  let y = 0;
  let rowHeight = 0;
  for (const { component } of cards) {
    const layout = component.layout as GridLayout;
    if (x + layout.w > COLUMNS) {
      x = 0;
      y += rowHeight;
      rowHeight = 0;
    }
    layouts.set(component.id, { x, y, w: layout.w, h: layout.h });
    x += layout.w;
    rowHeight = Math.max(rowHeight, layout.h);
  }
  return components.map((component) => {
    const layout = layouts.get(component.id);
    return layout ? { ...component, layout } : component;
  });
}

export function boardRows(components: BoardComponent[]): number {
  return cardsOf(components).reduce((max, component) => {
    const layout = component.layout as GridLayout;
    return Math.max(max, layout.y + layout.h);
  }, 0);
}

/** 卡片绑定的节点 id（从任意 @path 里取）。 */
export function nodeIdOfCard(component: BoardComponent): string | null {
  const stack: unknown[] = [component];
  while (stack.length > 0) {
    const current = stack.pop();
    if (Array.isArray(current)) {
      stack.push(...current);
      continue;
    }
    if (current && typeof current === 'object') {
      for (const [key, value] of Object.entries(current)) {
        if (key === '@path' && typeof value === 'string') {
          const match = /^\/live\/nodes\/([^/]+)\//.exec(value);
          if (match) return match[1];
        } else {
          stack.push(value);
        }
      }
    }
  }
  return null;
}

const PORT_PATH = /^\/live\/nodes\/([^/]+)\/(inputs|outputs|intermediates)\/([^/]+)/;

/** 卡片主绑定指向的节点、方向与端口（✎ 弹窗的默认选项）。 */
export function portRefOfCard(
  component: BoardComponent,
): { nodeId: string; direction: PortDirection; portId: string } | null {
  const stack: unknown[] = [component];
  while (stack.length > 0) {
    const current = stack.pop();
    if (Array.isArray(current)) {
      stack.push(...current);
      continue;
    }
    if (current && typeof current === 'object') {
      for (const [key, value] of Object.entries(current)) {
        if (key === '@path' && typeof value === 'string') {
          const match = PORT_PATH.exec(value);
          if (match) {
            return { nodeId: match[1], direction: match[2] as PortDirection, portId: match[3] };
          }
        } else {
          stack.push(value);
        }
      }
    }
  }
  return null;
}

/** 卡片上第一条实时绑定路径（全局变量、队列、趋势等非节点端口绑定也要能显示）。 */
export function firstBindingPath(component: BoardComponent): string | null {
  const stack: unknown[] = [component];
  while (stack.length > 0) {
    const current = stack.pop();
    if (Array.isArray(current)) {
      stack.push(...current);
      continue;
    }
    if (current && typeof current === 'object') {
      for (const [key, value] of Object.entries(current)) {
        if (key === '@path' && typeof value === 'string') return value;
        stack.push(value);
      }
    }
  }
  return null;
}

export function titleOfCard(component: BoardComponent): string {
  const raw = component.title ?? component.label;
  if (typeof raw === 'string') return raw;
  if (raw && typeof raw === 'object' && typeof (raw as { '@path'?: unknown })['@path'] === 'string') {
    return String((raw as { '@path': string })['@path']);
  }
  return component.id;
}

/** 把某个端口路径重新绑定到卡片的主数据属性上。 */
export function applyBinding(component: BoardComponent, path: string, nodeId: string): BoardComponent {
  switch (component.component) {
    case 'VisionImage':
      return {
        ...component,
        imageId: bind(`${path}/imageId`),
        imageUrl: bind(`${path}/imageUrl`),
        overlays: bind(`${path}/overlays`),
        status: bind(`/live/nodes/${nodeId}/meta/status`),
        verdict: bind(`/live/nodes/${nodeId}/meta/okNg`),
      };
    case 'RegionTable':
      return { ...component, rows: bind(path) };
    case 'KpiValue':
      return { ...component, value: bind(path) };
    case 'OkNgLamp':
      return { ...component, value: bind(path) };
    case 'TextValue':
      return { ...component, text: bind(path) };
    case 'JsonValue':
      return { ...component, value: bind(path) };
    case 'TrendChart':
      return { ...component, values: bind(path) };
    default:
      return component;
  }
}

export function portsOf(node: ManifestNode, direction: PortDirection): PortSpec[] {
  if (direction === 'inputs') return node.inputPorts;
  if (direction === 'outputs') return node.outputPorts;
  return node.intermediatePorts;
}

export function cardTitleOf(component: BoardComponent): string {
  const label = component.title ?? component.label;
  return typeof label === 'string' ? label : component.id;
}

/** VisionImage / RegionTable 用 title，其余组件用 label。 */
export function usesTitleProp(component: string): boolean {
  return component === 'VisionImage' || component === 'RegionTable';
}

/** 新增一张卡片并同步 root.children。 */
export function withCard(components: BoardComponent[], card: BoardComponent): BoardComponent[] {
  const exists = components.some((component) => component.id === card.id);
  const next = exists
    ? components.map((component) => (component.id === card.id ? card : component))
    : [...components, card];
  return syncChildren(next);
}

export function withoutCard(components: BoardComponent[], cardId: string): BoardComponent[] {
  return syncChildren(components.filter((component) => component.id !== cardId));
}

/** root.children 必须列出全部卡片 id；被删除的卡片不再出现。 */
export function syncChildren(components: BoardComponent[]): BoardComponent[] {
  const cardIds = cardsOf(components).map((component) => component.id);
  return components.map((component) => {
    if (component.id !== 'root') return component;
    const children = Array.isArray(component.children) ? (component.children as unknown[]) : [];
    const ordered = cardIds.filter((id) => children.includes(id));
    const extra = cardIds.filter((id) => !ordered.includes(id));
    return { ...component, children: [...ordered, ...extra] };
  });
}

/** 按端口生成一张新卡片（用于「+ 加到看板」）。 */
export function buildCardForPort(
  node: ManifestNode,
  direction: PortDirection,
  port: PortSpec,
  components: BoardComponent[],
): BoardComponent {
  const component = componentForValueType(port.valueType);
  const size = defaultSize(component);
  const layout = findSlot(components, size.w, size.h);
  const id = makeCardId(direction === 'outputs' ? 'out' : direction === 'inputs' ? 'in' : 'mid', node.id, port.id, components.map((item) => item.id));
  const path = portPath(node.id, direction, port.id);
  const title = `${node.displayName} · ${port.label || port.id}`;
  const base: BoardComponent = { id, component, layout };
  switch (component) {
    case 'VisionImage':
      return applyBinding({ ...base, title, showOverlays: true }, path, node.id);
    case 'RegionTable':
      return applyBinding({ ...base, title, maxRows: 20 }, path, node.id);
    case 'OkNgLamp':
      return applyBinding({ ...base, label: title }, path, node.id);
    case 'KpiValue':
      return applyBinding({ ...base, label: title, tone: 'neutral' }, path, node.id);
    case 'TextValue':
      return applyBinding({ ...base, label: title }, path, node.id);
    default:
      return applyBinding({ ...base, label: title, maxDepth: 3 }, path, node.id);
  }
}

/**
 * 端口类型与当前卡片组件不兼容时，按 valueType 换组件重绑：保留卡片 id / layout / 标题。
 * 动作按钮不绑定数据，无法映射时返回 null。
 */
export function rebindCard(
  card: BoardComponent,
  title: string,
  node: ManifestNode,
  direction: PortDirection,
  port: PortSpec,
): BoardComponent | null {
  if (card.component === 'ActionButton') return null;
  const component = componentForValueType(port.valueType);
  const path = portPath(node.id, direction, port.id);
  const base: BoardComponent = { id: card.id, component, layout: card.layout };
  switch (component) {
    case 'VisionImage':
      return applyBinding({ ...base, title, showOverlays: true }, path, node.id);
    case 'RegionTable':
      return applyBinding({ ...base, title, maxRows: 20 }, path, node.id);
    case 'OkNgLamp':
      return applyBinding({ ...base, label: title }, path, node.id);
    case 'KpiValue':
      return applyBinding({ ...base, label: title, tone: 'neutral' }, path, node.id);
    case 'TextValue':
      return applyBinding({ ...base, label: title }, path, node.id);
    default:
      return applyBinding({ ...base, label: title, maxDepth: 3 }, path, node.id);
  }
}
