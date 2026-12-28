import type { ReactA2uiComponentProps } from '@a2ui/react';
import type { GridLayout } from '../../api/types';
import { asString, formatScalar } from '../values';
import { CardShell } from './CardShell';

export interface TextValueProps {
  label?: unknown;
  text?: unknown;
  multiline?: unknown;
  layout?: GridLayout;
}

export function TextValueView({ props }: ReactA2uiComponentProps<TextValueProps>) {
  const label = asString(props.label);
  const multiline = props.multiline === true;
  const text = typeof props.text === 'string' ? props.text : formatScalar(props.text);
  return (
    <CardShell title={label} layout={props.layout} className="card-text">
      <div className={multiline ? 'text-value is-multiline' : 'text-value'}>{text}</div>
    </CardShell>
  );
}
