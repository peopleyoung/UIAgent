// 功能与闭环验收：参数重跑、图像目录、加卡片、拖拽缩放、✎/⚙、队列与真实 TCP、
// AI 规则与真实 LLM、发布与生产模式、未支持算子配方、后端重启持久化。
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { Checker, assert, assertBoardFits, launchBrowser, openPage, parseArgs, parseViewport, writeReport, apiJson } from './lib.mjs';

const args = parseArgs({
  base: 'http://localhost:5188',
  viewport: '1920x1080',
  shots: '',
  report: '',
  tcpHost: 'localhost',
  tcpPort: '15088',
  wsHost: 'localhost',
  wsPort: '5188',
  workdir: '/home/hdzk/YangS01/UIAgent',
  recipe: '/home/hdzk/YangS01/UIAgent/examples/02_定子_全局触发_TCP_算法示例版.improject',
  llm: '1',
  llmTimeout: '400000',
  restart: '1',
});

const viewport = parseViewport(args.viewport);
const base = String(args.base).replace(/\/$/, '');
const shotsDir = args.shots ? String(args.shots) : '';
const here = path.dirname(new URL(import.meta.url).pathname);
const label = `${base} @ ${viewport.width}x${viewport.height}`;
const llmEnabled = String(args.llm) !== '0';
const llmTimeoutMs = Number(args.llmTimeout) > 0 ? Number(args.llmTimeout) : 400000;
const restartEnabled = String(args.restart) !== '0';
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'uiagent-e2e-'));

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function api(pathname, init) {
  return apiJson(base, pathname, init);
}

async function boardState() {
  const { body } = await api('/api/v1/board');
  return body;
}

/** 触发动作前先记住全部已知 runId，之后只认差集，避免并发运行时认错旧记录。 */
async function knownRunIds(limit = 50) {
  const { body } = await api(`/api/v1/runs/recent?limit=${limit}`);
  return new Set((body?.runs ?? []).map((item) => item.runId));
}

async function waitForNewRun(known, flowId, timeoutMs = 30000) {
  return waitFor(async () => {
    const { body } = await api('/api/v1/runs/recent?limit=50');
    const runs = body?.runs ?? [];
    return runs.find((item) => !known.has(item.runId) && (!flowId || item.flowId === flowId)) ?? null;
  }, timeoutMs);
}

async function liveNode(nodeId) {
  const { body } = await api('/api/v1/state');
  return body?.live?.nodes?.[nodeId] ?? null;
}

/** 卡片主绑定指向的输出端口 id（用于等图像切换到新 imageId）。 */
function boundOutputPort(card, nodeId) {
  const match = new RegExp(`/live/nodes/${nodeId}/outputs/([^/"]+)`).exec(JSON.stringify(card));
  return match ? match[1] : null;
}

function cardsOf(boardDoc) {
  return (boardDoc?.components ?? []).filter((item) => item.id !== 'root');
}

function layoutOf(boardDoc, cardId) {
  return cardsOf(boardDoc).find((item) => item.id === cardId)?.layout ?? null;
}

function occupiedCells(boardDoc, ignoreId) {
  const cells = new Set();
  for (const card of cardsOf(boardDoc)) {
    if (card.id === ignoreId || !card.layout) continue;
    for (let dx = 0; dx < card.layout.w; dx += 1) {
      for (let dy = 0; dy < card.layout.h; dy += 1) cells.add(`${card.layout.x + dx}:${card.layout.y + dy}`);
    }
  }
  return cells;
}

function freeSlots(boardDoc, width, height, ignoreId) {
  const cells = occupiedCells(boardDoc, ignoreId);
  const slots = [];
  for (let y = 0; y <= 24 - height; y += 1) {
    for (let x = 0; x <= 12 - width; x += 1) {
      let ok = true;
      for (let dx = 0; dx < width && ok; dx += 1) {
        for (let dy = 0; dy < height && ok; dy += 1) {
          if (cells.has(`${x + dx}:${y + dy}`)) ok = false;
        }
      }
      if (ok) slots.push({ x, y });
    }
  }
  return slots;
}

async function waitFor(predicate, timeoutMs = 20000, stepMs = 400) {
  const deadline = Date.now() + timeoutMs;
  let lastError = null;
  while (Date.now() < deadline) {
    try {
      const value = await predicate();
      if (value) return value;
    } catch (error) {
      lastError = error;
    }
    await sleep(stepMs);
  }
  throw new Error(`等待超时${lastError ? `：${lastError.message ?? lastError}` : ''}`);
}

async function shot(page, name) {
  if (!shotsDir) return null;
  fs.mkdirSync(shotsDir, { recursive: true });
  const file = path.join(shotsDir, name);
  await page.screenshot({ path: file });
  return file;
}

const checker = new Checker(label);
const browser = await launchBrowser();
const { page, context, pageErrors, consoleErrors, badResponses } = await openPage(browser, base, viewport);

