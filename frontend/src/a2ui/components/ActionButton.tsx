import { useState } from 'react';
import type { ReactA2uiComponentProps } from '@a2ui/react';
import type { GridLayout } from '../../api/types';
import { asString } from '../values';
import { CardShell } from './CardShell';

export interface ActionButtonProps {
  label?: unknown;
  action?: unknown;
  disabled?: unknown;
  layout?: GridLayout;
}

/** 动作按钮：官方绑定器把 action 解析成可调用闭包，点击后 dispatch 到处理器的 ActionListener。 */
export function ActionButtonView({ props }: ReactA2uiComponentProps<ActionButtonProps>) {
  const label = asString(props.label, '执行');
  const disabled = props.disabled === true;
  const [busy, setBusy] = useState(false);

  const onClick = async () => {
    const action = props.action;
    if (typeof action !== 'function' || busy || disabled) return;
    setBusy(true);
    try {
      await (action as () => unknown)();
    } finally {
      setBusy(false);
    }
  };

  return (
    <CardShell title={label} layout={props.layout} className="card-action">
      <button type="button" className="action-button" onClick={onClick} disabled={disabled || busy}>
        {busy ? '执行中…' : label}
      </button>
    </CardShell>
  );
}
