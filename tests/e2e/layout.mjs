// 布局与结构验收：按 主机 × 视口 检查 R3 精简 B 的页面骨架、拓扑、看板与生产模式。
import fs from 'node:fs';
import path from 'node:path';
import { Checker, assert, launchBrowser, openPage, parseArgs, parseViewport, writeReport } from './lib.mjs';

const args = parseArgs({ base: 'http://localhost:5188', viewport: '1920x1080', shots: '', report: '' });
const viewport = parseViewport(args.viewport);
const base = String(args.base).replace(/\/$/, '');
const shotsDir = args.shots ? String(args.shots) : '';
const label = `${base} @ ${viewport.width}x${viewport.height}`;

function shotName(kind) {
  const width = viewport.width;
  if (kind === 'topology') return width === 1920 ? 'm2-topology-1920.png' : `m2-${width}-topology.png`;
  if (kind === 'board') return `m2-board-${width}.png`;
  if (kind === 'prod') return width === 1920 ? 'm2-prod-1920.png' : `m2-${width}-prod.png`;
  return `m2-${width}-${kind}.png`;
}

async function shot(page, kind) {
  if (!shotsDir) return null;
  fs.mkdirSync(shotsDir, { recursive: true });
  const file = path.join(shotsDir, shotName(kind));
  await page.screenshot({ path: file });
  return file;
}

async function waitImages(page) {
  await page
    .waitForFunction(
      () =>
        [...document.querySelectorAll('img.vision-img')].every((img) => img.complete && img.naturalWidth > 0),
      null,
      { timeout: 15000 },
    )
    .catch(() => {});
}

const checker = new Checker(label);
const browser = await launchBrowser();
const { page, context, pageErrors, consoleErrors, badResponses, sockets } = await openPage(browser, base, viewport);
// 未发布时点「生产监控」会弹确认框；布局验收默认已有发布版，这里兜底放行。
page.on('dialog', (dialog) => {
  dialog.accept().catch(() => {});
});

await checker.check('页面骨架：没有左侧流程树', async () => {
  const info = await page.evaluate(() => ({
    trees: document.querySelectorAll('[class*="flow-tree"], [data-testid="flow-tree"], .flow-list').length,
    workspaceChildren: [...(document.querySelector('.workspace')?.children ?? [])].map((node) => node.className),
  }));
  assert(info.trees === 0, `发现 ${info.trees} 个流程树元素`);
  assert(info.workspaceChildren.length === 2, `workspace 子元素应为 2 个，实际 ${info.workspaceChildren.length}`);
  return info;
});

await checker.check('顶栏只有 8 个动作按钮且互不重叠', async () => {
  const info = await page.evaluate(() => {
    const bar = document.querySelector('[data-testid="topbar"]');
    const buttons = [...bar.querySelectorAll('.topbar-actions button')];
    const rects = buttons.map((button) => button.getBoundingClientRect());
    let overlap = 0;
    for (let i = 0; i < rects.length; i += 1) {
      for (let j = i + 1; j < rects.length; j += 1) {
        const a = rects[i];
        const b = rects[j];
        if (a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom) overlap += 1;
      }
    }
    return {
      labels: buttons.map((button) => button.textContent.trim()),
      visible: rects.every((rect) => rect.width > 0 && rect.height > 0),
      overlap,
      brand: bar.querySelector('.brand')?.textContent ?? '',
    };
  });
  assert(info.labels.length === 8, `按钮数量应为 8，实际 ${info.labels.length}`);
  assert(info.visible, '存在不可见按钮');
  assert(info.overlap === 0, `按钮重叠 ${info.overlap} 对`);
  return info;
});

await checker.check('顶栏不含实时数据文案', async () => {
  const text = await page.evaluate(() => document.querySelector('[data-testid="topbar"]').textContent);
  const forbidden = ['三面总判定', 'ProductTotal', '合格率', '帧号', '样本 OK', '样本 NG'];
  const hit = forbidden.filter((item) => text.includes(item));
  assert(hit.length === 0, `顶栏出现禁用文案：${hit.join('、')}`);
  return { checked: forbidden.length };
});

await checker.check('拓扑页签默认激活且整页无纵向滚动', async () => {
  const info = await page.evaluate(() => ({
    active: document.querySelector('[data-testid="tab-topology"]').className.includes('is-active'),
    scrollHeight: document.documentElement.scrollHeight,
    innerHeight: window.innerHeight,
  }));
  assert(info.active, '默认页签不是流程拓扑预览');
  assert(info.scrollHeight <= info.innerHeight + 1, `scrollHeight ${info.scrollHeight} > innerHeight ${info.innerHeight}`);
  return info;
});

await checker.check('拓扑：4 条泳道 / 51 个节点卡片且互不重叠', async () => {
  const info = await page.evaluate(() => {
    const lanes = [...document.querySelectorAll('[data-lane-id]')];
    const nodes = [...document.querySelectorAll('[data-node-id]')];
    const rects = nodes.map((node) => node.getBoundingClientRect());
    let overlap = 0;
    for (let i = 0; i < rects.length; i += 1) {
      for (let j = i + 1; j < rects.length; j += 1) {
        const a = rects[i];
        const b = rects[j];
        if (a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1) overlap += 1;
      }
    }
    return {
      lanes: lanes.map((lane) => lane.dataset.laneId),
      nodes: nodes.length,
      overlap,
      visible: rects.filter((rect) => rect.width > 0 && rect.height > 0).length,
    };
  });
  assert(info.lanes.length === 4, `泳道数应为 4，实际 ${info.lanes.length}`);
  assert(info.nodes === 51, `节点卡片应为 51，实际 ${info.nodes}`);
  assert(info.overlap === 0, `节点卡片重叠 ${info.overlap} 对`);
  assert(info.visible === 51, `只有 ${info.visible} 个节点卡片可见`);
  return { lanes: info.lanes.length, nodes: info.nodes, overlap: info.overlap };
});

