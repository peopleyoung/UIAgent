/**
 * 方案代次：切换方案会清空后端帧缓存，切换前取到的数据可能引用已经 404 的帧 URL。
 *
 * - `epoch` 是服务端代次的高水位：任何响应体或 `scheme.changed` 事件都会抬高它，
 *   代次落后的实时数据一律丢弃；
 * - `generation` 是本地失效计数：本端发起切换**之前**就 +1，让所有在途请求的结果作废
 *   （服务端事件可能晚于在途响应到达，只靠事件拦不住）。
 */

let epoch = 0;
let generation = 0;
const listeners = new Set<() => void>();

function notify(): void {
  for (const listener of [...listeners]) listener();
}

export function schemeEpoch(): number {
  return epoch;
}

export function schemeGeneration(): number {
  return generation;
}

/** 从 `/live` 数据模型里读出服务端方案代次；没有声明时返回 null（老数据一律放行）。 */
export function liveSchemeEpoch(live: unknown): number | null {
  const scheme = (live as { scheme?: unknown } | null | undefined)?.scheme;
  if (!scheme || typeof scheme !== 'object') return null;
  const value = (scheme as { epoch?: unknown }).epoch;
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

/** 抬高代次高水位；订阅者据此立刻清掉已渲染的旧帧 URL。 */
export function noteSchemeEpoch(value: unknown): void {
  const next = typeof value === 'number' && Number.isFinite(value) ? value : 0;
  if (next <= epoch) return;
  epoch = next;
  notify();
}

/** 代次落后于已知高水位的实时数据必须整批丢弃。 */
export function isStaleLive(live: unknown): boolean {
  const value = liveSchemeEpoch(live);
  return value !== null && value < epoch;
}

/** 作废所有在途请求的结果，并通知订阅者清掉已渲染的旧帧 URL。 */
export function invalidateScheme(): void {
  generation += 1;
  notify();
}

export function subscribeSchemeChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