async function selectNode(nodeId) {
  await page.waitForFunction(
    (id) => [...(document.querySelector('[data-testid="param-node-select"]')?.options ?? [])].some((option) => option.value === id),
    nodeId,
    { timeout: 30000 },
  );
  await page.selectOption('[data-testid="param-node-select"]', nodeId);
}

let aiFailure = null;
page.on('dialog', (dialog) => {
  dialog.accept().catch(() => {});
});
page.on('response', async (response) => {
  if (!response.url().includes('/api/v1/ai/board') || response.status() < 400) return;
  try {
    aiFailure = `${response.status()} ${(await response.text()).slice(0, 1500)}`;
  } catch {
    aiFailure = `${response.status()}（响应体读取失败）`;
  }
});

const manifest = (await api('/api/v1/manifest')).body;
const weldFlow = manifest.flows.find((flow) => flow.name === '焊接面');
const binarizationNode = weldFlow.nodes.find((node) => node.opId === 'indusmind.binarization');
const regionNode = weldFlow.nodes.find((node) => node.opId === 'indusmind.region-display');
const imageLoadNode = weldFlow.nodes.find((node) => node.opId === 'indusmind.image-load');
const originalSource = imageLoadNode.sourceOverride ?? null;
let draft = (await boardState()).draft;
const visionCard = cardsOf(draft).find(
  (card) => card.component === 'VisionImage' && JSON.stringify(card).includes(regionNode.id),
);
assert(visionCard, '默认看板里没有绑定焊接面区域显示的 VisionImage 卡片');
const visionPortId = boundOutputPort(visionCard, regionNode.id);
assert(visionPortId, 'VisionImage 卡片没有绑定到输出端口');

await checker.check('通过节点下拉框选择「二值化」→ 参数面板出现 threshold', async () => {
  await selectNode(binarizationNode.id);
  await page.waitForSelector('[data-testid="param-form"]');
  await page.waitForSelector('#param-threshold');
  const info = await page.evaluate(() => ({
    name: document.querySelector('.panel-node-name')?.textContent ?? '',
    op: document.querySelector('.panel-node-op')?.textContent ?? '',
    threshold: document.querySelector('#param-threshold').value,
  }));
  assert(info.op === 'indusmind.binarization', `节点算子应为 binarization，实际 ${info.op}`);
  return info;
});

let rerunRunId = '';
let beforeImageId = null;
await checker.check('修改参数并「应用并重跑」→ 产生新运行', async () => {
  const known = await knownRunIds();
  beforeImageId = (await liveNode(regionNode.id))?.outputs?.[visionPortId]?.imageId ?? null;
  await page.selectOption('#param-method', 'manual');
  await page.fill('#param-threshold', '128');
  await page.click('[data-testid="param-apply-rerun"]');
  const run = await waitForNewRun(known, weldFlow.id, 30000);
  rerunRunId = run.runId;
  const params = (await api(`/api/v1/nodes/${binarizationNode.id}/params`)).body;
  assert(params.overrides.threshold === 128, `阈值覆盖未落库：${JSON.stringify(params.overrides)}`);
  return { runId: run.runId, status: run.status, overrides: params.overrides, beforeImageId };
});

let paramImageShot = null;
await checker.check('重跑后看板图像切到新 imageId 且 naturalWidth > 0', async () => {
  await page.waitForSelector(`[data-card-id="${visionCard.id}"]`);
  await page.waitForFunction(
    ({ id, previous }) => {
      const img = document.querySelector(`[data-card-id="${id}"] img.vision-img`);
      return Boolean(img && img.complete && img.naturalWidth > 0 && img.dataset.imageId && img.dataset.imageId !== previous);
    },
    { id: visionCard.id, previous: beforeImageId },
    { timeout: 30000 },
  );
  const info = await page.evaluate((id) => {
    const img = document.querySelector(`[data-card-id="${id}"] img.vision-img`);
    return {
      cardId: id,
      imageId: img.dataset.imageId,
      naturalWidth: img.naturalWidth,
      naturalHeight: img.naturalHeight,
      src: img.getAttribute('src'),
    };
  }, visionCard.id);
  assert(info.naturalWidth > 0, '图像自然宽度为 0');
  assert(info.imageId !== beforeImageId, `图像仍是旧 imageId：${info.imageId}`);
  paramImageShot = await shot(page, 'm2-param-image-load.png');
  return { ...info, beforeImageId };
});

await checker.check('「重置」→ 参数恢复配方默认值', async () => {
  await selectNode(binarizationNode.id);
  await page.waitForSelector('#param-threshold');
  await page.click('.panel-actions.is-sticky button:has-text("重置")');
  const params = await waitFor(async () => {
    const body = (await api(`/api/v1/nodes/${binarizationNode.id}/params`)).body;
    return Object.keys(body.overrides).length === 0 ? body : null;
  }, 20000);
  const expected = String(params.recipeParams.threshold.value);
  await page.waitForFunction(
    (value) => document.querySelector('#param-threshold')?.value === value,
    expected,
    { timeout: 15000 },
  );
  const shown = await page.inputValue('#param-threshold');
  assert(shown === expected, `界面阈值未恢复：${shown}`);
  return { overrides: params.overrides, threshold: shown };
});

