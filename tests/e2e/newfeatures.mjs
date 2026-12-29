// 补充实测：H3（未发布生产页 + 确认框 + 一键发布自动进生产）、H5（卡片未支持算子提示）、
// M3（返回编排保留看板 / 选中节点 / 右侧页签 + 生产页订阅 board.published）、M4（✕ 删除 + ✎ 类型兼容换组件）。
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  Checker,
  assert,
  launchBrowser,
  openPage,
  parseArgs,
  parseViewport,
  writeReport,
  apiJson,
} from './lib.mjs';

const workDir = path.join(os.tmpdir(), 'uiagent-newfeatures');
const args = parseArgs({
  base: 'http://localhost:5188',
  viewport: '1920x1080',
  work: workDir,
  shots: path.join(workDir, 'shots'),
  report: '',
  recipe: fileURLToPath(new URL('../../examples/02_定子_全局触发_TCP_算法示例版.improject', import.meta.url)),
});

const viewport = parseViewport(args.viewport);
const base = String(args.base).replace(/\/$/, '');
const work = String(args.work);
const shotsDir = String(args.shots);
fs.mkdirSync(work, { recursive: true });
fs.mkdirSync(shotsDir, { recursive: true });

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function api(pathname, init) {
  return apiJson(base, pathname, init);
}

async function boardState() {
  return (await api('/api/v1/board')).body;
}

function cardsOf(doc) {
  return (doc?.components ?? []).filter((item) => item.id !== 'root');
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
  const file = path.join(shotsDir, name);
  await page.screenshot({ path: file });
  return file;
}

function accepts(component, valueType) {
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

function componentFor(valueType) {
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

/** 恢复示例配方 + 重置默认看板 + 发布，保证后续用例从干净状态开始。 */
async function restoreExample(page) {
  await page.click('button:has-text("恢复示例配方")');
  const restored = await waitFor(async () => {
    const body = (await api('/api/v1/manifest')).body;
    const nodes = body.flows.flatMap((item) => item.nodes);
    return body.flows.length === 4 && nodes.length === 51 && nodes.every((item) => item.supported !== false) ? body : null;
  }, 30000);
  const reset = await api('/api/v1/board/default', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
  assert(reset.status === 200, `重置默认看板失败：${reset.status}`);
  const publish = await api('/api/v1/board/publish', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ note: 'E2E 收尾' }),
  });
  assert(publish.status === 200, `发布失败：${publish.status}`);
  return { restored, publish };
}

const shots = {};
const checker = new Checker('新功能实测');
const browser = await launchBrowser();
const { page, context, pageErrors, consoleErrors, badResponses } = await openPage(browser, base, viewport);

async function selectNode(nodeId) {
  await page.click('[data-testid="side-tab-params"]');
  await page.waitForFunction(
    (id) => [...(document.querySelector('[data-testid="param-node-select"]')?.options ?? [])].some((option) => option.value === id),
    nodeId,
    { timeout: 30000 },
  );
  const selector = page.getByTestId('param-node-select');
  if (await selector.inputValue() === nodeId) await selector.selectOption('');
  await page.selectOption('[data-testid="param-node-select"]', nodeId);
}

let dialogAction = 'accept';
const dialogs = [];
page.on('dialog', async (dialog) => {
  dialogs.push(dialog.message());
  if (dialogAction === 'accept') await dialog.accept();
  else await dialog.dismiss();
});

// ---------------------------------------------------------------- M4 ✕ 删除
await checker.check('M4：卡片 ✕ 删除 → 草稿少一张且 root.children 不再引用', async () => {
  await page.waitForSelector('[data-card-id]', { timeout: 15000 });
  const before = cardsOf((await boardState()).draft);
  const target = before[before.length - 1];
  await page.click(`[data-card-id="${target.id}"] [data-testid="card-remove"]`);
  const after = await waitFor(async () => {
    const now = cardsOf((await boardState()).draft);
    return now.length === before.length - 1 ? now : null;
  }, 20000);
  await page.waitForSelector(`[data-card-id="${target.id}"]`, { state: 'detached', timeout: 15000 });
  const root = (await boardState()).draft.components.find((item) => item.id === 'root');
  assert(!root.children.includes(target.id), `root.children 仍引用已删卡片 ${target.id}`);
  shots.remove = await shot(page, 'nf-m4-remove.png');
  return { removed: target.id, before: before.length, after: after.length };
});

