import type { ReactA2uiComponentProps } from '@a2ui/react';
import type { GridLayout } from '../../api/types';
import { asNumber, asString } from '../values';
import { CardShell } from './CardShell';

export interface JsonValueProps {
  label?: unknown;
  value?: unknown;
  maxDepth?: unknown;
  layout?: GridLayout;
}

/** 超过深度的子树折叠成一句摘要，避免大对象把卡片撑爆。 */
export function clipJson(value: unknown, depth: number, maxDepth: number): unknown {
  if (depth >= maxDepth) {
    if (Array.isArray(value)) return `[… ${value.length} 项]`;
    if (value && typeof value === 'object') return `{… ${Object.keys(value).length} 项}`;
    return value;
  }
  if (Array.isArray(value)) return value.map((item) => clipJson(item, depth + 1, maxDepth));
  if (value && typeof value === 'object') {
    const result: Record<string, unknown> = {};
    for (const [key, item] of Object.entries(value)) result[key] = clipJson(item, depth + 1, maxDepth);
    return result;
  }
  return value;
}

export function JsonValueView({ props }: ReactA2uiComponentProps<JsonValueProps>) {
  const label = asString(props.label);
  const maxDepth = asNumber(props.maxDepth) ?? 3;
  const clipped = clipJson(props.value, 0, maxDepth);
  const text = props.value === null || props.value === undefined ? '—' : JSON.stringify(clipped, null, 2);
  return (
    <CardShell title={label} layout={props.layout} className="card-json">
      <pre className="json-value">{text}</pre>
    </CardShell>
  );
}