await checker.check('图像目录浏览弹窗 → 选择目录后写回节点来源', async () => {
  await selectNode(imageLoadNode.id);
  await page.waitForSelector('[data-testid="source-current"]');
  await page.click('button:has-text("选择图像目录")');
  await page.waitForSelector('[data-testid="asset-root"]');
  await page.locator('[data-testid="asset-root"]', { hasText: '/data/images' }).first().click();
  await page.waitForSelector('[data-testid="asset-dir"]');
  const target = page.locator('[data-testid="asset-dir"]', { hasText: 'weld_surface_soft_data_input' }).first();
  await target.click();
  await page.waitForSelector('.asset-browse');
  await page.click('.asset-actions button:has-text("选择此目录")');
  const chosen = '/data/images/weld_surface_soft_data_input';
  await waitFor(async () => {
    const body = (await api('/api/v1/manifest')).body;
    const node = body.flows.flatMap((flow) => flow.nodes).find((item) => item.id === imageLoadNode.id);
    return node?.sourceOverride === chosen ? node : null;
  }, 20000);
  // 面板靠 source.changed 事件刷新，接口先落库、界面稍后才更新，所以要轮询界面文本。
  const shown = await waitFor(async () => {
    const text = (await page.textContent('[data-testid="source-current"]'))?.trim();
    return text === chosen ? text : null;
  }, 20000);
  assert(shown === chosen, `来源显示未更新：${shown}`);
  await page.waitForSelector('.modal-backdrop', { state: 'detached', timeout: 15000 });
  return { source: chosen };
});

let addedCardId = '';
await checker.check('端口「+ 加到看板」→ 新卡片出现并落库', async () => {
  const before = cardsOf((await boardState()).draft).map((card) => card.id);
  await page.locator('.port-add').first().click();
  const after = await waitFor(async () => {
    const now = cardsOf((await boardState()).draft).map((card) => card.id);
    const added = now.filter((id) => !before.includes(id));
    return added.length === 1 ? added[0] : null;
  }, 20000);
  addedCardId = after;
  await page.waitForSelector(`[data-card-id="${addedCardId}"]`);
  await assertBoardFits(page);
  return { cardId: addedCardId, total: before.length + 1 };
});

async function gridMetrics() {
  return page.evaluate(() => {
    const grid = document.querySelector('.board-grid');
    const rect = grid.getBoundingClientRect();
    const columns = Number(grid.dataset.columns ?? '12');
    const rowHeight = Number(grid.dataset.rowHeight ?? '96');
    const gap = 10;
    return {
      columns,
      rowHeight,
      gap,
      colWidth: (rect.width - gap * (columns - 1)) / columns,
      gridTop: rect.top,
      gridLeft: rect.left,
      gridWidth: rect.width,
      viewportWidth: window.innerWidth,
      viewportHeight: window.innerHeight,
    };
  });
}

async function dragHandle(cardId, selector, dx, dy, offsetX = 24) {
  const handle = page.locator(`[data-card-id="${cardId}"] ${selector}`);
  const box = await handle.boundingBox();
  const startX = box.x + Math.min(offsetX, box.width / 2);
  const startY = box.y + box.height / 2;
  await page.mouse.move(startX, startY);
  await page.mouse.down();
  await page.mouse.move(startX + dx / 2, startY + dy / 2, { steps: 6 });
  await page.mouse.move(startX + dx, startY + dy, { steps: 6 });
  return { startX, startY };
}

let movedCardId = '';
await checker.check('拖拽卡片 → 占位与行列徽标 → 去抖保存后落库', async () => {
  draft = (await boardState()).draft;
  const candidates = cardsOf(draft)
    .filter((card) => card.layout)
    .sort((a, b) => a.layout.w * a.layout.h - b.layout.w * b.layout.h);

  let plan = null;
  for (const card of candidates) {
    const metrics = await gridMetrics();
    const box = await page.locator(`[data-card-id="${card.id}"] .card-head`).boundingBox();
    const startX = box.x + Math.min(24, box.width / 2);
    const startY = box.y + box.height / 2;
    for (const slot of freeSlots(draft, card.layout.w, card.layout.h, card.id)) {
      const dCols = slot.x - card.layout.x;
      const dRows = slot.y - card.layout.y;
      if (dCols === 0 && dRows === 0) continue;
      const dx = dCols * (metrics.colWidth + metrics.gap);
      const dy = dRows * (metrics.rowHeight + metrics.gap);
      const endX = startX + dx;
      const endY = startY + dy;
      if (endX < 8 || endX > metrics.viewportWidth - 8 || endY < 8 || endY > metrics.viewportHeight - 8) continue;
      const score = Math.abs(dx) + Math.abs(dy);
      if (!plan || score < plan.score) plan = { card, slot, dx, dy, score };
    }
    if (plan) break;
  }
  assert(plan, '没有找到可用的空位执行拖拽');

  movedCardId = plan.card.id;
  await dragHandle(movedCardId, '.card-head', plan.dx, plan.dy);

  const during = await page.evaluate((id) => ({
    placeholder: document.querySelectorAll('.board-placeholder').length,
    badge: document.querySelector(`[data-card-id="${id}"] .card-badge`)?.textContent ?? '',
    dragging: document.querySelector(`[data-card-id="${id}"]`).className.includes('is-dragging'),
  }), movedCardId);
  assert(during.placeholder === 1, `拖拽期间占位数量应为 1，实际 ${during.placeholder}`);
  assert(/列 \d+, 行 \d+/.test(during.badge), `徽标文案异常：${during.badge}`);
  await page.mouse.up();

  const expected = { ...plan.card.layout, x: plan.slot.x, y: plan.slot.y };
  const saved = await waitFor(async () => {
    const now = layoutOf((await boardState()).draft, movedCardId);
    return now && now.x === expected.x && now.y === expected.y ? now : null;
  }, 15000);
  await assertBoardFits(page);
  return { cardId: movedCardId, badge: during.badge, layout: saved };
});