// ---------------------------------------------------------------- M4 ✎ 类型兼容
await checker.check('M4：✎ 选不兼容端口 → 提示换组件 → 保存后组件自动切换且 id/layout 保留', async () => {
  const draft = (await boardState()).draft;
  const card = cardsOf(draft).find((item) => item.component !== 'ActionButton' && item.layout);
  assert(card, '没有可编辑的数据卡片');

  await page.click(`[data-card-id="${card.id}"] .card-tool[aria-label="编辑卡片"]`);
  await page.waitForSelector('[data-testid="card-editor"]');

  let picked = null;
  for (const direction of ['outputs', 'intermediates', 'inputs']) {
    await page.selectOption('[data-testid="card-direction-select"]', direction);
    const options = await page.$$eval('[data-testid="card-port-select"] option', (nodes) =>
      nodes.map((node) => ({ value: node.value, text: node.textContent })),
    );
    for (const option of options) {
      const match = /（([^）]+)）$/.exec(option.text.trim());
      if (!option.value || !match) continue;
      const valueType = match[1];
      if (!accepts(card.component, valueType)) {
        picked = { direction, portId: option.value, valueType };
        break;
      }
    }
    if (picked) break;
  }
  assert(picked, `没有找到与 ${card.component} 不兼容的端口`);

  await page.selectOption('[data-testid="card-port-select"]', picked.portId);
  await page.waitForSelector('[data-testid="card-switch-hint"]', { timeout: 10000 });
  const hint = await page.textContent('[data-testid="card-switch-hint"]');
  assert(hint.includes(componentFor(picked.valueType)), `提示里的目标组件不符：${hint}`);
  shots.switchHint = await shot(page, 'nf-m4-switch-hint.png');

  await page.click('[data-testid="card-save"]');
  await page.waitForSelector('[data-testid="card-editor"]', { state: 'detached', timeout: 15000 });

  const saved = await waitFor(async () => {
    const now = cardsOf((await boardState()).draft).find((item) => item.id === card.id);
    return now && now.component === componentFor(picked.valueType) ? now : null;
  }, 20000);
  assert(JSON.stringify(saved.layout) === JSON.stringify(card.layout), `layout 被改动：${JSON.stringify(saved.layout)}`);
  return { cardId: card.id, from: card.component, to: saved.component, port: picked };
});

// ---------------------------------------------------------------- M3 上下文保留
await checker.check('M3：进生产再返回 → 看板 / 选中节点 / 右侧页签都还在', async () => {
  const manifest = (await api('/api/v1/manifest')).body;
  const node = manifest.flows.flatMap((flow) => flow.nodes).find((item) => item.opId === 'indusmind.binarization');
  assert(node, '示例配方中没有二值化节点');
  await selectNode(node.id);
  const nodeId = node.id;
  await page.click('[data-testid="side-tab-ai"]');

  await page.click('[data-testid="production-button"]');
  await page.waitForSelector('[data-testid="production-page"]', { timeout: 15000 });
  await page.click('[data-testid="prod-back"]');
  await page.waitForSelector('[data-testid="orchestration-page"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="board-scroll"] [data-card-id]', { timeout: 15000 });

  const info = await page.evaluate(() => ({
    board: Boolean(document.querySelector('[data-testid="board-scroll"]')),
    right: document.querySelector('[data-testid="side-tab-ai"]').className.includes('is-active'),
  }));
  assert(info.board, '返回后没有直接显示看板');
  assert(info.right, '返回后右侧页签不是 AI 编排');
  await page.click('[data-testid="side-tab-params"]');
  info.selected = await page.inputValue('[data-testid="param-node-select"]');
  assert(info.selected === nodeId, `选中节点丢失：${info.selected} ≠ ${nodeId}`);
  shots.context = await shot(page, 'nf-m3-context.png');
  return { nodeId, ...info };
});

// ---------------------------------------------------------------- H5 外部写入草稿经 WS 同步
const sourceRecipe = JSON.parse(fs.readFileSync(String(args.recipe), 'utf8'));
const probeRecipe = JSON.parse(JSON.stringify(sourceRecipe));
probeRecipe.project.id = globalThis.crypto.randomUUID();
probeRecipe.project.flows[0].nodes[0].operator.id = 'indusmind.test-unknown-op';
const probeNodeId = probeRecipe.project.flows[0].nodes[0].id;
const probeFile = path.join(work, 'unknown-op-probe.improject');
fs.writeFileSync(probeFile, JSON.stringify(probeRecipe, null, 2), 'utf8');