await checker.check('默认缩放下节点文字不小于 11px', async () => {
  const info = await page.evaluate(() => {
    const canvas = document.querySelector('.topology-canvas');
    const zoom = Number(canvas.dataset.zoom ?? '1');
    const fontSize = parseFloat(getComputedStyle(document.querySelector('.topo-node-name')).fontSize);
    return { zoom, fontSize, effective: Number((zoom * fontSize).toFixed(2)) };
  });
  assert(info.effective >= 11, `有效字号 ${info.effective}px < 11px`);
  return info;
});

const topologyShot = await shot(page, 'topology');

await checker.check('切换到可视化看板：卡片渲染且整页无纵向滚动', async () => {
  await page.click('[data-testid="tab-board"]');
  await page.waitForSelector('[data-card-id]', { timeout: 15000 });
  const info = await page.evaluate(() => ({
    cards: document.querySelectorAll('[data-card-id]').length,
    scrollHeight: document.documentElement.scrollHeight,
    innerHeight: window.innerHeight,
    grid: document.querySelector('.board-grid')?.style.gridTemplateColumns ?? '',
  }));
  assert(info.cards > 0, '看板没有卡片');
  assert(info.grid.includes('repeat(12'), `网格列不是 12 列：${info.grid}`);
  assert(info.scrollHeight <= info.innerHeight + 1, `scrollHeight ${info.scrollHeight} > innerHeight ${info.innerHeight}`);
  return info;
});

await waitImages(page);
const boardShot = await shot(page, 'board');

await checker.check('生产监控：只有生产页面，没有编排 chrome', async () => {
  const button = await page.locator('[data-testid="production-button"]').count();
  assert(button === 1, `生产监控按钮数量应为 1，实际 ${button}`);
  await page.click('[data-testid="production-button"]');
  await page.waitForSelector('[data-testid="production-page"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="prod-status"]', { timeout: 15000 });
  await page.waitForTimeout(600);
  const info = await page.evaluate(() => ({
    chrome: document.querySelectorAll(
      '[data-testid="topbar"], [data-testid="orchestration-page"], .tabs, .side, [data-testid="tab-board"], [data-testid="open-comm"]',
    ).length,
    statusHeight: Math.round(document.querySelector('[data-testid="prod-status"]').getBoundingClientRect().height),
    notPublished: document.querySelectorAll('[data-testid="prod-not-published"]').length,
    version: document.querySelector('[data-testid="prod-version"]')?.textContent.trim() ?? '',
    cards: document.querySelectorAll('[data-card-id]').length,
    scrollHeight: document.documentElement.scrollHeight,
    innerHeight: window.innerHeight,
  }));
  assert(info.chrome === 0, `生产页残留 ${info.chrome} 个编排元素`);
  assert(info.statusHeight === 48, `状态栏高度应为 48，实际 ${info.statusHeight}`);
  if (info.notPublished > 0) {
    assert(info.version === '', `未发布时不应显示版本徽标：${info.version}`);
    assert(info.cards === 0, `未发布时不应渲染卡片：${info.cards}`);
  } else {
    assert(info.version.startsWith('已发布 v'), `版本徽标异常：${info.version}`);
    assert(info.cards > 0, '生产页没有卡片');
  }
  assert(info.scrollHeight <= info.innerHeight + 1, `scrollHeight ${info.scrollHeight} > innerHeight ${info.innerHeight}`);
  return info;
});

await checker.check('生产监控：3 秒刷新后卡片包围盒不变', async () => {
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
  assert(JSON.stringify(before) === JSON.stringify(after), '刷新后卡片位置发生变化');
  return { cards: before.length };
});

await waitImages(page);
const prodShot = await shot(page, 'prod');

await checker.check('返回编排后恢复编排页面', async () => {
  await page.click('[data-testid="prod-back"]');
  await page.waitForSelector('[data-testid="orchestration-page"]', { timeout: 15000 });
  const ok = await page.evaluate(() => document.querySelectorAll('[data-testid="production-page"]').length === 0);
  assert(ok, '生产页面没有卸载');
  return { back: true };
});

await checker.check('WebSocket 已建立且没有握手失败', async () => {
  const socket = sockets.find((item) => item.url.includes('/api/v1/ws'));
  assert(socket, '没有建立 WebSocket 连接');
  const hello = socket.frames.some((frame) => frame.includes('"type": "hello"') || frame.includes('"type":"hello"'));
  assert(hello, '没有收到 hello 帧');
  return { url: socket.url, frames: socket.frames.length, closed: socket.closed };
});

await checker.check('全程 pageerror=0 且 console.error=0', async () => {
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
summary.screenshots = { topology: topologyShot, board: boardShot, prod: prodShot };
writeReport(args.report, summary);
console.log(`\n${label}: ${summary.passed} 通过 / ${summary.failed} 失败`);
process.exit(summary.failed === 0 ? 0 : 1);
