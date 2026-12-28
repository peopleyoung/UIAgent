import { describe, expect, it } from 'vitest';
import {
  asArray,
  asBoolean,
  asNumber,
  asRecord,
  asString,
  bindingPathOf,
  formatPoint,
  formatScalar,
  nodeIdFromPath,
} from './values';

describe('asString', () => {
  it('字符串原样返回，数字与布尔转成文本', () => {
    expect(asString('abc')).toBe('abc');
    expect(asString(12)).toBe('12');
    expect(asString(false)).toBe('false');
  });

  it('null、undefined 与对象回退到默认值', () => {
    expect(asString(null)).toBe('');
    expect(asString(undefined, '无')).toBe('无');
    expect(asString({ a: 1 }, '无')).toBe('无');
  });
});

describe('asNumber', () => {
  it('数字与数字字符串都能解析', () => {
    expect(asNumber(3.5)).toBe(3.5);
    expect(asNumber('42')).toBe(42);
    expect(asNumber(' 7 ')).toBe(7);
  });

  it('非法输入返回 null', () => {
    expect(asNumber('abc')).toBeNull();
    expect(asNumber('')).toBeNull();
    expect(asNumber(null)).toBeNull();
    expect(asNumber(Number.NaN)).toBeNull();
  });
});

describe('asBoolean', () => {
  it('布尔、数字与 OK/NG 文本都能判定', () => {
    expect(asBoolean(true)).toBe(true);
    expect(asBoolean(1)).toBe(true);
    expect(asBoolean('OK')).toBe(true);
    expect(asBoolean('yes')).toBe(true);
  });

  it('反向取值同样成立，无法判定时返回 null', () => {
    expect(asBoolean(false)).toBe(false);
    expect(asBoolean(0)).toBe(false);
    expect(asBoolean('NG')).toBe(false);
    expect(asBoolean('unknown')).toBeNull();
    expect(asBoolean({})).toBeNull();
  });
});

describe('asArray', () => {
  it('数组原样返回，{items} 包装取 items', () => {
    expect(asArray([1, 2])).toEqual([1, 2]);
    expect(asArray({ items: [3] })).toEqual([3]);
  });

  it('其他值返回空数组', () => {
    expect(asArray(null)).toEqual([]);
    expect(asArray({ a: 1 })).toEqual([]);
    expect(asArray('text')).toEqual([]);
  });
});

describe('asRecord', () => {
  it('只接受非数组对象', () => {
    expect(asRecord({ a: 1 })).toEqual({ a: 1 });
    expect(asRecord([1])).toBeNull();
    expect(asRecord(null)).toBeNull();
  });
});

describe('formatScalar', () => {
  it('整数不带小数，非整数保留三位有效小数', () => {
    expect(formatScalar(100)).toBe('100');
    expect(formatScalar(0.5)).toBe('0.5');
    expect(formatScalar(1.2004)).toBe('1.2');
  });

  it('布尔、空值与对象都有可读文本', () => {
    expect(formatScalar(true)).toBe('是');
    expect(formatScalar(false)).toBe('否');
    expect(formatScalar(null)).toBe('—');
    expect(formatScalar({ a: 1 })).toBe('{"a":1}');
  });
});

describe('formatPoint', () => {
  it('坐标数组按两位小数拼接', () => {
    expect(formatPoint([1.234, 5.678])).toBe('1.23, 5.68');
    expect(formatPoint(7)).toBe('7');
  });
});

describe('绑定路径工具', () => {
  it('nodeIdFromPath 只认 /live/nodes/<id>/', () => {
    expect(nodeIdFromPath('/live/nodes/n1/outputs/image')).toBe('n1');
    expect(nodeIdFromPath('/live/globals/ProductTotal')).toBeNull();
    expect(nodeIdFromPath(42)).toBeNull();
  });

  it('bindingPathOf 只认 {"@path": ...} 对象', () => {
    expect(bindingPathOf({ '@path': '/live/x' })).toBe('/live/x');
    expect(bindingPathOf('/live/x')).toBeNull();
    expect(bindingPathOf(null)).toBeNull();
  });
});
