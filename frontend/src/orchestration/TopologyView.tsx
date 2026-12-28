import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { Manifest, ManifestFlow, ManifestNode, ManifestQueue } from '../api/types';

export interface TopologyViewProps {
  manifest: Manifest;
  selectedNodeId: string | null;
  onSelectNode: (nodeId: string) => void;
}

const TITLE_H = 24;
const CHIP_W = 152;
const CHIP_H = 22;
const CHIP_GAP = 8;
const CHIP_ROW_H = 26;
const CORRIDOR = 14;
const MAX_NODE_W = 172;
const MIN_NODE_W = 96;
const MAX_GAP_X = 56;
const MIN_GAP_X = 18;
const MIN_ZOOM = 0.5;
const MAX_ZOOM = 1.6;
const SCROLL_PAD = 24;
const DEFAULT_BOX = { w: 1280, h: 720 };

const VERTICAL_STEPS = [
  { nodeH: 66, gapY: 16, lanePad: 16, laneGap: 16 },
  { nodeH: 60, gapY: 13, lanePad: 14, laneGap: 13 },
  { nodeH: 56, gapY: 11, lanePad: 12, laneGap: 11 },
  { nodeH: 52, gapY: 10, lanePad: 10, laneGap: 10 },
  { nodeH: 50, gapY: 8, lanePad: 10, laneGap: 10 },
];

interface PlacedNode {
  node: ManifestNode;
  flowId: string;
  x: number;
  y: number;
}

interface Lane {
  flow: ManifestFlow;
  y: number;
  height: number;
  headH: number;
  nodes: PlacedNode[];
  firstNodeId: string | null;
  hasTcp: boolean;
}

interface Edge {
  id: string;
  kind: 'direct' | 'fallback' | 'queue';
  d: string;
}

interface QueueChip {
  queue: ManifestQueue;
  flowId: string;
  x: number;
  y: number;
}