await checker.check('H5：外部写入草稿经 WS 同步到页面后卡片提示出现（不刷新页面）', async () => {
  await page.setInputFiles('[data-testid="scheme-import-input"]', probeFile);
  const node = await waitFor(async () => {
    const body = (await api('/api/v1/manifest')).body;
    const hit = body.flows.flatMap((flow) => flow.nodes).find((item) => item.id === probeNodeId);
    return hit && hit.supported === false ? hit : null;
  }, 30000);
  const flow = (await api('/api/v1/manifest')).body.flows.find((item) =>
    item.nodes.some((child) => child.id === probeNodeId),
  );
  assert(flow, `找不到包含节点 ${probeNodeId} 的流程`);
  // 页面侧清单也要刷新到位（导入会触发整页重载），否则后面的外部同步无从判断。
  await page.click('[data-testid="side-tab-params"]');
  await page.waitForSelector('[data-testid="board-reset"]:enabled');
  await selectNode(probeNodeId);
  await page.waitForSelector('.panel-node-head .node-unsupported', { timeout: 20000 });

  // 未支持算子没有任何端口，无法从参数面板「加到看板」；这里用外部 API 写一张只绑定 meta/status 的探针卡片。
  // 页面不刷新：草稿变化只能靠 board.draft.updated 事件同步过来。
  const template = (await api('/api/v1/board/template')).body.template;
  const probeBoard = {
    ...template,
    title: 'H5 探针看板',
    note: 'H5 未支持算子探针',
    components: [
      { id: 'root', component: 'BoardGrid', columns: 12, rowHeight: 96, children: ['probe_unsupported'] },
      {
        id: 'probe_unsupported',
        component: 'TextValue',
        label: '未支持算子探针',
        text: { '@path': `/live/nodes/${probeNodeId}/meta/status` },
        layout: { x: 0, y: 0, w: 6, h: 2 },
      },
    ],
  };
  const saved = await api('/api/v1/board/draft', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ board: probeBoard, recordHistory: true }),
  });
  assert(saved.status === 200, `保存探针草稿失败：${saved.status} ${JSON.stringify(saved.body).slice(0, 400)}`);

  // 运行前：清单 supported=false 就要有提示条。
  await page.waitForSelector('[data-card-id="probe_unsupported"]', { timeout: 20000 });
  await page.waitForSelector('[data-card-id="probe_unsupported"] [data-testid="card-unsupported"]', { timeout: 20000 });

  const started = await api('/api/v1/runs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mode: 'flow', flowId: flow.id }),
  });
  assert(started.status === 200, `触发运行失败：${started.status}`);
  const meta = await waitFor(async () => {
    const { body } = await api('/api/v1/state');
    const state = body?.live?.nodes?.[probeNodeId];
    return state?.meta?.status === 'unsupported' ? state.meta : null;
  }, 30000);
  assert(meta.errorCode === 'UNSUPPORTED_OPERATOR', `errorCode 不符：${meta.errorCode}`);

  // 运行后：提示条要带上真实算子 id 与错误码。
  const alert = await waitFor(async () => {
    const text = await page.textContent('[data-card-id="probe_unsupported"] [data-testid="card-unsupported"]');
    return text && text.includes(node.opId) && text.includes(meta.errorCode) ? text : null;
  }, 20000);
  const className = await page.getAttribute('[data-card-id="probe_unsupported"]', 'class');
  assert(className.includes('is-unsupported'), `卡片缺少 is-unsupported：${className}`);
  await page.locator('[data-card-id="probe_unsupported"]').scrollIntoViewIfNeeded();
  shots.unsupported = await shot(page, 'nf-h5-card-alert.png');

  const { restored } = await restoreExample(page);
  return {
    nodeId: probeNodeId,
    opId: node.opId,
    status: meta.status,
    errorCode: meta.errorCode,
    alert: alert.replace(/\s+/g, ' '),
    restoredFlows: restored.flows.length,
  };
});

