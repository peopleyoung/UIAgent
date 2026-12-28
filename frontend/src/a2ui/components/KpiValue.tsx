import type { ReactA2uiComponentProps } from '@a2ui/react';
import type { GridLayout } from '../../api/types';
import { asString, formatScalar } from '../values';
import { CardShell } from './CardShell';

export interface KpiValueProps {
  label?: unknown;
  value?: unknown;
  unit?: unknown;
  subtext?: unknown;
  tone?: unknown;
  layout?: GridLayout;
}

const TONES = new Set(['neutral', 'good', 'bad', 'warn']);

export function KpiValueView({ props }: ReactA2uiComponentProps<KpiValueProps>) {
  const label = asString(props.label);
  const unit = asString(props.unit);
  const subtext = asString(props.subtext);
  const tone = TONES.has(asString(props.tone)) ? asString(props.tone) : 'neutral';
  return (
    <CardShell title={label} layout={props.layout} className={`card-kpi tone-${tone}`}>
      <div className="kpi-value">
        <span className="kpi-number">{formatScalar(props.value)}</span>
        {unit ? <span className="kpi-unit">{unit}</span> : null}
      </div>
      {subtext ? <div className="kpi-sub">{subtext}</div> : null}
    </CardShell>
  );
}
