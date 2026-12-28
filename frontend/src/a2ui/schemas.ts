/**
 * 组件属性契约：与 backend/src/uiagent/a2ui/catalog/vision_catalog.json 逐字段对应。
 *
 * 绑定属性必须用官方 dynamic* helper，否则通用绑定器不会解析 {"@path": ...}。
 * 组件 API 的 schema 不包含 id / component 这两个信封字段。
 */

import { z } from 'zod';
import { ActionSchema, childList, dynamicBoolean, dynamicString, dynamicValue } from '@a2ui/web_core/v1_0';

export const GridLayoutSchema = z.object({
  x: z.number().int().min(0).max(11),
  y: z.number().int().min(0),
  w: z.number().int().min(1).max(12),
  h: z.number().int().min(1).max(24),
});

export const BoardGridSchema = z.object({
  columns: z.number().int().min(1).max(24).optional(),
  rowHeight: z.number().int().min(16).max(400).optional(),
  children: childList(),
});

export const VisionImageSchema = z.object({
  title: dynamicString(),
  caption: dynamicString().optional(),
  imageId: dynamicString(),
  imageUrl: dynamicString().optional(),
  overlays: dynamicValue().optional(),
  status: dynamicString().optional(),
  verdict: dynamicValue().optional(),
  showOverlays: dynamicBoolean().optional(),
  layout: GridLayoutSchema,
});

export const RegionTableSchema = z.object({
  title: dynamicString(),
  rows: dynamicValue(),
  columns: z.array(z.string()).optional(),
  maxRows: z.number().int().min(1).max(500).optional(),
  layout: GridLayoutSchema,
});

export const KpiValueSchema = z.object({
  label: dynamicString(),
  value: dynamicValue(),
  unit: dynamicString().optional(),
  subtext: dynamicString().optional(),
  tone: dynamicString().optional(),
  layout: GridLayoutSchema,
});

export const OkNgLampSchema = z.object({
  label: dynamicString(),
  value: dynamicValue(),
  subtext: dynamicString().optional(),
  layout: GridLayoutSchema,
});

export const TextValueSchema = z.object({
  label: dynamicString(),
  text: dynamicValue(),
  multiline: z.boolean().optional(),
  layout: GridLayoutSchema,
});

export const JsonValueSchema = z.object({
  label: dynamicString(),
  value: dynamicValue(),
  maxDepth: z.number().int().min(1).max(10).optional(),
  layout: GridLayoutSchema,
});

export const TrendChartSchema = z.object({
  label: dynamicString(),
  values: dynamicValue(),
  maxPoints: z.number().int().min(2).max(500).optional(),
  unit: dynamicString().optional(),
  layout: GridLayoutSchema,
});

export const ActionButtonSchema = z.object({
  label: dynamicString(),
  action: ActionSchema,
  disabled: dynamicBoolean().optional(),
  layout: GridLayoutSchema,
});

export const COMPONENT_APIS = {
  BoardGrid: { name: 'BoardGrid', schema: BoardGridSchema },
  VisionImage: { name: 'VisionImage', schema: VisionImageSchema },
  RegionTable: { name: 'RegionTable', schema: RegionTableSchema },
  KpiValue: { name: 'KpiValue', schema: KpiValueSchema },
  OkNgLamp: { name: 'OkNgLamp', schema: OkNgLampSchema },
  TextValue: { name: 'TextValue', schema: TextValueSchema },
  JsonValue: { name: 'JsonValue', schema: JsonValueSchema },
  TrendChart: { name: 'TrendChart', schema: TrendChartSchema },
  ActionButton: { name: 'ActionButton', schema: ActionButtonSchema },
} as const;

export type ComponentName = keyof typeof COMPONENT_APIS;