await checker.check('缩放卡片 → 尺寸变化并落库', async () => {
  const current = layoutOf((await boardState()).draft, movedCardId);
  const cells = occupiedCells((await boardState()).draft, movedCardId);
  const options = [
    { dw: 1, dh: 0 },
    { dw: 0, dh: 1 },
    { dw: 1, dh: 1 },
    { dw: -1, dh: 0 },
    { dw: 0, dh: -1 },
  ];
  let plan = null;
  for (const option of options) {
    const w = current.w + option.dw;
    const h = current.h + option.dh;
    if (w < 1 || w > 12 || h < 1 || h > 24 || current.x + w > 12) continue;
    let free = true;
    for (let dx = 0; dx < w && free; dx += 1) {
      for (let dy = 0; dy < h && free; dy += 1) {
        if (cells.has(`${current.x + dx}:${current.y + dy}`)) free = false;
      }
    }
    if (free) {
      plan = { ...option, w, h };
      break;
    }
  }
  assert(plan, '没有可用的缩放方向');

  const metrics = await gridMetrics();
  const dx = plan.dw * (metrics.colWidth + metrics.gap);
  const dy = plan.dh * (metrics.rowHeight + metrics.gap);
  await dragHandle(movedCardId, '.card-resize', dx, dy, 2);
  const badge = await page.evaluate(
    (id) => document.querySelector(`[data-card-id="${id}"] .card-badge`)?.textContent ?? '',
    movedCardId,
  );
  assert(/· \d+×\d+/.test(badge), `缩放徽标异常：${badge}`);
  await page.mouse.up();

  const saved = await waitFor(async () => {
    const now = layoutOf((await boardState()).draft, movedCardId);
    return now && now.w === plan.w && now.h === plan.h ? now : null;
  }, 15000);
  await assertBoardFits(page);
  return { cardId: movedCardId, badge, layout: saved };
});

await checker.check('✎ 修改标题 → 保存后刷新仍然生效', async () => {
  const title = '产品总数（E2E 验收）';
  await page.locator(`[data-card-id="${movedCardId}"] .card-tool[aria-label="编辑卡片"]`).click();
  await page.waitForSelector('[data-testid="card-editor"]');
  await page.fill('[data-testid="card-title-input"]', title);
  await page.click('[data-testid="card-save"]');
  await page.waitForSelector('[data-testid="card-editor"]', { state: 'detached' });
  const shown = await page.textContent(`[data-card-id="${movedCardId}"] .card-title`);
  assert(shown.trim() === title, `卡片标题未更新：${shown}`);
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="orchestration-page"]');
  await page.waitForSelector(`[data-card-id="${movedCardId}"]`);
  const afterReload = await page.textContent(`[data-card-id="${movedCardId}"] .card-title`);
  assert(afterReload.trim() === title, `刷新后标题丢失：${afterReload}`);
  return { title };
});

await checker.check('⚙ 跳转到该卡片绑定的节点参数', async () => {
  await page.click('[data-testid="side-tab-ai"]');
  await page.locator(`[data-card-id="${visionCard.id}"] .card-tool[aria-label="节点参数"]`).click();
  await page.waitForSelector('[data-testid="param-form"]');
  const info = await page.evaluate(() => ({
    active: document.querySelector('[data-testid="side-tab-params"]').className.includes('is-active'),
    node: document.querySelector('.panel-node-name')?.textContent ?? '',
    selected: document.querySelector('[data-testid="param-node-select"]').value,
  }));
  assert(info.active, '右侧页签没有切到节点参数');
  assert(info.node.length > 0, '参数面板没有显示节点');
  const bound = manifest.flows.flatMap((flow) => flow.nodes).find((node) => node.id === info.selected);
  assert(bound?.displayName === info.node && JSON.stringify(visionCard).includes(`/live/nodes/${info.selected}/`), '下拉框未同步卡片绑定节点');
  return info;
});

