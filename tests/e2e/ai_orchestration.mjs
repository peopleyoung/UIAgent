// AI 编排实测：6 条真实大模型指令（新增 / 增删混合 / 调尺寸 / 换组件 / 整份重排 / 闲聊不改板）。
// 每条指令都断言：走大模型通道、校验通过、画布 DOM 与草稿一致（被删卡片必须真正消失）。
import fs from 'node:fs';
import path from 'node:path';
import { Checker, assert, assertBoardFits, launchBrowser, openPage, parseArgs, parseViewport, writeReport, apiJson } from './lib.mjs';

const args = parseArgs({
  base: 'http://localhost:5188',
  viewport: '1920x1080',
  shots: '/tmp/uiagent-item-179/ai-rework-logs',
  report: '',
  llmTimeout: '240000',
  reset: '1',
});

const base = String(args.base).replace(/\/$/, '');
const viewport = parseViewport(args.viewport);
const shotsDir = String(args.shots);
const llmTimeoutMs = Number(args.llmTimeout) || 240000;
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

function byId(doc) {
  return new Map(cardsOf(doc).map((card) => [card.id, card]));
}

function countOf(doc, component) {
  return cardsOf(doc).filter((card) => card.component === component).length;
}

/** 稳定序列化：键排序后比较，避免 JSON 往返造成的键顺序差异。 */
function stable(value) {
  if (Array.isArray(value)) return `[${value.map(stable).join(',')}]`;
  if (value && typeof value === 'object') {
    return `{${Object.keys(value)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${stable(value[key])}`)
      .join(',')}}`;
  }
  return JSON.stringify(value);
}

/** 未被指令点名的卡片必须原样保留（id + 全部属性 + layout）。 */
function assertUntouched(before, after, ignore = new Set()) {
  const next = byId(after);
  for (const card of cardsOf(before)) {
    if (ignore.has(card.id)) continue;
    const now = next.get(card.id);
    assert(now, `无关卡片 ${card.id} 被删掉了`);
    assert(
      stable(now) === stable(card),
      `无关卡片 ${card.id} 被改动了：${stable(card)} → ${stable(now)}`,
    );
  }
}

function assertNoOverlap(doc) {
  const cells = new Map();
  for (const card of cardsOf(doc)) {
    const layout = card.layout;
    assert(layout, `卡片 ${card.id} 缺少 layout`);
    for (let dx = 0; dx < layout.w; dx += 1) {
      for (let dy = 0; dy < layout.h; dy += 1) {
        const key = `${layout.x + dx}:${layout.y + dy}`;
        const owner = cells.get(key);
        assert(!owner, `卡片 ${card.id} 与 ${owner} 在 (${key}) 重叠`);
        cells.set(key, card.id);
      }
    }
    assert(layout.x >= 0 && layout.y >= 0, `卡片 ${card.id} 越界：${JSON.stringify(layout)}`);
    assert(layout.x + layout.w <= 12, `卡片 ${card.id} 超出 12 列：${JSON.stringify(layout)}`);
    assert(layout.h <= 24, `卡片 ${card.id} 高度越界：${JSON.stringify(layout)}`);
  }
}

function findByTitle(doc, needle) {
  const card = cardsOf(doc).find((item) => String(item.title ?? item.label ?? '').includes(needle));
  assert(card, `看板里找不到标题含「${needle}」的卡片`);
  return card;
}

async function waitFor(predicate, timeoutMs = 20000, stepMs = 300) {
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

async function domCardIds(page) {
  return page.$$eval('[data-card-id]', (nodes) => nodes.map((node) => node.getAttribute('data-card-id')));
}

async function shot(page, name) {
  const file = path.join(shotsDir, name);
  await page.screenshot({ path: file });
  return file;
}

const INSTRUCTIONS = [
  {
    id: 'add',
    instruction: '新增一张外圆面二值化节点的二值图卡片，并把标题改成「外圆面二值图」',
    verify(before, after) {
      const beforeIds = new Set(cardsOf(before).map((card) => card.id));
      const added = cardsOf(after).filter((card) => !beforeIds.has(card.id));
      assert(added.length === 1, `应新增 1 张卡片，实际新增 ${added.length} 张`);
      assert(added[0].component === 'VisionImage', `新增卡片应为 VisionImage，实际 ${added[0].component}`);
      assert(added[0].title === '外圆面二值图', `标题应为「外圆面二值图」，实际 ${added[0].title}`);
      assert(
        JSON.stringify(added[0]).includes('/live/nodes/'),
        `新增卡片没有真实节点绑定：${JSON.stringify(added[0])}`,
      );
      assertUntouched(before, after);
      return { addedId: added[0].id, title: added[0].title, layout: added[0].layout };
    },
  },
  {
    id: 'mixed',
    instruction: '删掉看板上的趋势图，同时新增一张皇冠面的缺陷区域列表卡片',
    verify(before, after) {
      assert(countOf(after, 'TrendChart') === 0, `趋势图应被删光，剩余 ${countOf(after, 'TrendChart')} 张`);
      assert(
        countOf(after, 'RegionTable') === countOf(before, 'RegionTable') + 1,
        `区域表应 +1：${countOf(before, 'RegionTable')} → ${countOf(after, 'RegionTable')}`,
      );
      const removed = cardsOf(before)
        .filter((card) => card.component === 'TrendChart')
        .map((card) => card.id);
      const added = cardsOf(after).filter((card) => !byId(before).has(card.id));
      assert(added.length === 1, `应新增 1 张卡片，实际 ${added.length} 张`);
      assertUntouched(before, after, new Set(removed));
      return { removed, addedId: added[0].id, addedComponent: added[0].component };
    },
  },
  {
    id: 'resize',
    instruction: '把「焊接面 判定」这张判定灯卡片放大到 8 列宽，其它卡片保持不变',
    verify(before, after) {
      const target = findByTitle(before, '焊接面 判定');
      const now = byId(after).get(target.id);
      assert(now, `目标卡片 ${target.id} 丢了`);
      assert(now.layout.w === 8, `宽度应为 8，实际 ${now.layout.w}`);
      assert(cardsOf(after).length === cardsOf(before).length, '卡片数量不应变化');
      assertNoOverlap(after);
      return { cardId: target.id, before: target.layout, after: now.layout };
    },
  },
  {
    id: 'replace',
    instruction: '把「三工位_结果汇总输出 输出文本」这张文本卡片换成 JSON 卡片，绑定同一个节点的输出',
    verify(before, after) {
      const target = findByTitle(before, '输出文本');
      assert(countOf(after, 'TextValue') === 0, `文本卡应被换掉，剩余 ${countOf(after, 'TextValue')} 张`);
      const json = cardsOf(after).filter((card) => card.component === 'JsonValue');
      assert(json.length === 1, `应有 1 张 JSON 卡，实际 ${json.length} 张`);
      assert(cardsOf(after).length === cardsOf(before).length, '卡片数量不应变化');
      assert(byId(after).get(target.id)?.component === 'JsonValue', `原卡片 ${target.id} 应就地换成 JSON 卡`);
      assertUntouched(before, after, new Set([target.id]));
      return { cardId: target.id, before: target.component, after: byId(after).get(target.id)?.component };
    },
  },
  {
    id: 'rebuild',
    instruction: '只保留三张检测图像、三张判定灯和两个 KPI 数值卡，其余卡片全部删掉，并重新排版',
    verify(before, after) {
      const counts = {
        VisionImage: countOf(after, 'VisionImage'),
        OkNgLamp: countOf(after, 'OkNgLamp'),
        KpiValue: countOf(after, 'KpiValue'),
      };
      assert(counts.VisionImage === 3, `应保留 3 张图像，实际 ${counts.VisionImage}`);
      assert(counts.OkNgLamp === 3, `应保留 3 张判定灯，实际 ${counts.OkNgLamp}`);
      assert(counts.KpiValue === 2, `应保留 2 张 KPI，实际 ${counts.KpiValue}`);
      assert(cardsOf(after).length === 8, `最终应为 8 张卡片，实际 ${cardsOf(after).length}`);
      assertNoOverlap(after);
      return { counts, total: cardsOf(after).length };
    },
  },
  {
    id: 'chitchat',
    instruction: '你好，先介绍一下你能帮我对看板做哪些改动？',
    verify(before, after, result) {
      assert(result.unchanged === true, `闲聊不应改板：unchanged=${result.unchanged}`);
      assert(result.appliedCount === 0, `闲聊改动数应为 0，实际 ${result.appliedCount}`);
      assert(stable(after) === stable(before), '闲聊后草稿不应有任何变化');
      return { unchanged: true };
    },
  },
];

const checker = new Checker(`${base} @ ${viewport.width}x${viewport.height}`);
const measurements = [];

if (String(args.reset) !== '0') {
  const reset = await api('/api/v1/board/default', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}',
  });
  assert(reset.status === 200, `重置默认看板失败：${reset.status}`);
}

const browser = await launchBrowser();
const { page, context, pageErrors, consoleErrors, badResponses } = await openPage(browser, base, viewport);
page.on('dialog', (dialog) => {
  dialog.accept().catch(() => {});
});

await page.click('[data-testid="side-tab-ai"]');
await waitFor(async () => {
  const ids = await domCardIds(page);
  return ids.length === cardsOf((await boardState()).draft).length ? ids : null;
}, 30000);

for (const item of INSTRUCTIONS) {
  await checker.check(`[${item.id}] ${item.instruction}`, async () => {
    const before = (await boardState()).draft;
    const beforeUpdatedAt = (await boardState()).updatedAt;

    const responsePromise = page.waitForResponse(
      (response) => response.url().includes('/api/v1/ai/board'),
      { timeout: llmTimeoutMs },
    );
    const started = Date.now();
    await page.fill('.ai-composer textarea', item.instruction);
    await page.click('.ai-composer button.is-primary');
    const response = await responsePromise;
    const elapsedMs = Date.now() - started;
    const result = await response.json();
    assert(response.status() === 200, `接口返回 ${response.status()}：${JSON.stringify(result).slice(0, 400)}`);
    assert(result.source === 'llm', `应走大模型通道，实际 source=${result.source}`);
    assert(result.validation?.ok === true, `看板校验未通过：${JSON.stringify(result.validation)}`);

    const after = await waitFor(async () => {
      const state = await boardState();
      const ids = await domCardIds(page);
      const draftIds = cardsOf(state.draft).map((card) => card.id);
      const sameDom =
        ids.length === draftIds.length && draftIds.every((id) => ids.includes(id));
      return sameDom ? state.draft : null;
    }, 20000);

    const domIds = await domCardIds(page);
    const draftIds = cardsOf(after).map((card) => card.id);
    assert(
      domIds.length === draftIds.length && draftIds.every((id) => domIds.includes(id)),
      `画布与草稿不一致：DOM=${domIds.join(',')} 草稿=${draftIds.join(',')}`,
    );
    assertNoOverlap(after);
    await assertBoardFits(page);

    const detail = item.verify(before, after, result);
    const screenshot = await shot(page, `ai-${item.id}.png`);
    const measurement = {
      id: item.id,
      instruction: item.instruction,
      source: result.source,
      attempts: result.attempts,
      appliedCount: result.appliedCount,
      unchanged: result.unchanged ?? false,
      reply: result.reply,
      notes: result.notes ?? [],
      llmLatencyMs: result.llm?.latencyMs ?? null,
      elapsedMs,
      beforeIds: cardsOf(before).map((card) => card.id),
      afterIds: draftIds,
      detail,
      screenshot,
    };
    measurements.push(measurement);
    if (item.id === 'chitchat') {
      const state = await boardState();
      assert(state.updatedAt === beforeUpdatedAt, `闲聊不应写库：updatedAt ${beforeUpdatedAt} → ${state.updatedAt}`);
    }
    return {
      reply: String(result.reply).replace(/\s+/g, ' ').slice(0, 80),
      attempts: result.attempts,
      appliedCount: result.appliedCount,
      cards: `${cardsOf(before).length} → ${draftIds.length}`,
      elapsedMs,
    };
  });
}

await checker.check('页面无报错', async () => {
  assert(pageErrors.length === 0, `pageerror：${pageErrors.join(' | ')}`);
  assert(consoleErrors.length === 0, `console.error：${consoleErrors.join(' | ')}`);
  assert(badResponses.length === 0, `失败响应：${badResponses.join(' | ')}`);
  return { pageErrors: 0, consoleErrors: 0, badResponses: 0 };
});

await context.close();
await browser.close();

const summary = checker.summary();
writeReport(String(args.report || ''), {
  base,
  viewport,
  llmTimeoutMs,
  instructions: INSTRUCTIONS.map((item) => item.instruction),
  measurements,
  summary,
});

console.log(`\n${summary.label}: ${summary.passed} 通过 / ${summary.failed} 失败`);
process.exit(summary.failed === 0 ? 0 : 1);
