import type { ReactA2uiComponentProps } from '@a2ui/react';
import type { GridLayout } from '../../api/types';
import { asBoolean, asRecord, asString } from '../values';
import { CardShell } from './CardShell';

export interface OkNgLampProps {
  label?: unknown;
  value?: unknown;
  subtext?: unknown;
  layout?: GridLayout;
}

export type LampState = 'ok' | 'ng' | 'idle';

const NESTED_KEYS = ['okNg', 'ok', 'result', 'verdict', 'value'];

const EXEC_STATUS_SUBTEXT: Record<string, string> = {
  error: '执行异常',
  idle: '未运行',
  skipped: '已跳过',
  empty: '无输出',
  unsupported: '算子未支持',
};

/** 节点执行状态码不直接外露：ok/ng 与判定灯重复，其余映射成中文。 */
export function lampSubtext(value: unknown): string {
  const text = asString(value).trim();
  if (!text) return '';
  const code = text.toLowerCase();
  if (code === 'ok' || code === 'ng') return '';
  return EXEC_STATUS_SUBTEXT[code] ?? text;
}

/** 判定灯状态：布尔、1/0、"OK"/"NG" 字符串，或带 okNg 字段的对象。 */
export function lampState(value: unknown, depth = 0): LampState {
  const direct = asBoolean(value);
  if (direct !== null) return direct ? 'ok' : 'ng';
  if (depth > 3) return 'idle';
  const record = asRecord(value);
  if (!record) return 'idle';
  for (const key of NESTED_KEYS) {
    if (key in record) {
      const nested = lampState(record[key], depth + 1);
      if (nested !== 'idle') return nested;
    }
  }
  return 'idle';
}

export function OkNgLampView({ props }: ReactA2uiComponentProps<OkNgLampProps>) {
  const label = asString(props.label);
  const subtext = lampSubtext(props.subtext);
  const state = lampState(props.value);
  return (
    <CardShell title={label} layout={props.layout} className={`card-lamp is-${state}`}>
      <div className="lamp" data-lamp-state={state}>
        <span className="lamp-dot" />
        <span className="lamp-text">{state === 'ok' ? 'OK' : state === 'ng' ? 'NG' : '—'}</span>
      </div>
      {subtext ? <div className="lamp-sub">{subtext}</div> : null}
    </CardShell>
  );
}
