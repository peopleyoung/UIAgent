import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { Manifest, ManifestNode } from '../api/types';
import { ToastProvider } from '../ui/toast';
import { ParamPanel } from './ParamPanel';

const nodeParams = vi.fn();
const saveNodeParams = vi.fn();
const addPort = vi.fn();

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      nodeParams: (...args: unknown[]) => nodeParams(...args),
      saveNodeParams: (...args: unknown[]) => saveNodeParams(...args),
    },
  };
});

function node(id: string, displayName: string): ManifestNode {
  return {
    id,
    displayName,
    opId: 'indusmind.test',
    contractVersion: 1,
    recipeContractVersion: 1,
    registryContractVersion: 1,
    enabled: true,
    instanceNumber: 1,
    supported: true,
    params: [],
    inputPorts: [],
    outputPorts: [{ id: 'result', label: '结果', valueType: 'number' }],
    intermediatePorts: [],
    layout: null,
    sourceOverride: null,
    edges: [],
  };
}

const MANIFEST: Manifest = {
  schemaVersion: '1',
  projectId: 'project',
  sourceName: 'recipe',
  sizeBytes: 1,
  flows: [
    {
      id: 'flow-one',
      name: '流程一',
      nodeCount: 2,
      nodes: [node('n1', '节点一'), node('n2', '节点二')],
      executionConnections: [],
      order: ['n1', 'n2'],
      cyclic: [],
      diagnostics: [],
    },
  ],
  queues: [],
  globals: [],
  devices: [],
  receiveEvents: [],
  sendEvents: [],
  triggers: [],
  diagnostics: [],
};

function PanelHarness() {
  const [nodeId, setNodeId] = useState<string | null>(null);
  return (
    <ToastProvider>
      <ParamPanel
        nodeId={nodeId}
        manifest={MANIFEST}
        onSelectNode={setNodeId}
        onAddPortToBoard={addPort}
        onEditPortOnCanvas={vi.fn()}
        onChanged={vi.fn()}
      />
    </ToastProvider>
  );
}

describe('ParamPanel 节点选择', () => {
  it('空选中时保留按流程分组的选择器，选择节点后加载参数和端口契约', async () => {
    nodeParams.mockResolvedValue({
      nodeId: 'n2',
      displayName: '节点二',
      opId: 'indusmind.test',
      recipeParams: { threshold: { value: 12 } },
      overrides: {},
      schema: [{ key: 'threshold', label: '阈值', type: 'integer', default: 0 }],
    });
    render(<PanelHarness />);

    const select = screen.getByTestId('param-node-select') as HTMLSelectElement;
    expect(select.value).toBe('');
    expect(select.querySelector('optgroup')?.label).toBe('流程一');
    expect(screen.getByText(/从上方选择节点/)).toBeInTheDocument();

    fireEvent.change(select, { target: { value: 'n2' } });
    await waitFor(() => expect(nodeParams).toHaveBeenCalledWith('n2'));
    expect(await screen.findByLabelText('阈值')).toHaveValue(12);
    expect(screen.getByText('端口契约')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '+ 加到看板' }));
    expect(addPort).toHaveBeenCalledWith('n2', 'outputs', MANIFEST.flows[0].nodes[1].outputPorts[0]);
    fireEvent.change(select, { target: { value: '' } });
    expect(screen.queryByTestId('param-form')).not.toBeInTheDocument();
  });

  it('快速切换后忽略旧节点的迟到响应，只保存并重跑当前节点', async () => {
    let finishFirst!: () => void;
    const result = {
      nodeId: 'n2', recipeParams: {}, overrides: {},
      schema: [{ key: 'threshold', label: '阈值', type: 'integer', default: 20 }],
    };
    nodeParams.mockResolvedValue(result).mockReturnValueOnce(new Promise((resolve) => {
      finishFirst = () => resolve({ ...result, nodeId: 'n1', overrides: { threshold: 10 } });
    }));
    saveNodeParams.mockResolvedValue({ nodeId: 'n2', scope: 'flow' });
    render(<PanelHarness />);
    const select = screen.getByTestId('param-node-select');
    fireEvent.change(select, { target: { value: 'n1' } });
    fireEvent.change(select, { target: { value: 'n2' } });
    const input = await screen.findByLabelText('阈值');
    await act(async () => finishFirst());
    expect(input).toHaveValue(20);
    fireEvent.change(input, { target: { value: '42' } });
    await act(async () => { fireEvent.click(screen.getByTestId('param-apply-rerun')); });
    expect(saveNodeParams).toHaveBeenCalledWith('n2', { threshold: 42 }, 'flow');
  });
});