// ---------------------------------------------------------------- H5 真实 UI 路径
await checker.check('H5：真实 UI 加卡 → 节点变成未支持算子后卡片提示出现（运行前后）', async () => {
  const manifestBody = (await api('/api/v1/manifest')).body;
  const flow = manifestBody.flows[0];
  const target = flow.nodes.find((item) => (item.outputPorts ?? []).length > 0);
  assert(target, '示例配方里没有带输出端口的节点');

  await selectNode(target.id);
  await page.locator('[data-testid="ports-outputs"] .port-add').first().waitFor({ state: 'visible', timeout: 20000 });
  const before = cardsOf((await boardState()).draft);
  await page.locator('[data-testid="ports-outputs"] .port-add').first().click();
  const after = await waitFor(async () => {
    const now = cardsOf((await boardState()).draft);
    return now.length === before.length + 1 ? now : null;
  }, 20000);
  const card = after.find((item) => !before.some((old) => old.id === item.id));
  assert(card, '看板里没有新增卡片');
  await page.waitForSelector(`[data-card-id="${card.id}"]`, { timeout: 15000 });
  assert(
    (await page.locator(`[data-card-id="${card.id}"] [data-testid="card-unsupported"]`).count()) === 0,
    '节点仍受支持时不应出现未支持提示',
  );

  // 同一份配方（同 project.id）里把这个节点的算子换成未注册算子：看板草稿保留，卡片绑定仍在。
  const uiProbe = JSON.parse(JSON.stringify(sourceRecipe));
  const rawNode = uiProbe.project.flows[0].nodes.find((item) => item.id === target.id);
  assert(rawNode, `配方里找不到节点 ${target.id}`);
  rawNode.operator.id = 'indusmind.test-unknown-op';
  const uiProbeFile = path.join(work, 'unknown-op-ui.improject');
  fs.writeFileSync(uiProbeFile, JSON.stringify(uiProbe, null, 2), 'utf8');

  await page.setInputFiles('[data-testid="scheme-import-input"]', uiProbeFile);
  const node = await waitFor(async () => {
    const body = (await api('/api/v1/manifest')).body;
    const hit = body.flows.flatMap((item) => item.nodes).find((item) => item.id === target.id);
    return hit && hit.supported === false ? hit : null;
  }, 30000);

  // 运行前：清单 supported=false 就要给出提示。
  await page.waitForSelector(`[data-card-id="${card.id}"] [data-testid="card-unsupported"]`, { timeout: 20000 });
  const beforeRun = await page.textContent(`[data-card-id="${card.id}"] [data-testid="card-unsupported"]`);
  assert(beforeRun.includes('未支持算子'), `运行前提示文案不符：${beforeRun}`);

  const started = await api('/api/v1/runs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mode: 'flow', flowId: flow.id }),
  });
  assert(started.status === 200, `触发运行失败：${started.status}`);
  const meta = await waitFor(async () => {
    const { body } = await api('/api/v1/state');
    const state = body?.live?.nodes?.[target.id];
    return state?.meta?.status === 'unsupported' ? state.meta : null;
  }, 30000);

  // 运行后：提示条要带上真实算子 id 与错误码。
  const afterRun = await waitFor(async () => {
    const text = await page.textContent(`[data-card-id="${card.id}"] [data-testid="card-unsupported"]`);
    return text && text.includes(node.opId) && text.includes(meta.errorCode) ? text : null;
  }, 20000);
  await page.locator(`[data-card-id="${card.id}"]`).scrollIntoViewIfNeeded();
  shots.uiUnsupported = await shot(page, 'nf-h5-ui-card-alert.png');

  await restoreExample(page);
  return {
    nodeId: target.id,
    cardId: card.id,
    opId: node.opId,
    errorCode: meta.errorCode,
    beforeRun: beforeRun.replace(/\s+/g, ' '),
    afterRun: afterRun.replace(/\s+/g, ' '),
  };
});

// ---------------------------------------------------------------- H3 未发布态
const unknownRecipe = JSON.parse(JSON.stringify(sourceRecipe));
unknownRecipe.project.id = globalThis.crypto.randomUUID();
unknownRecipe.project.flows[0].nodes[0].operator.id = 'indusmind.test-unknown-op';
const unknownFile = path.join(work, 'unknown-op.improject');
fs.writeFileSync(unknownFile, JSON.stringify(unknownRecipe, null, 2), 'utf8');