interface Layout {
  lanes: Lane[];
  chips: QueueChip[];
  edges: Edge[];
  width: number;
  height: number;
  nodeW: number;
  nodeH: number;
  lanePad: number;
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function shortOp(opId: string): string {
  const index = opId.indexOf('.');
  return index >= 0 ? opId.slice(index + 1) : opId;
}

function depthOf(flow: ManifestFlow): Map<string, number> {
  const depth = new Map<string, number>();
  for (const node of flow.nodes) depth.set(node.id, 0);
  const edges: Array<{ source: string; target: string }> = [];
  for (const node of flow.nodes) {
    for (const edge of node.edges) edges.push({ source: edge.sourceNodeId, target: node.id });
  }
  if (edges.length === 0) {
    for (const connection of flow.executionConnections) {
      edges.push({ source: connection.sourceNodeId, target: connection.targetNodeId });
    }
  }
  for (let pass = 0; pass < flow.nodes.length; pass += 1) {
    let changed = false;
    for (const edge of edges) {
      const next = (depth.get(edge.source) ?? 0) + 1;
      if (next > (depth.get(edge.target) ?? 0) && next < flow.nodes.length) {
        depth.set(edge.target, next);
        changed = true;
      }
    }
    if (!changed) break;
  }
  return depth;
}

interface FlowShape {
  flow: ManifestFlow;
  columns: Map<number, ManifestNode[]>;
  rows: number;
}

function shapeOf(flow: ManifestFlow): FlowShape {
  const depth = depthOf(flow);
  const order = flow.order.length > 0 ? flow.order : flow.nodes.map((node) => node.id);
  const rank = new Map(order.map((id, index) => [id, index]));
  const columns = new Map<number, ManifestNode[]>();
  for (const node of flow.nodes) {
    const column = depth.get(node.id) ?? 0;
    const bucket = columns.get(column) ?? [];
    bucket.push(node);
    columns.set(column, bucket);
  }
  let rows = 1;
  for (const bucket of columns.values()) {
    bucket.sort((a, b) => (rank.get(a.id) ?? 0) - (rank.get(b.id) ?? 0));
    rows = Math.max(rows, bucket.length);
  }
  return { flow, columns, rows };
}

function curve(from: { x: number; y: number }, to: { x: number; y: number }): string {
  const dx = Math.max(36, Math.abs(to.x - from.x) / 2);
  return `M ${from.x} ${from.y} C ${from.x + dx} ${from.y}, ${to.x - dx} ${to.y}, ${to.x} ${to.y}`;
}

function computeLayout(manifest: Manifest, availW: number, availH: number): Layout {
  const shapes = manifest.flows.map(shapeOf);
  const maxCols = Math.max(1, ...shapes.map((shape) => shape.columns.size));

  const chipsByFlow = new Map<string, ManifestQueue[]>();
  for (const queue of manifest.queues) {
    for (const flowId of queue.triggerFlowIds) {
      const list = chipsByFlow.get(flowId) ?? [];
      list.push(queue);
      chipsByFlow.set(flowId, list);
    }
  }

  let plan = {
    step: VERTICAL_STEPS[0],
    nodeW: MAX_NODE_W,
    gapX: MAX_GAP_X,
    width: 640,
    height: 240,
    perRow: 1,
    heights: [] as number[],
  };

  for (const step of VERTICAL_STEPS) {
    const pitch = (availW - step.lanePad * 2) / maxCols;
    const nodeW = clamp(Math.round(pitch * 0.85), MIN_NODE_W, MAX_NODE_W);
    const gapX = clamp(Math.round(pitch - nodeW), MIN_GAP_X, MAX_GAP_X);
    const width = Math.max(step.lanePad * 2 + (maxCols - 1) * (nodeW + gapX) + nodeW, 360);
    const perRow = Math.max(1, Math.floor((width - step.lanePad * 2 + CHIP_GAP) / (CHIP_W + CHIP_GAP)));
    const heights = shapes.map((shape) => {
      const chipRows = Math.ceil((chipsByFlow.get(shape.flow.id)?.length ?? 0) / perRow);
      return (
        TITLE_H + chipRows * CHIP_ROW_H + CORRIDOR + shape.rows * step.nodeH + (shape.rows - 1) * step.gapY + step.lanePad
      );
    });
    const height = heights.reduce((sum, value) => sum + value, 0) + Math.max(0, shapes.length - 1) * step.laneGap;
    plan = { step, nodeW, gapX, width, height, perRow, heights };
    if (width <= availW && height <= availH) break;
  }

  const { step, nodeW, gapX, width, perRow, heights } = plan;
  const lanes: Lane[] = [];
  const chips: QueueChip[] = [];
  let cursorY = 0;

  shapes.forEach((shape, index) => {
    const flowChips = chipsByFlow.get(shape.flow.id) ?? [];
    const chipRows = Math.ceil(flowChips.length / perRow);
    const headH = TITLE_H + chipRows * CHIP_ROW_H;
    const nodeTop = cursorY + headH + CORRIDOR;
    const placed: PlacedNode[] = [];
    let firstNodeId: string | null = null;
    let firstX = Number.POSITIVE_INFINITY;
    for (const [column, bucket] of [...shape.columns.entries()].sort((a, b) => a[0] - b[0])) {
      bucket.forEach((node, row) => {
        const x = step.lanePad + column * (nodeW + gapX);
        const y = nodeTop + row * (step.nodeH + step.gapY);
        placed.push({ node, flowId: shape.flow.id, x, y });
        if (x < firstX) {
          firstX = x;
          firstNodeId = node.id;
        }
      });
    }
    const hasTcp = shape.flow.nodes.some(
      (node) => node.opId === 'indusmind.receive-data' || node.opId === 'indusmind.send-data',
    );
    lanes.push({ flow: shape.flow, y: cursorY, height: heights[index], headH, nodes: placed, firstNodeId, hasTcp });

    flowChips.forEach((queue, chipIndex) => {
      chips.push({
        queue,
        flowId: shape.flow.id,
        x: step.lanePad + (chipIndex % perRow) * (CHIP_W + CHIP_GAP),
        y: cursorY + TITLE_H + Math.floor(chipIndex / perRow) * CHIP_ROW_H + 2,
      });
    });

    cursorY += heights[index] + step.laneGap;
  });

  const position = new Map<string, { x: number; y: number }>();
  for (const lane of lanes) {
    for (const placed of lane.nodes) {
      position.set(placed.node.id, { x: placed.x + nodeW, y: placed.y + step.nodeH / 2 });
    }
  }

  const edges: Edge[] = [];
  for (const lane of lanes) {
    const seen = new Set<string>();
    const fallbackKeys = new Set<string>();
    for (const placed of lane.nodes) {
      for (const edge of placed.node.edges) {
        if (edge.fallback) fallbackKeys.add(`${edge.sourceNodeId}->${placed.node.id}`);
      }
    }
    const pairs: Array<{ source: string; target: string; fallback: boolean }> = [];
    for (const placed of lane.nodes) {
      for (const edge of placed.node.edges) {
        pairs.push({ source: edge.sourceNodeId, target: placed.node.id, fallback: edge.fallback });
      }
    }
    if (pairs.length === 0) {
      for (const connection of lane.flow.executionConnections) {
        pairs.push({ source: connection.sourceNodeId, target: connection.targetNodeId, fallback: false });
      }
    }
    for (const pair of pairs) {
      const key = `${pair.source}->${pair.target}`;
      if (seen.has(key)) continue;
      seen.add(key);
      const from = position.get(pair.source);
      const to = position.get(pair.target);
      if (!from || !to) continue;
      edges.push({
        id: key,
        kind: pair.fallback || fallbackKeys.has(key) ? 'fallback' : 'direct',
        d: curve(from, { x: to.x - nodeW, y: to.y }),
      });
    }
  }

  for (const chip of chips) {
    const lane = lanes.find((item) => item.flow.id === chip.flowId);
    if (!lane || !lane.firstNodeId) continue;
    const target = lane.nodes.find((placed) => placed.node.id === lane.firstNodeId);
    if (!target) continue;
    const busY = lane.y + lane.headH + CORRIDOR / 2;
    const chipCenterX = chip.x + CHIP_W / 2;
    const targetCenterX = target.x + nodeW / 2;
    edges.push({
      id: `queue:${chip.queue.id}:${chip.flowId}`,
      kind: 'queue',
      d: `M ${chipCenterX} ${chip.y + CHIP_H} V ${busY} H ${targetCenterX} V ${target.y}`,
    });
  }

  return { lanes, chips, edges, width, height: plan.height, nodeW, nodeH: step.nodeH, lanePad: step.lanePad };
}

export function TopologyView({ manifest, selectedNodeId, onSelectNode }: TopologyViewProps) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [box, setBox] = useState(DEFAULT_BOX);
  const [zoom, setZoom] = useState<number | null>(null);

