import { describe, expect, it } from 'vitest';
import { lampState, lampSubtext } from './OkNgLamp';
import { clipJson } from './JsonValue';
import { trendPoints } from './TrendChart';
import { normalizeShapes, visionBadge, visionBodyState } from './VisionImage';

describe('lampState', () => {
  it('布尔与 1/0 直接判定', () => {
    expect(lampState(true)).toBe('ok');
    expect(lampState(false)).toBe('ng');
    expect(lampState(1)).toBe('ok');
    expect(lampState(0)).toBe('ng');
  });

  it('OK / NG 文本可以判定', () => {
    expect(lampState('OK')).toBe('ok');
    expect(lampState('ng')).toBe('ng');
  });

  it('带 okNg / verdict 字段的对象会逐层下钻', () => {
    expect(lampState({ okNg: true })).toBe('ok');
    expect(lampState({ verdict: { ok: false } })).toBe('ng');
    expect(lampState({ result: 'NG' })).toBe('ng');
  });

  it('无法判定时停在 idle', () => {
    expect(lampState({})).toBe('idle');
    expect(lampState('maybe')).toBe('idle');
    expect(lampState(null)).toBe('idle');
  });
});

describe('lampSubtext', () => {
  it('ok / ng 与判定灯重复，不再显示', () => {
    expect(lampSubtext('ok')).toBe('');
    expect(lampSubtext('NG')).toBe('');
  });

  it('其余执行状态码映射成中文，不外露裸英文', () => {
    expect(lampSubtext('error')).toBe('执行异常');
    expect(lampSubtext('idle')).toBe('未运行');
    expect(lampSubtext('skipped')).toBe('已跳过');
    expect(lampSubtext('empty')).toBe('无输出');
    expect(lampSubtext('unsupported')).toBe('算子未支持');
  });

  it('空值与自定义文案原样通过', () => {
    expect(lampSubtext(null)).toBe('');
    expect(lampSubtext('  ')).toBe('');
    expect(lampSubtext('耗时 12.3 ms')).toBe('耗时 12.3 ms');
  });
});

describe('visionBadge', () => {
  it('verdict 为真显示绿色 OK，为假显示红色 NG', () => {
    expect(visionBadge('ok', true)).toEqual({ text: 'OK', tone: 'ok' });
    expect(visionBadge('ok', false)).toEqual({ text: 'NG', tone: 'ng' });
  });

  it('verdict 兼容 OK/NG 字符串与带 okNg 字段的对象', () => {
    expect(visionBadge('ok', 'OK')).toEqual({ text: 'OK', tone: 'ok' });
    expect(visionBadge('ok', 'ng')).toEqual({ text: 'NG', tone: 'ng' });
    expect(visionBadge('ok', { okNg: true })).toEqual({ text: 'OK', tone: 'ok' });
  });

  it('执行异常优先于判定结果', () => {
    expect(visionBadge('error', true)).toEqual({ text: '执行异常', tone: 'error' });
    expect(visionBadge('ERROR', false)).toEqual({ text: '执行异常', tone: 'error' });
  });

  it('没有判定结果且未报错时不显示角标，旧 status=ok 也不给裸 ok', () => {
    expect(visionBadge('ok', null)).toBeNull();
    expect(visionBadge('ok', undefined)).toBeNull();
    expect(visionBadge('ng', null)).toBeNull();
    expect(visionBadge('idle', null)).toBeNull();
    expect(visionBadge(undefined, undefined)).toBeNull();
    expect(visionBadge('ok', 'maybe')).toBeNull();
  });
});

describe('clipJson', () => {
  it('超过深度的对象折叠成摘要', () => {
    expect(clipJson({ a: { b: { c: 1 } } }, 0, 2)).toEqual({ a: { b: '{… 1 项}' } });
  });

  it('超过深度的数组折叠成摘要，标量保持原值', () => {
    expect(clipJson([[1]], 0, 1)).toEqual(['[… 1 项]']);
    expect(clipJson([1, 2, 3], 0, 1)).toEqual([1, 2, 3]);
  });
});

describe('trendPoints', () => {
  it('数组与 {points|values|items} 包装都能取到数字', () => {
    expect(trendPoints([1, 2, '3'])).toEqual([1, 2, 3]);
    expect(trendPoints({ points: [4, 5] })).toEqual([4, 5]);
    expect(trendPoints({ values: [6] })).toEqual([6]);
    expect(trendPoints({ items: [7, 8] })).toEqual([7, 8]);
  });

  it('非数字项被丢弃，空值返回空数组', () => {
    expect(trendPoints([1, 'x', null, 2])).toEqual([1, 2]);
    expect(trendPoints({})).toEqual([]);
    expect(trendPoints('text')).toEqual([]);
  });
});

describe('normalizeShapes', () => {
  it('矩形保留坐标与色调', () => {
    const shapes = normalizeShapes([{ kind: 'rect', x: 1, y: 2, w: 3, h: 4, tone: 'ok' }]);
    expect(shapes).toHaveLength(1);
    expect(shapes[0]).toMatchObject({ kind: 'rect', x: 1, y: 2, w: 3, h: 4, tone: 'ok' });
  });

  it('多边形保留点列，缺省字段回落默认值', () => {
    const shapes = normalizeShapes([{ kind: 'polygon', points: [[0, 0], [2, 2], ['x', 1]] }]);
    expect(shapes[0].points).toEqual([[0, 0], [2, 2]]);
    expect(shapes[0].tone).toBe('info');
    expect(shapes[0].text).toBe('');
  });

  it('非数组输入返回空列表', () => {
    expect(normalizeShapes(null)).toEqual([]);
    expect(normalizeShapes([null, 3])).toEqual([]);
  });
});

describe('visionBodyState', () => {
  it('有 URL 且未失败时渲染图像', () => {
    expect(visionBodyState('/api/v1/frames/frm_1', 'frm_1', false)).toBe('image');
  });

  it('加载失败按失效处理', () => {
    expect(visionBodyState('/api/v1/frames/frm_1', 'frm_1', true)).toBe('expired');
  });

  it('帧被淘汰（后端把 imageUrl 置空）时按失效处理，不再发请求', () => {
    expect(visionBodyState('', 'frm_1', false)).toBe('expired');
  });

  it('既没有帧也没有 URL 时是空态', () => {
    expect(visionBodyState('', '', false)).toBe('empty');
  });
});