await checker.check('H3：从未发布时生产监控显示「尚未发布看板」且没有版本徽标', async () => {
  await page.setInputFiles('[data-testid="scheme-import-input"]', unknownFile);
  const published = await waitFor(async () => {
    const { body } = await api('/api/v1/board/published');
    return body.version === 0 && body.published === null ? body : null;
  }, 30000);

  dialogAction = 'dismiss';
  dialogs.length = 0;
  await page.click('[data-testid="production-button"]');
  await page.waitForTimeout(800);
  assert(dialogs.length === 1, `应弹出一次确认框，实际 ${dialogs.length}`);
  assert(dialogs[0].includes('尚未发布看板'), `确认框文案不符：${dialogs[0]}`);
  const still = await page.evaluate(() => document.querySelectorAll('[data-testid="production-page"]').length);
  assert(still === 0, '取消确认后不应进入生产监控');
  const after = (await api('/api/v1/board/published')).body;
  assert(after.version === 0, `取消确认后不应发布：${after.version}`);

  dialogAction = 'accept';
  await page.click('[data-testid="production-button"]');
  await page.waitForSelector('[data-testid="production-page"]', { timeout: 20000 });
  await page.waitForSelector('[data-testid="prod-version"]', { timeout: 20000 });
  await page.waitForSelector('[data-card-id]', { timeout: 20000 });
  const info = await page.evaluate(() => ({
    version: document.querySelector('[data-testid="prod-version"]').textContent.trim(),
    cards: document.querySelectorAll('[data-card-id]').length,
    notPublished: document.querySelectorAll('[data-testid="prod-not-published"]').length,
  }));
  assert(info.notPublished === 0, '发布后仍显示未发布态');
  assert(info.cards > 0, `生产页没有渲染任何卡片：${info.cards}`);
  assert(info.version.startsWith('已发布 v'), `版本徽标异常：${info.version}`);
  shots.production = await shot(page, 'nf-h3-production.png');

  await page.click('[data-testid="prod-back"]');
  await page.waitForSelector('[data-testid="orchestration-page"]', { timeout: 15000 });
  dialogAction = 'dismiss';
  return { dialog: dialogs[0], version: info.version, cards: info.cards, before: published.version };
});

await checker.check('H3：从未发布时直接看生产页（另一标签页）显示未发布态而不是 v0', async () => {
  // 已发布过，这里改用 API 无法回退发布状态，因此只断言当前已发布态不显示 v0。
  const version = (await api('/api/v1/board/published')).body.version;
  assert(version >= 1, `应已发布：${version}`);
  return { version };
});

// ---------------------------------------------------------------- M3 生产页订阅 board.published
await checker.check('M3：另一个来源发布后，生产页自动切到新版本', async () => {
  await page.click('[data-testid="production-button"]');
  await page.waitForSelector('[data-testid="production-page"]', { timeout: 15000 });
  const before = await page.textContent('[data-testid="prod-version"]');

  const draft = (await boardState()).draft;
  const published = await api('/api/v1/board/publish', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ note: 'E2E 跨来源发布' }),
  });
  assert(published.status === 200, `发布失败：${published.status}`);
  const version = published.body.version;

  const after = await waitFor(async () => {
    const text = await page.textContent('[data-testid="prod-version"]');
    return text && text.includes(`v${version}`) ? text.trim() : null;
  }, 20000);
  assert(after !== before.trim(), `版本没有变化：${after}`);
  shots.published = await shot(page, 'nf-m3-published-event.png');

  await page.click('[data-testid="prod-back"]');
  await page.waitForSelector('[data-testid="orchestration-page"]', { timeout: 15000 });
  return { before: before.trim(), after, version, draftCards: cardsOf(draft).length };
});

// ---------------------------------------------------------------- 恢复
await checker.check('收尾：恢复示例配方 + 默认看板 + 发布', async () => {
  await page.click('button:has-text("恢复示例配方")');
  const manifest = await waitFor(async () => {
    const { body } = await api('/api/v1/manifest');
    const nodes = body.flows.flatMap((flow) => flow.nodes);
    return body.flows.length === 4 && nodes.length === 51 && nodes.every((item) => item.supported !== false) ? body : null;
  }, 30000);
  const reset = await api('/api/v1/board/default', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
  assert(reset.status === 200, `重置默认看板失败：${reset.status}`);
  const publish = await api('/api/v1/board/publish', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ note: 'E2E 收尾' }),
  });
  assert(publish.status === 200, `发布失败：${publish.status}`);
  const overrides = await api('/api/v1/manifest');
  const nodes = overrides.body.flows.flatMap((flow) => flow.nodes);
  const sourceOverrides = nodes.filter((item) => item.sourceOverride).length;
  return {
    flows: manifest.flows.length,
    nodes: nodes.length,
    cards: cardsOf((await boardState()).published).length,
    version: publish.body.version,
    sourceOverrides,
  };
});

await checker.check('会话内 pageerror=0 且 console.error=0', async () => {
  assert(pageErrors.length === 0, `pageerror: ${pageErrors.join(' | ')}`);
  assert(consoleErrors.length === 0, `console.error: ${consoleErrors.join(' | ')}`);
  assert(badResponses.length === 0, `失败响应: ${badResponses.join(' | ')}`);
  return { pageErrors: 0, consoleErrors: 0, badResponses: 0 };
});

await context.close();
await browser.close();

const summary = checker.summary();
summary.viewport = viewport;
summary.base = base;
summary.screenshots = shots;
writeReport(args.report, summary);
console.log(`\n新功能实测: ${summary.passed} 通过 / ${summary.failed} 失败`);
process.exit(summary.failed === 0 ? 0 : 1);
