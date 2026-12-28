import { describe, expect, it, vi } from 'vitest';
import {
  invalidateScheme,
  isStaleLive,
  liveSchemeEpoch,
  noteSchemeEpoch,
  schemeEpoch,
  schemeGeneration,
  subscribeSchemeChange,
} from './schemeEpoch';

describe('schemeEpoch', () => {
  it('没有声明代次的老数据一律放行', () => {
    expect(liveSchemeEpoch({ nodes: {} })).toBeNull();
    expect(liveSchemeEpoch(null)).toBeNull();
    expect(liveSchemeEpoch({ scheme: { epoch: 'x' } })).toBeNull();
    expect(isStaleLive({ nodes: {} })).toBe(false);
  });

  it('代次高水位只升不降，落后数据判定为过期', () => {
    noteSchemeEpoch(10);
    expect(schemeEpoch()).toBe(10);

    noteSchemeEpoch(9);
    expect(schemeEpoch()).toBe(10);

    expect(isStaleLive({ scheme: { epoch: 9 } })).toBe(true);
    expect(isStaleLive({ scheme: { epoch: 10 } })).toBe(false);
    expect(isStaleLive({ scheme: { epoch: 11 } })).toBe(false);
  });

  it('invalidateScheme 只推进本地失效计数并通知订阅者', () => {
    const before = schemeGeneration();
    const listener = vi.fn();
    const off = subscribeSchemeChange(listener);

    invalidateScheme();
    expect(schemeGeneration()).toBe(before + 1);
    expect(listener).toHaveBeenCalledTimes(1);

    // 记录服务端代次不推进失效计数：reload 自己拉到的 /state 不会把自己作废。
    noteSchemeEpoch(20);
    expect(schemeGeneration()).toBe(before + 1);
    expect(listener).toHaveBeenCalledTimes(2);

    off();
    invalidateScheme();
    expect(listener).toHaveBeenCalledTimes(2);
  });
});
