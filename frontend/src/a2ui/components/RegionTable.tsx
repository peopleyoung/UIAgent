import type { ReactA2uiComponentProps } from '@a2ui/react';
import type { GridLayout } from '../../api/types';
import { asArray, asNumber, asRecord, asString, formatScalar } from '../values';
import { CardShell } from './CardShell';

export interface RegionTableProps {
  title?: unknown;
  rows?: unknown;
  columns?: unknown;
  maxRows?: unknown;
  layout?: GridLayout;
}

const DEFAULT_COLUMNS = ['id', 'area', 'bbox', 'centroid'];
const LABELS: Record<string, string> = { id: '编号', area: '面积', bbox: '外接框', centroid: '质心' };

function cellText(value: unknown): string {
  if (Array.isArray(value)) {
    return value.map((item) => (typeof item === 'number' ? String(Math.round(item * 100) / 100) : String(item))).join(', ');
  }
  return formatScalar(value);
}

/** 区域表格：rows 既可以是数组，也可以是 regions 端口值 {count, truncated, items}。 */
export function RegionTableView({ props }: ReactA2uiComponentProps<RegionTableProps>) {
  const title = asString(props.title);
  const columns = asArray(props.columns).map((item) => asString(item)).filter((item) => item !== '');
  const activeColumns = columns.length > 0 ? columns : DEFAULT_COLUMNS;
  const maxRows = asNumber(props.maxRows) ?? 20;
  const container = asRecord(props.rows);
  const items = container && Array.isArray(container.items) ? container.items : asArray(props.rows);
  const count = container ? asNumber(container.count) ?? items.length : items.length;
  const truncated = container?.truncated === true;
  const visible = items.slice(0, maxRows);

  return (
    <CardShell title={title} layout={props.layout} className="card-table">
      {visible.length === 0 ? (
        <div className="card-empty">暂无区域</div>
      ) : (
        <div className="table-scroll">
          <table className="region-table">
            <thead>
              <tr>
                {activeColumns.map((column) => (
                  <th key={column}>{LABELS[column] ?? column}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {visible.map((raw, index) => {
                const row = asRecord(raw) ?? {};
                return (
                  <tr key={index}>
                    {activeColumns.map((column) => (
                      <td key={column}>{cellText(row[column])}</td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <div className="table-foot">
        共 {count} 个区域{truncated ? '（已截断）' : ''}
        {items.length > visible.length ? ` · 仅显示前 ${visible.length} 个` : ''}
      </div>
    </CardShell>
  );
}