let drawerShot = null;
await checker.check('队列与通信抽屉 → TCP 卡片显示局域网地址', async () => {
  await page.click('[data-testid="open-comm"]');
  await page.waitForSelector('[data-testid="comm-drawer"]');
  const info = await page.evaluate(() => ({
    lan: document.querySelector('[data-testid="tcp-lan"]').textContent.trim(),
    inner: document.querySelector('.tcp-line')?.textContent.trim() ?? '',
    queues: document.querySelectorAll('[data-queue-id]').length,
  }));
  assert(info.lan.includes(`:${args.tcpPort}`), `局域网地址端口不符：${info.lan}`);
  assert(info.inner.includes('0.0.0.0:5000'), `容器内端口不符：${info.inner}`);
  assert(info.queues >= 1, '抽屉里没有队列');
  return info;
});

await checker.check('真实 socket 发送 weld_surface,trigger → RX 记录 + 新运行 + 收到 send-data 载荷', async () => {
  const known = await knownRunIds();
  const output = execFileSync(
    'python3',
    [path.join(here, 'tcp_trigger.py'), '--host', String(args.tcpHost), '--port', String(args.tcpPort), '--text', 'weld_surface,trigger', '--read-seconds', '12'],
    { encoding: 'utf8', timeout: 60000 },
  );
  const result = JSON.parse(output);
  assert(result.error === null, `socket 出错：${result.error}`);
  assert(result.received.length >= 1, '没有收到任何广播载荷');

  const status = (await api('/api/v1/communication/status')).body;
  assert(status.tcp.rx.some((item) => item.text === 'weld_surface,trigger'), 'RX 记录里没有触发行');
  assert(status.tcp.tx.some((item) => item.recipients >= 1 && item.text.length > 0), 'TX 记录里没有带接收方的载荷');

  const run = await waitForNewRun(known, weldFlow.id, 20000);

  await page.waitForFunction(
    () => document.querySelector('[data-testid="tcp-rx"]').textContent.includes('weld_surface,trigger'),
    null,
    { timeout: 15000 },
  );
  drawerShot = await shot(page, 'm2-queue-tcp-drawer.png');
  return {
    received: result.received,
    runId: run.runId,
    trigger: run.trigger,
    tx: status.tcp.tx.slice(-1)[0],
  };
});

await checker.check('模拟接收按钮 → 写入 RX 记录', async () => {
  await page.click('[data-simulate="crown_surface,trigger"]');
  const record = await waitFor(async () => {
    const status = (await api('/api/v1/communication/status')).body;
    return status.tcp.rx.find((item) => item.text === 'crown_surface,trigger') ?? null;
  }, 15000);
  return { text: record.text, source: record.source };
});

await checker.check('WebSocket Origin 三态（Python 原生 socket）', async () => {
  const output = execFileSync(
    'python3',
    [
      path.join(here, 'ws_origin.py'),
      '--host',
      String(args.wsHost),
      '--port',
      String(args.wsPort),
      '--same-origin',
      `http://${args.wsHost}:${args.wsPort}`,
    ],
    { encoding: 'utf8', timeout: 60000 },
  );
  const results = JSON.parse(output);
  assert(results[0].accepted && results[0].hello, `无 Origin 应放行：${JSON.stringify(results[0])}`);
  assert(results[1].accepted && results[1].hello, `同源应放行：${JSON.stringify(results[1])}`);
  assert(!results[2].accepted, `跨源应拒绝：${JSON.stringify(results[2])}`);
  return results;
});

await checker.check('WebSocket Origin 三态（Node 原生 net）', async () => {
  const output = execFileSync(
    process.execPath,
    [
      path.join(here, 'ws_origin.mjs'),
      '--host',
      String(args.wsHost),
      '--port',
      String(args.wsPort),
      '--same-origin',
      `http://${args.wsHost}:${args.wsPort}`,
    ],
    { encoding: 'utf8', timeout: 60000 },
  );
  const results = JSON.parse(output);
  assert(results[0].accepted && results[0].hello, `无 Origin 应放行：${JSON.stringify(results[0])}`);
  assert(results[1].accepted && results[1].hello, `同源应放行：${JSON.stringify(results[1])}`);
  assert(!results[2].accepted, `跨源应拒绝：${JSON.stringify(results[2])}`);
  return results;
});

await page.click('[data-testid="comm-drawer"] .modal-close');

let aiShot = null;
await checker.check('AI 规则指令 → 规则编排回执并新增卡片', async () => {
  await page.click('[data-testid="side-tab-ai"]');
  const before = cardsOf((await boardState()).draft).map((card) => card.id);
  await page.fill('.ai-composer textarea', '把焊接面的区域数量加到看板');
  await page.click('.ai-composer button.is-primary');
  await page.waitForSelector('[data-testid="ai-receipt"]', { timeout: 60000 });
  const receipt = await page.locator('[data-testid="ai-receipt"]').last().innerText();
  assert(receipt.includes('规则编排'), `回执不是规则编排：${receipt}`);
  const after = await waitFor(async () => {
    const now = cardsOf((await boardState()).draft).map((card) => card.id);
    return now.length === before.length + 1 ? now : null;
  }, 20000);
  await assertBoardFits(page);
  return { receipt: receipt.replace(/\s+/g, ' '), added: after.filter((id) => !before.includes(id)) };
});

