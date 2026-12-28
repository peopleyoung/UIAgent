/** 已解析属性值的窄化工具：官方绑定解析后可能是任意 JSON 值。 */

export function asString(value: unknown, fallback = ''): string {
  if (value === null || value === undefined) return fallback;
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return fallback;
}

export function asNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
}

export function asBoolean(value: unknown): boolean | null {
  if (typeof value === 'boolean') return value;
  if (typeof value === 'number') return value !== 0;
  if (typeof value === 'string') {
    const text = value.trim().toLowerCase();
    if (['true', '1', 'ok', 'yes'].includes(text)) return true;
    if (['false', '0', 'ng', 'no'].includes(text)) return false;
  }
  return null;
}

export function asArray(value: unknown): unknown[] {
  if (Array.isArray(value)) return value;
  if (value && typeof value === 'object' && Array.isArray((value as { items?: unknown[] }).items)) {
    return (value as { items: unknown[] }).items;
  }
  return [];
}

export function asRecord(value: unknown): Record<string, unknown> | null {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return null;
}

export function formatScalar(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'number') {
    return Number.isInteger(value) ? String(value) : value.toFixed(3).replace(/\.?0+$/, '');
  }
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'string') return value;
  return JSON.stringify(value);
}

export function formatPoint(value: unknown): string {
  if (Array.isArray(value)) {
    return value.map((item) => (typeof item === 'number' ? Math.round(item * 100) / 100 : String(item))).join(', ');
  }
  return formatScalar(value);
}

export function nodeIdFromPath(path: unknown): string | null {
  if (typeof path !== 'string') return null;
  const match = /^\/live\/nodes\/([^/]+)\//.exec(path);
  return match ? match[1] : null;
}

export function bindingPathOf(value: unknown): string | null {
  if (value && typeof value === 'object' && typeof (value as { '@path'?: unknown })['@path'] === 'string') {
    return (value as { '@path': string })['@path'];
  }
  return null;
}
