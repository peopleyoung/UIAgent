import { describe, expect, it } from 'vitest';
import type { BoardComponent, ManifestNode } from '../api/types';
import {
  bind,
  boardRows,
  buildCardForPort,
  cardTitleOf,
  cardsOf,
  componentForValueType,
  defaultSize,
  findSlot,
  makeCardId,
  nodeIdOfCard,
  portPath,
  portRefOfCard,
  rootOf,
  sanitizeId,
  syncChildren,
  tidyLayout,
  usesTitleProp,
  withCard,
  withoutCard,
  applyBinding,
} from './boardModel';

const NODE: ManifestNode = {
  id: 'n1',
  displayName: '二值化',
  opId: 'indusmind.binarization',
  contractVersion: 1,
  recipeContractVersion: 1,
  registryContractVersion: 1,
  enabled: true,
  instanceNumber: 1,
  supported: true,
  params: [],
  inputPorts: [{ id: 'image', label: '输入图像', valueType: 'image' }],
  outputPorts: [
    { id: 'image', label: '输出图像', valueType: 'gray_image' },
    { id: 'regions', label: '区域', valueType: 'regions' },
  ],
  intermediatePorts: [],
  layout: null,
  sourceOverride: null,
  edges: [],
};

function card(id: string, layout: { x: number; y: number; w: number; h: number }): BoardComponent {
  return { id, component: 'KpiValue', label: id, value: bind('/live/globals/x'), layout };
}

const BOARD: BoardComponent[] = [
  { id: 'root', component: 'BoardGrid', columns: 12, rowHeight: 96, children: ['a', 'b'] },
  card('a', { x: 0, y: 0, w: 6, h: 2 }),
  card('b', { x: 6, y: 4, w: 6, h: 2 }),
];

describe('绑定与路径', () => {
  it('bind 生成官方 {"@path": ...} 结构', () => {
    expect(bind('/live/globals/ProductTotal')).toEqual({ '@path': '/live/globals/ProductTotal' });
  });

  it('portPath 拼出节点端口路径', () => {
    expect(portPath('n1', 'outputs', 'image')).toBe('/live/nodes/n1/outputs/image');
    expect(portPath('n1', 'intermediates', 'mask')).toBe('/live/nodes/n1/intermediates/mask');
  });
});

describe('组件选型', () => {
  it('按端口值类型挑选组件', () => {
    expect(componentForValueType('image')).toBe('VisionImage');
    expect(componentForValueType('gray_image')).toBe('VisionImage');
    expect(componentForValueType('regions')).toBe('RegionTable');
    expect(componentForValueType('boolean')).toBe('OkNgLamp');
    expect(componentForValueType('number')).toBe('KpiValue');
    expect(componentForValueType('integer')).toBe('KpiValue');
    expect(componentForValueType('string')).toBe('TextValue');
    expect(componentForValueType('json')).toBe('JsonValue');
  });

  it('defaultSize 给每种组件一个默认尺寸', () => {
    expect(defaultSize('VisionImage')).toEqual({ w: 4, h: 6 });
    expect(defaultSize('Unknown')).toEqual({ w: 4, h: 2 });
  });

  it('usesTitleProp 区分 title 与 label', () => {
    expect(usesTitleProp('VisionImage')).toBe(true);
    expect(usesTitleProp('RegionTable')).toBe(true);
    expect(usesTitleProp('KpiValue')).toBe(false);
  });
});

describe('卡片 id', () => {
  it('sanitizeId 只保留标识符字符', () => {
    expect(sanitizeId('node-01/a b')).toBe('node_01_a_b');
  });

  it('makeCardId 避免与已有 id 冲突，且不以数字开头', () => {
    expect(makeCardId('out', 'n1', 'image', [])).toBe('out_n1_image');
    expect(makeCardId('out', 'n1', 'image', ['out_n1_image'])).toBe('out_n1_image_2');
    expect(makeCardId('out', 'n1', 'image', ['out_n1_image', 'out_n1_image_2'])).toBe('out_n1_image_3');
    expect(makeCardId('2out', 'n1', 'image', [])).toBe('_2out_n1_image');
  });
});

describe('布局工具', () => {
  it('cardsOf 只取带 layout 的非 root 组件', () => {
    expect(cardsOf(BOARD).map((item) => item.id)).toEqual(['a', 'b']);
    expect(rootOf(BOARD)?.id).toBe('root');
  });

  it('findSlot 找到第一个不重叠的空位', () => {
    expect(findSlot(BOARD, 6, 2)).toEqual({ x: 6, y: 0, w: 6, h: 2 });
    expect(findSlot([], 4, 6)).toEqual({ x: 0, y: 0, w: 4, h: 6 });
  });

  it('tidyLayout 按视觉顺序货架式重排并保留宽高', () => {
    const messy: BoardComponent[] = [
      { id: 'root', component: 'BoardGrid', children: ['c1', 'c2', 'c3'] },
      card('c1', { x: 8, y: 6, w: 6, h: 2 }),
      card('c2', { x: 0, y: 0, w: 6, h: 2 }),
      card('c3', { x: 2, y: 3, w: 6, h: 2 }),
    ];
    const tidied = tidyLayout(messy);
    expect(tidied.find((item) => item.id === 'c2')?.layout).toEqual({ x: 0, y: 0, w: 6, h: 2 });
    expect(tidied.find((item) => item.id === 'c3')?.layout).toEqual({ x: 6, y: 0, w: 6, h: 2 });
    expect(tidied.find((item) => item.id === 'c1')?.layout).toEqual({ x: 0, y: 2, w: 6, h: 2 });
  });

  it('boardRows 取最大下沿行', () => {
    expect(boardRows(BOARD)).toBe(6);
    expect(boardRows([])).toBe(0);
  });
});