  useLayoutEffect(() => {
    const node = scrollRef.current;
    if (!node) return;
    const measure = () =>
      setBox({ w: Math.max(0, node.clientWidth - SCROLL_PAD), h: Math.max(0, node.clientHeight - SCROLL_PAD) });
    measure();
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure);
      return () => window.removeEventListener('resize', measure);
    }
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  const layout = useMemo(() => computeLayout(manifest, box.w, box.h), [manifest, box.w, box.h]);
  const fitZoom = box.w > 0 ? Math.min(1, box.w / layout.width) : 1;
  const activeZoom = zoom ?? fitZoom;

  return (
    <div className="topology">
      <div className="topology-toolbar">
        <span className="topology-count">
          {layout.lanes.length} 条泳道 · {manifest.flows.reduce((sum, flow) => sum + flow.nodes.length, 0)} 个节点
        </span>
        <div className="topology-zoom">
          <button type="button" onClick={() => setZoom(Math.max(MIN_ZOOM, Number((activeZoom - 0.1).toFixed(2))))}>
            −
          </button>
          <span data-testid="topology-zoom">{Math.round(activeZoom * 100)}%</span>
          <button type="button" onClick={() => setZoom(Math.min(MAX_ZOOM, Number((activeZoom + 0.1).toFixed(2))))}>
            +
          </button>
          <button type="button" onClick={() => setZoom(null)}>
            适应
          </button>
        </div>
      </div>

      <div className="topology-scroll" ref={scrollRef}>
        <div
          className="topology-fit"
          style={{ width: `${layout.width * activeZoom}px`, height: `${layout.height * activeZoom}px` }}
        >
          <div
            className="topology-canvas"
            style={{ width: `${layout.width}px`, height: `${layout.height}px`, transform: `scale(${activeZoom})` }}
            data-zoom={activeZoom}
          >
            <svg
              className="topology-edges"
              width={layout.width}
              height={layout.height}
              viewBox={`0 0 ${layout.width} ${layout.height}`}
            >
              {layout.edges.map((edge) => (
                <path key={edge.id} className={`topo-edge is-${edge.kind}`} d={edge.d} />
              ))}
            </svg>

            {layout.lanes.map((lane) => (
              <div
                key={lane.flow.id}
                className="topo-lane"
                data-lane-id={lane.flow.id}
                style={{ top: `${lane.y}px`, height: `${lane.height}px`, width: `${layout.width}px` }}
              >
                <div
                  className="topo-lane-head"
                  style={{ left: `${layout.lanePad}px`, maxWidth: `${layout.width - layout.lanePad * 2}px` }}
                >
                  <span className="topo-lane-name" title={lane.flow.name}>
                    {lane.flow.name}
                  </span>
                  <span className="topo-lane-count">{lane.flow.nodes.length} 节点</span>
                  {lane.hasTcp ? <span className="topo-tcp">TCP</span> : null}
                </div>
              </div>
            ))}

            {layout.chips.map((chip) => (
              <div
                key={`${chip.queue.id}:${chip.flowId}`}
                className="topo-queue"
                data-queue-id={chip.queue.id}
                title={`队列 ${chip.queue.name || chip.queue.id}`}
                style={{ left: `${chip.x}px`, top: `${chip.y}px`, width: `${CHIP_W}px`, height: `${CHIP_H}px` }}
              >
                队列 {chip.queue.name || chip.queue.id}
              </div>
            ))}

            {layout.lanes.flatMap((lane) =>
              lane.nodes.map((placed) => {
                const isTcp =
                  placed.node.opId === 'indusmind.receive-data' || placed.node.opId === 'indusmind.send-data';
                return (
                  <button
                    key={placed.node.id}
                    type="button"
                    className={`topo-node${placed.node.id === selectedNodeId ? ' is-selected' : ''}${
                      placed.node.supported ? '' : ' is-unsupported'
                    }${isTcp ? ' has-tcp' : ''}`}
                    data-node-id={placed.node.id}
                    data-op-id={placed.node.opId}
                    style={{
                      left: `${placed.x}px`,
                      top: `${placed.y}px`,
                      width: `${layout.nodeW}px`,
                      height: `${layout.nodeH}px`,
                    }}
                    onClick={() => onSelectNode(placed.node.id)}
                  >
                    <span className="topo-node-name" title={placed.node.displayName || placed.node.id}>
                      {placed.node.displayName || placed.node.id}
                    </span>
                    {placed.node.supported ? (
                      <span className="topo-node-op" title={placed.node.opId}>
                        {shortOp(placed.node.opId)}
                      </span>
                    ) : (
                      <span className="topo-badge">未支持算子</span>
                    )}
                    {isTcp ? <span className="topo-tcp is-node">TCP</span> : null}
                  </button>
                );
              }),
            )}
          </div>
        </div>
      </div>

      <div className="topo-legend">
        <span className="legend-item">
          <i className="legend-line is-direct" /> 执行连接
        </span>
        <span className="legend-item">
          <i className="legend-line is-fallback" /> 回退连接
        </span>
        <span className="legend-item">
          <i className="legend-line is-queue" /> 队列触发
        </span>
        <span className="legend-item">
          <i className="legend-dot is-tcp" /> TCP 通信
        </span>
        <span className="legend-item">
          <i className="legend-dot is-unsupported" /> 未支持算子
        </span>
      </div>
    </div>
  );
}