await checker.check('「撤销上次修改」→ 看板回到修改前', async () => {
  const before = cardsOf((await boardState()).draft).length;
  await page.click('.ai-toolbar button:has-text("撤销上次修改")');
  const after = await waitFor(async () => {
    const count = cardsOf((await boardState()).draft).length;
    return count === before - 1 ? count : null;
  }, 20000);
  return { before, after };
});

if (llmEnabled) {
  await checker.check('真实 LLM 指令 → 大模型回执且保留无关卡片', async () => {
    const before = cardsOf((await boardState()).draft);
    const beforeIds = before.map((card) => card.id);
    await page.fill('.ai-composer textarea', '把三面总判定与合格率的数值整理成一张趋势图，其它卡片保持不变');
    const started = Date.now();
    await page.click('.ai-composer button.is-primary');
    await page.waitForSelector('[data-testid="ai-pending"]', { timeout: 15000 }).catch(() => {});
    const receiptsBefore = await page.locator('[data-testid="ai-receipt"]').count();
    try {
      await page.waitForFunction(
        (count) => document.querySelectorAll('[data-testid="ai-receipt"]').length > count,
        receiptsBefore,
        { timeout: llmTimeoutMs },
      );
    } catch (error) {
      throw new Error(`LLM 未回执：${aiFailure ?? error.message}`);
    }
    const receipt = await page.locator('[data-testid="ai-receipt"]').last().innerText();
    assert(receipt.includes('大模型编排'), `回执不是大模型编排：${receipt}`);
    const after = cardsOf((await boardState()).draft);
    const afterIds = after.map((card) => card.id);
    const missing = beforeIds.filter((id) => !afterIds.includes(id));
    assert(missing.length === 0, `LLM 丢掉了无关卡片：${missing.join('、')}`);
    assert(afterIds.length > beforeIds.length, 'LLM 没有新增任何卡片');
    aiShot = await shot(page, 'm2-ai-chat.png');
    return {
      receipt: receipt.replace(/\s+/g, ' '),
      added: afterIds.filter((id) => !beforeIds.includes(id)),
      elapsedMs: Date.now() - started,
    };
  });
}

/** 一键发布后前端自动切到生产监控（H3）：这里等版本号落库并等生产页出现。 */
async function publishAndWait() {
  const before = (await api('/api/v1/board/versions')).body.versions.reduce((max, item) => Math.max(max, item.version), 0);
  await page.click('[data-testid="publish-button"]');
  const version = await waitFor(async () => {
    const versions = (await api('/api/v1/board/versions')).body.versions;
    const max = versions.reduce((acc, item) => Math.max(acc, item.version), 0);
    return max > before ? max : null;
  }, 30000);
  await page.waitForSelector('[data-testid="production-page"]', { timeout: 20000 });
  return version;
}

async function readProduction() {
  await page.waitForSelector('[data-testid="production-page"]');
  await page.waitForSelector('[data-testid="prod-status"]');
  await page.waitForTimeout(500);
  return page.evaluate(() => ({
    chrome: document.querySelectorAll(
      '[data-testid="topbar"], [data-testid="orchestration-page"], .side, [data-testid="open-comm"]',
    ).length,
    version: document.querySelector('[data-testid="prod-version"]')?.textContent.trim() ?? '',
    cards: [...document.querySelectorAll('[data-card-id]')].map((node) => node.dataset.cardId),
    scrollHeight: document.documentElement.scrollHeight,
    innerHeight: window.innerHeight,
  }));
}

async function gridPositions() {
  return page.locator('[data-card-id]').evaluateAll((cards) =>
    cards.map((card) => [card.dataset.cardId, card.style.gridColumn, card.style.gridRow]).sort(),
  );
}

let prodShot = null;
await checker.check('一键发布 → 自动进入生产监控且只有生产页面、3 秒刷新不抖动', async () => {
  const positions = await gridPositions();
  const version = await publishAndWait();
  const published = cardsOf((await boardState()).published).map((card) => card.id);
  const info = await readProduction();
  assert(info.chrome === 0, `生产页残留 ${info.chrome} 个编排元素`);
  assert(info.version === `已发布 v${version}`, `版本显示不符：${info.version}`);
  assert(info.cards.length === published.length, `生产页卡片数 ${info.cards.length} ≠ 已发布 ${published.length}`);
  assert(JSON.stringify(positions) === JSON.stringify(await gridPositions()), '发布后卡片行列或跨度改变');
  await assertBoardFits(page, 'prod-board');
  assert(info.scrollHeight <= info.innerHeight + 1, `scrollHeight ${info.scrollHeight} > innerHeight ${info.innerHeight}`);

  const read = () =>
    page.evaluate(() =>
      [...document.querySelectorAll('[data-card-id]')].map((node) => {
        const rect = node.getBoundingClientRect();
        return `${node.dataset.cardId}:${Math.round(rect.left)}:${Math.round(rect.top)}:${Math.round(rect.width)}:${Math.round(rect.height)}`;
      }),
    );
  const before = await read();
  await page.waitForTimeout(3300);
  const after = await read();
  assert(JSON.stringify(before) === JSON.stringify(after), '3 秒刷新后卡片包围盒变化');
  prodShot = await shot(page, `m2-prod-${viewport.width}.png`);
  return { version, cards: info.cards.length, scrollHeight: info.scrollHeight, innerHeight: info.innerHeight };
});

