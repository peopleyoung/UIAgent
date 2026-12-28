import type { FC } from 'react';
import {
  createComponentImplementation,
  type NodeViewProps,
  type ReactComponentImplementation,
} from '@a2ui/react';
import { ComponentIdContext } from './context';
import { COMPONENT_APIS } from './schemas';
import { ActionButtonView } from './components/ActionButton';
import { BoardGridView } from './components/BoardGrid';
import { JsonValueView } from './components/JsonValue';
import { KpiValueView } from './components/KpiValue';
import { OkNgLampView } from './components/OkNgLamp';
import { RegionTableView } from './components/RegionTable';
import { TextValueView } from './components/TextValue';
import { TrendChartView } from './components/TrendChart';
import { VisionImageView } from './components/VisionImage';

/** 官方 view 只给 node / buildChild，这里包一层把 componentId 通过上下文补进渲染函数。 */
function withComponentId(impl: ReactComponentImplementation): ReactComponentImplementation {
  const Base = impl.view;
  if (!Base) return impl;
  const View: FC<NodeViewProps> = ({ node, buildChild }) => (
    <ComponentIdContext.Provider value={node.componentId}>
      <Base node={node} buildChild={buildChild} />
    </ComponentIdContext.Provider>
  );
  return { ...impl, view: View };
}

export const REGISTRY: Record<string, ReactComponentImplementation> = {
  BoardGrid: withComponentId(createComponentImplementation(COMPONENT_APIS.BoardGrid, BoardGridView)),
  VisionImage: withComponentId(createComponentImplementation(COMPONENT_APIS.VisionImage, VisionImageView)),
  RegionTable: withComponentId(createComponentImplementation(COMPONENT_APIS.RegionTable, RegionTableView)),
  KpiValue: withComponentId(createComponentImplementation(COMPONENT_APIS.KpiValue, KpiValueView)),
  OkNgLamp: withComponentId(createComponentImplementation(COMPONENT_APIS.OkNgLamp, OkNgLampView)),
  TextValue: withComponentId(createComponentImplementation(COMPONENT_APIS.TextValue, TextValueView)),
  JsonValue: withComponentId(createComponentImplementation(COMPONENT_APIS.JsonValue, JsonValueView)),
  TrendChart: withComponentId(createComponentImplementation(COMPONENT_APIS.TrendChart, TrendChartView)),
  ActionButton: withComponentId(createComponentImplementation(COMPONENT_APIS.ActionButton, ActionButtonView)),
};
