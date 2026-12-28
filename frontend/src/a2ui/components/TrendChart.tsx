import type { ReactA2uiComponentProps } from '@a2ui/react';
import type { GridLayout } from '../../api/types';
import { asArray, asNumber, asRecord, asString } from '../values';
import { CardShell } from './CardShell';

export interface TrendChartProps {
  label?: unknown;
  values?: unknown;
  maxPoints?: unknown;
  unit?: unknown;
  layout?: GridLayout;
}

const WIDTH = 320;
const HEIGHT = 80;
const PAD = 6;

/** 趋势点数：直接是数组，或包在 {points|values|items} 里的数组。 */
export function trendPoints(value: unknown): number[] {
  const record = asRecord(value);
  const nested = record
    ? (['points', 'values', 'items'] as const).map((key) => record[key]).find((item) => Array.isArray(item))
    : undefined;
  const list = Array.isArray(nested) ? nested : asArray(value);
  const points: number[] = [];
  for (const item of list) {
    const parsed = asNumber(item);
    if (parsed !== null) points.push(parsed);
  }
  return points;
}

export function TrendChartView({ props }: ReactA2uiComponentProps<TrendChartProps>) {
  const label = asString(props.label);
  const unit = asString(props.unit);
  const maxPoints = asNumber(props.maxPoints) ?? 60;
  const points = trendPoints(props.values).slice(-maxPoints);

  if (points.length === 0) {
    return (
      <CardShell title={label} layout={props.layout} className="card-trend">
        <div className="card-empty">暂无数据</div>
      </CardShell>
    );
  }

  const min = Math.min(...points);
  const max = Math.max(...points);
  const span = max - min || 1;
  const coords = points.map((value, index) => {
    const x = points.length === 1 ? WIDTH / 2 : PAD + (index / (points.length - 1)) * (WIDTH - PAD * 2);
    const y = HEIGHT - PAD - ((value - min) / span) * (HEIGHT - PAD * 2);
    return [x, y] as const;
  });
  const line = coords.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ');
  const area = `${coords[0][0].toFixed(1)},${HEIGHT - PAD} ${line} ${coords[coords.length - 1][0].toFixed(1)},${HEIGHT - PAD}`;
  const last = points[points.length - 1];
  const [lastX, lastY] = coords[coords.length - 1];

  return (
    <CardShell title={label} layout={props.layout} className="card-trend">
      <svg className="trend-svg" viewBox={`0 0 ${WIDTH} ${HEIGHT}`} preserveAspectRatio="none" role="img" aria-label={label}>
        <polygon className="trend-area" points={area} />
        <polyline className="trend-line" points={line} />
        <circle className="trend-dot" cx={lastX} cy={lastY} r={3} />
      </svg>
      <div className="trend-foot">
        <span>
          最新 <b>{last}</b>
          {unit}
        </span>
        <span>
          最小 {min}
          {unit}
        </span>
        <span>
          最大 {max}
          {unit}
        </span>
        <span>{points.length} 点</span>
      </div>
    </CardShell>
  );
}