await checker.check('返回编排改草稿 → 生产监控仍是上一版本 → 重新发布为 v(N+1)', async () => {
  await page.click('[data-testid="prod-back"]');
  await page.waitForSelector('[data-testid="orchestration-page"]');
  const version = (await api('/api/v1/board/versions')).body.versions.reduce((max, item) => Math.max(max, item.version), 0);
  const publishedCount = cardsOf((await boardState()).published).length;

  await page.click('[data-testid="side-tab-ai"]');
  await page.fill('.ai-composer textarea', '把皇冠面的区域数量加到看板');
  await page.click('.ai-composer button.is-primary');
  await waitFor(async () => {
    const draftCount = cardsOf((await boardState()).draft).length;
    return draftCount === publishedCount + 1 ? draftCount : null;
  }, 30000);

  await page.click('[data-testid="production-button"]');
  const still = await readProduction();
  assert(still.version === `已发布 v${version}`, `生产页版本应保持 v${version}，实际 ${still.version}`);
  assert(still.cards.length === publishedCount, `生产页卡片数应保持 ${publishedCount}，实际 ${still.cards.length}`);

  await page.click('[data-testid="prod-back"]');
  await page.waitForSelector('[data-testid="orchestration-page"]');
  const next = await publishAndWait();
  assert(next === version + 1, `重新发布版本应为 ${version + 1}，实际 ${next}`);
  const updated = await readProduction();
  assert(updated.version === `已发布 v${next}`, `生产页版本应更新为 v${next}，实际 ${updated.version}`);
  assert(updated.cards.length === publishedCount + 1, `生产页卡片数应更新为 ${publishedCount + 1}，实际 ${updated.cards.length}`);
  await page.click('[data-testid="prod-back"]');
  await page.waitForSelector('[data-testid="orchestration-page"]');
  return { previous: version, next, cards: updated.cards.length };
});

await checker.check('导入含未支持算子的配方 → 运行后 status=unsupported → 恢复示例配方', async () => {
  const recipe = JSON.parse(fs.readFileSync(String(args.recipe), 'utf8'));
  // 换一个新工程 id：同 id 重新导入会沿用旧方案持久化的节点结果，而帧缓存已被清空，
  // 看板会请求已不存在的帧并产生 404。
  recipe.project.id = globalThis.crypto.randomUUID();
  const firstFlow = recipe.project.flows[0];
  const node = firstFlow.nodes[0];
  node.operator.id = 'indusmind.test-unknown-op';
  const file = path.join(tmpDir, 'unknown-op.improject');
  fs.writeFileSync(file, JSON.stringify(recipe, null, 2), 'utf8');

  await page.setInputFiles('[data-testid="scheme-import-input"]', file);
  const unsupported = await waitFor(async () => {
    const body = (await api('/api/v1/manifest')).body;
    const nodes = body.flows.flatMap((flow) => flow.nodes);
    const hit = nodes.find((item) => item.supported === false);
    return hit ? hit : null;
  }, 30000);
  const unsupportedFlow = (await api('/api/v1/manifest')).body.flows.find((flow) =>
    flow.nodes.some((item) => item.id === unsupported.id),
  );

  await page.click('[data-testid="side-tab-params"]');
  await page.waitForSelector('[data-testid="board-reset"]:enabled');
  await selectNode(unsupported.id);
  await page.waitForSelector('.node-unsupported');
  const badge = await page.evaluate(() => ({
    count: document.querySelectorAll('.node-unsupported').length,
    text: document.querySelector('.node-unsupported').textContent.trim(),
  }));
  assert(badge.text === '未支持算子', `徽标文案不符：${badge.text}`);

  // 运行该流程：未注册算子必须落到 status=unsupported / errorCode=UNSUPPORTED_OPERATOR。
  const known = await knownRunIds();
  const started = await api('/api/v1/runs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mode: 'flow', flowId: unsupportedFlow.id }),
  });
  assert(started.status === 200, `触发运行失败：${started.status}`);
  await waitForNewRun(known, unsupportedFlow.id, 30000);
  const meta = await waitFor(async () => {
    const state = await liveNode(unsupported.id);
    return state?.meta?.status === 'unsupported' ? state.meta : null;
  }, 30000);
  assert(meta.errorCode === 'UNSUPPORTED_OPERATOR', `errorCode 不符：${meta.errorCode}`);
  assert(meta.error?.code === 'UNSUPPORTED_OPERATOR', `error.code 不符：${JSON.stringify(meta.error)}`);

  // 绑定该节点的卡片必须给出未支持算子提示（H5）。
  const boundCard = cardsOf((await boardState()).draft).find((card) => JSON.stringify(card).includes(unsupported.id));
  let cardAlert = null;
  if (boundCard) {
    await page.waitForSelector(`[data-card-id="${boundCard.id}"] [data-testid="card-unsupported"]`, { timeout: 20000 });
    cardAlert = await page.textContent(`[data-card-id="${boundCard.id}"] [data-testid="card-unsupported"]`);
    assert(cardAlert.includes('UNSUPPORTED_OPERATOR'), `卡片提示缺少错误码：${cardAlert}`);
  }

  await page.click('button:has-text("恢复示例配方")');
  const restored = await waitFor(async () => {
    const body = (await api('/api/v1/manifest')).body;
    const nodes = body.flows.flatMap((flow) => flow.nodes);
    return body.flows.length === 4 && nodes.every((item) => item.supported !== false) ? body : null;
  }, 30000);
  return {
    unsupportedNode: unsupported.id,
    opId: unsupported.opId,
    badge,
    status: meta.status,
    errorCode: meta.errorCode,
    cardAlert,
    flows: restored.flows.length,
  };
});

