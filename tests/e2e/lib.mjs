// E2E 共用工具：Playwright 装载、页面打开与断言收集。
import { createRequire } from 'node:module';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const require = createRequire('/home/hdzk/YangS01/RK3588-Plaform/');
export const { chromium } = require('playwright');

function cachedChromium() {
  if (process.env.UIAGENT_E2E_CHROMIUM) return process.env.UIAGENT_E2E_CHROMIUM;
  const root = path.join(os.homedir(), '.cache', 'ms-playwright');
  if (!fs.existsSync(root)) return null;
  const candidates = fs
    .readdirSync(root)
    .filter((name) => name.startsWith('chromium_headless_shell-'))
    .sort((a, b) => Number(b.split('-').pop()) - Number(a.split('-').pop()));
  for (const name of candidates) {
    const binary = path.join(root, name, 'chrome-headless-shell-linux64', 'chrome-headless-shell');
    if (fs.existsSync(binary)) return binary;
  }
  return null;
}

/** 优先用 Playwright 自带浏览器；本机没有对应版本时回退到缓存里已有的 chromium。 */
export async function launchBrowser() {
  try {
    return await chromium.launch({ headless: true });
  } catch (error) {
    const executablePath = cachedChromium();
    if (!executablePath) throw error;
    return chromium.launch({ headless: true, executablePath });
  }
}

export function parseArgs(defaults) {
  const args = { ...defaults };
  const argv = process.argv.slice(2);
  for (let index = 0; index < argv.length; index += 1) {
    const token = argv[index];
    if (!token.startsWith('--')) continue;
    const key = token.slice(2);
    const next = argv[index + 1];
    if (next === undefined || next.startsWith('--')) args[key] = true;
    else {
      args[key] = next;
      index += 1;
    }
  }
  return args;
}

export function parseViewport(value) {
  const [width, height] = String(value).split('x').map((item) => Number(item));
  if (!width || !height) throw new Error(`非法视口：${value}`);
  return { width, height };
}

export class Checker {
  constructor(label) {
    this.label = label;
    this.results = [];
  }

  async check(name, fn) {
    try {
      const detail = await fn();
      this.results.push({ name, ok: true, detail: detail ?? null });
      const suffix = detail === undefined || detail === null ? '' : ` — ${JSON.stringify(detail)}`;
      console.log(`  ✓ ${name}${suffix}`);
      return true;
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      this.results.push({ name, ok: false, error: message });
      console.log(`  ✗ ${name} — ${message}`);
      return false;
    }
  }

  get passed() {
    return this.results.filter((item) => item.ok).length;
  }

  get failed() {
    return this.results.filter((item) => !item.ok).length;
  }

  summary() {
    return { label: this.label, passed: this.passed, failed: this.failed, results: this.results };
  }
}

export function assert(condition, message) {
  if (!condition) throw new Error(message);
}

/** 打开页面并收集 pageerror / console.error / 失败响应 / WebSocket 记录。 */
export async function openPage(browser, base, viewport) {
  const context = await browser.newContext({ viewport });
  const page = await context.newPage();
  const pageErrors = [];
  const consoleErrors = [];
  const badResponses = [];
  const sockets = [];

  page.on('pageerror', (error) => pageErrors.push(String(error?.message ?? error)));
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  page.on('response', (response) => {
    if (response.status() >= 400) badResponses.push(`${response.status()} ${response.url()}`);
  });
  page.on('websocket', (socket) => {
    const record = { url: socket.url(), frames: [], closed: false, errors: [] };
    sockets.push(record);
    socket.on('framereceived', (frame) => record.frames.push(String(frame.payload)));
    socket.on('socketerror', (error) => record.errors.push(String(error)));
    socket.on('close', () => {
      record.closed = true;
    });
  });

  await page.goto(base, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="orchestration-page"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="board-scroll"] .board-grid', { state: 'attached', timeout: 30000 });
  return { context, page, pageErrors, consoleErrors, badResponses, sockets };
}

/** 网格外的滚动条和卡片的实际位置都要检查，避免 overflow:hidden 掩盖越界。 */
export async function assertBoardFits(page, testId = 'board-scroll') {
  const info = await page.getByTestId(testId).evaluate((canvas) => {
    const bounds = canvas.getBoundingClientRect();
    const rects = [...canvas.querySelectorAll('[data-card-id]')].map((card) => card.getBoundingClientRect());
    const clipped = rects.filter((r) => !r.width || !r.height || r.left < bounds.left ||
      r.right > bounds.right || r.top < bounds.top || r.bottom > bounds.bottom);
    const overlap = rects.some((a, i) => rects.slice(i + 1).some((b) =>
      a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom));
    return {
      cards: rects.length,
      clipped: clipped.length,
      overlap,
      scrollHeight: canvas.scrollHeight,
      clientHeight: canvas.clientHeight,
      pageHeight: document.documentElement.scrollHeight,
      viewportHeight: document.documentElement.clientHeight,
    };
  });
  assert(info.clientHeight > 0 && info.scrollHeight <= info.clientHeight, `画布高度异常 ${JSON.stringify(info)}`);
  assert(info.pageHeight <= info.viewportHeight, `整页溢出 ${JSON.stringify(info)}`);
  assert(!info.clipped && !info.overlap, `卡片越界或重叠 ${JSON.stringify(info)}`);
  return info;
}

export function writeReport(path, payload) {
  if (!path) return;
  fs.writeFileSync(path, `${JSON.stringify(payload, null, 2)}\n`, 'utf8');
}

export async function apiJson(base, path, init) {
  const response = await fetch(`${base}${path}`, init);
  const text = await response.text();
  let body = null;
  try {
    body = JSON.parse(text);
  } catch {
    body = text;
  }
  return { status: response.status, body };
}
