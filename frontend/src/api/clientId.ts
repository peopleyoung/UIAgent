/** 标签页内稳定的客户端标识：写接口带 `X-Client-Id`，后端用它做回声抑制。 */

const STORAGE_KEY = 'uiagent.clientId';

let cached: string | null = null;

function randomId(): string {
  const cryptoRef = globalThis.crypto;
  if (cryptoRef && typeof cryptoRef.randomUUID === 'function') return cryptoRef.randomUUID();
  const bytes = new Uint8Array(16);
  if (cryptoRef && typeof cryptoRef.getRandomValues === 'function') {
    cryptoRef.getRandomValues(bytes);
  } else {
    for (let index = 0; index < bytes.length; index += 1) bytes[index] = Math.floor(Math.random() * 256);
  }
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
}

export function clientId(): string {
  if (cached) return cached;
  try {
    const stored = window.sessionStorage.getItem(STORAGE_KEY);
    if (stored) {
      cached = stored;
      return cached;
    }
    const created = randomId();
    window.sessionStorage.setItem(STORAGE_KEY, created);
    cached = created;
  } catch {
    cached = randomId();
  }
  return cached;
}