await checker.check('恢复示例配方后重置画布并发布干净默认看板', async () => {
  await page.click('[data-testid="board-tidy"]');
  await page.getByTestId('toast').filter({ hasText: '已自动整理' }).waitFor();
  await assertBoardFits(page);
  await page.click('[data-testid="board-reset"]');
  await page.getByTestId('toast').filter({ hasText: '已重置为默认看板' }).waitFor();
  await assertBoardFits(page);
  await waitFor(async () => {
    const draftCards = cardsOf((await boardState()).draft);
    return draftCards.length === 11 ? draftCards.length : null;
  }, 20000);
  const version = await publishAndWait();
  const published = cardsOf((await boardState()).published);
  return { version, cards: published.length };
});

await checker.check('会话内 pageerror=0 且 console.error=0', async () => {
  assert(pageErrors.length === 0, `pageerror: ${pageErrors.join(' | ')}`);
  assert(consoleErrors.length === 0, `console.error: ${consoleErrors.join(' | ')}`);
  assert(badResponses.length === 0, `失败响应: ${badResponses.join(' | ')}`);
  return { pageErrors: 0, consoleErrors: 0, badResponses: 0 };
});

await context.close();
await browser.close();

if (restartEnabled) {
  await checker.check('docker compose restart backend → 草稿/发布/参数覆盖仍在', async () => {
    const nodeId = binarizationNode.id;
    const put = await api(`/api/v1/nodes/${nodeId}/params`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ values: { threshold: 140 }, scope: 'none' }),
    });
    assert(put.status === 200, `写入参数覆盖失败：${put.status}`);

    const before = await boardState();
    const beforeVersions = (await api('/api/v1/board/versions')).body.versions.length;
    execFileSync('docker', ['compose', 'restart', 'backend'], { cwd: String(args.workdir), encoding: 'utf8', timeout: 120000 });
    await waitFor(async () => {
      const { status, body } = await api('/api/v1/health');
      return status === 200 && body.status === 'ok' ? body : null;
    }, 90000, 1000);

    const after = await boardState();
    const afterVersions = (await api('/api/v1/board/versions')).body.versions.length;
    const params = (await api(`/api/v1/nodes/${nodeId}/params`)).body;
    assert(JSON.stringify(cardsOf(after.draft)) === JSON.stringify(cardsOf(before.draft)), '重启后草稿变化');
    assert(JSON.stringify(cardsOf(after.published)) === JSON.stringify(cardsOf(before.published)), '重启后已发布看板变化');
    assert(afterVersions === beforeVersions, `版本数变化：${beforeVersions} → ${afterVersions}`);
    assert(params.overrides.threshold === 140, `参数覆盖丢失：${JSON.stringify(params.overrides)}`);

    const cleared = await api(`/api/v1/nodes/${nodeId}/params`, { method: 'DELETE' });
    assert(cleared.status === 200, '清理参数覆盖失败');
    const restoredSource = originalSource
      ? await api(`/api/v1/nodes/${imageLoadNode.id}/source`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path: originalSource }),
        })
      : await api(`/api/v1/nodes/${imageLoadNode.id}/source`, { method: 'DELETE' });
    assert(restoredSource.status === 200, `恢复图像来源失败：${restoredSource.status}`);
    return { versions: afterVersions, overrides: params.overrides, source: originalSource };
  });
}

const summary = checker.summary();
summary.viewport = viewport;
summary.base = base;
summary.screenshots = { paramImage: paramImageShot, drawer: drawerShot, ai: aiShot, prod: prodShot };
summary.tempDir = tmpDir;
writeReport(args.report, summary);
console.log(`\n${label}: ${summary.passed} 通过 / ${summary.failed} 失败`);
process.exit(summary.failed === 0 ? 0 : 1);