describe('卡片绑定解析', () => {
  it('nodeIdOfCard 从任意 @path 取节点 id', () => {
    expect(nodeIdOfCard(BOARD[1])).toBeNull();
    const image: BoardComponent = {
      id: 'img',
      component: 'VisionImage',
      title: '图',
      imageId: bind('/live/nodes/n1/outputs/image/imageId'),
      layout: { x: 0, y: 0, w: 4, h: 6 },
    };
    expect(nodeIdOfCard(image)).toBe('n1');
  });

  it('portRefOfCard 解析节点、方向与端口', () => {
    const table: BoardComponent = {
      id: 'regions',
      component: 'RegionTable',
      title: '区域',
      rows: bind('/live/nodes/n1/outputs/regions/items'),
      layout: { x: 0, y: 0, w: 6, h: 4 },
    };
    expect(portRefOfCard(table)).toEqual({ nodeId: 'n1', direction: 'outputs', portId: 'regions' });
    expect(portRefOfCard(BOARD[1])).toBeNull();
  });

  it('cardTitleOf 优先取标题文本', () => {
    expect(cardTitleOf(BOARD[1])).toBe('a');
    expect(cardTitleOf({ id: 'x', component: 'KpiValue' })).toBe('x');
  });
});

describe('applyBinding', () => {
  it('VisionImage 同时绑定图像 id、url、叠加层、节点状态与判定', () => {
    const next = applyBinding(
      { id: 'img', component: 'VisionImage', title: '图', imageId: bind('/old'), layout: { x: 0, y: 0, w: 4, h: 6 } },
      '/live/nodes/n1/outputs/image',
      'n1',
    );
    expect(next.imageId).toEqual(bind('/live/nodes/n1/outputs/image/imageId'));
    expect(next.imageUrl).toEqual(bind('/live/nodes/n1/outputs/image/imageUrl'));
    expect(next.overlays).toEqual(bind('/live/nodes/n1/outputs/image/overlays'));
    expect(next.status).toEqual(bind('/live/nodes/n1/meta/status'));
    expect(next.verdict).toEqual(bind('/live/nodes/n1/meta/okNg'));
  });

  it('其余组件只改主数据属性，动作按钮不变', () => {
    const table = applyBinding({ id: 't', component: 'RegionTable', title: 't', rows: bind('/old') }, '/live/x', 'n1');
    expect(table.rows).toEqual(bind('/live/x'));
    const button = applyBinding({ id: 'b', component: 'ActionButton', label: 'b', action: {} }, '/live/x', 'n1');
    expect(button).toEqual({ id: 'b', component: 'ActionButton', label: 'b', action: {} });
  });
});

describe('结构增删', () => {
  it('syncChildren 让 root.children 覆盖全部卡片', () => {
    const next = syncChildren([...BOARD, card('c', { x: 0, y: 6, w: 4, h: 2 })]);
    expect(next[0].children).toEqual(['a', 'b', 'c']);
  });

  it('withCard 新增卡片并同步 children，同 id 则替换', () => {
    const added = withCard(BOARD, card('c', { x: 0, y: 6, w: 4, h: 2 }));
    expect(added).toHaveLength(4);
    expect(added[0].children).toEqual(['a', 'b', 'c']);
    const replaced = withCard(BOARD, { ...card('a', { x: 1, y: 1, w: 4, h: 2 }), label: '新标题' });
    expect(replaced).toHaveLength(3);
    expect(replaced[1].label).toBe('新标题');
  });

  it('withoutCard 删除卡片并从 children 移除', () => {
    const next = withoutCard(BOARD, 'a');
    expect(next.map((item) => item.id)).toEqual(['root', 'b']);
    expect(next[0].children).toEqual(['b']);
  });
});

describe('buildCardForPort', () => {
  it('图像端口生成 VisionImage 卡片并落在空位', () => {
    const created = buildCardForPort(NODE, 'outputs', NODE.outputPorts[0], BOARD);
    expect(created.component).toBe('VisionImage');
    expect(created.id).toBe('out_n1_image');
    expect(created.title).toBe('二值化 · 输出图像');
    expect(created.imageId).toEqual(bind('/live/nodes/n1/outputs/image/imageId'));
    expect(created.layout).toEqual({ x: 0, y: 2, w: 4, h: 6 });
  });

  it('区域端口生成 RegionTable 卡片', () => {
    const created = buildCardForPort(NODE, 'outputs', NODE.outputPorts[1], []);
    expect(created.component).toBe('RegionTable');
    expect(created.rows).toEqual(bind('/live/nodes/n1/outputs/regions'));
    expect(created.maxRows).toBe(20);
  });
});
