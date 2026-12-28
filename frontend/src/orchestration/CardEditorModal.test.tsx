import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { BoardComponent, Manifest, ManifestNode } from '../api/types';
import { bind } from './boardModel';
import { CardEditorModal } from './CardEditorModal';

function node(id: string, displayName: string): ManifestNode {
  return {
    id,
    displayName,
    opId: `indusmind.${id}`,
    contractVersion: 1,
    recipeContractVersion: 1,
    registryContractVersion: 1,
    enabled: true,
    instanceNumber: 1,
    supported: true,
    params: [],
    inputPorts: [{ id: 'image', label: '输入图像', valueType: 'image' }],
    outputPorts: [
      { id: 'image', label: '输出图像', valueType: 'gray_image' },
      { id: 'regions', label: '区域', valueType: 'regions' },
    ],
    intermediatePorts: [
      { id: 'mask', label: '掩膜', valueType: 'image' },
      { id: 'regions', label: '中间区域', valueType: 'regions' },
    ],
    layout: null,
    sourceOverride: null,
    edges: [],
  };
}

const MANIFEST: Manifest = {
  schemaVersion: '1',
  projectId: 'p1',
  sourceName: 'sample.improject',
  sizeBytes: 1,
  flows: [
    { id: 'f1', name: '焊接面', nodeCount: 1, nodes: [node('n1', '二值化')], executionConnections: [], order: ['n1'], cyclic: [], diagnostics: [] },
    { id: 'f2', name: '冠面', nodeCount: 1, nodes: [node('n2', '匹配')], executionConnections: [], order: ['n2'], cyclic: [], diagnostics: [] },
    {
      id: 'f3',
      name: '空流程',
      nodeCount: 1,
      nodes: [{ ...node('n3', '无端口节点'), inputPorts: [], outputPorts: [], intermediatePorts: [] }],
      executionConnections: [],
      order: ['n3'],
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

const TABLE: BoardComponent = {
  id: 'regions_1',
  component: 'RegionTable',
  title: '区域',
  rows: bind('/live/nodes/n1/outputs/regions'),
  maxRows: 20,
  layout: { x: 0, y: 0, w: 6, h: 4 },
};

const BUTTON: BoardComponent = {
  id: 'btn_run',
  component: 'ActionButton',
  label: '执行',
  action: { event: { name: 'flow.run', context: { flowId: 'f1' } } },
  layout: { x: 0, y: 4, w: 4, h: 2 },
};

const KPI: BoardComponent = {
  id: 'kpi_ProductTotal',
  component: 'KpiValue',
  label: '产品总数',
  value: bind('/live/globals/ProductTotal'),
  layout: { x: 0, y: 6, w: 3, h: 2 },
};

function select(testId: string): HTMLSelectElement {
  return screen.getByTestId(testId) as HTMLSelectElement;
}

async function save(): Promise<void> {
  await act(async () => {
    fireEvent.click(screen.getByTestId('card-save'));
  });
}

describe('CardEditorModal', () => {
  it('初始选项来自卡片当前绑定', () => {
    render(<CardEditorModal card={TABLE} manifest={MANIFEST} onClose={vi.fn()} onSave={vi.fn()} />);
    expect(select('card-flow-select').value).toBe('f1');
    expect(select('card-node-select').value).toBe('n1');
    expect(select('card-direction-select').value).toBe('outputs');
    expect(select('card-port-select').value).toBe('regions');
    expect(screen.getByTestId('card-binding-path')).toHaveTextContent('/live/nodes/n1/outputs/regions');
  });

  it('切换方向后端口落到该方向的第一个端口', () => {
    render(<CardEditorModal card={TABLE} manifest={MANIFEST} onClose={vi.fn()} onSave={vi.fn()} />);
    fireEvent.change(select('card-direction-select'), { target: { value: 'intermediates' } });
    expect(select('card-port-select').value).toBe('mask');
    expect(screen.getByTestId('card-binding-path')).toHaveTextContent('/live/nodes/n1/intermediates/mask');
  });

  it('切换流程后节点与端口一起重置', () => {
    render(<CardEditorModal card={TABLE} manifest={MANIFEST} onClose={vi.fn()} onSave={vi.fn()} />);
    fireEvent.change(select('card-flow-select'), { target: { value: 'f2' } });
    expect(select('card-node-select').value).toBe('n2');
    expect(select('card-port-select').value).toBe('image');
    expect(screen.getByTestId('card-binding-path')).toHaveTextContent('/live/nodes/n2/outputs/image');
  });

  it('保存时写入新标题与新绑定，成功后关闭', async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    const onClose = vi.fn();
    render(<CardEditorModal card={TABLE} manifest={MANIFEST} onClose={onClose} onSave={onSave} />);

    fireEvent.change(screen.getByTestId('card-title-input'), { target: { value: '焊接区域' } });
    fireEvent.change(select('card-direction-select'), { target: { value: 'intermediates' } });
    fireEvent.change(select('card-port-select'), { target: { value: 'regions' } });
    await save();

    expect(onSave).toHaveBeenCalledTimes(1);
    const next = onSave.mock.calls[0][0] as BoardComponent;
    expect(next.component).toBe('RegionTable');
    expect(next.title).toBe('焊接区域');
    expect(next.rows).toEqual(bind('/live/nodes/n1/intermediates/regions'));
    expect(next.maxRows).toBe(20);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('端口类型不兼容时给出提示并自动换成匹配的组件', async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    const onClose = vi.fn();
    render(<CardEditorModal card={TABLE} manifest={MANIFEST} onClose={onClose} onSave={onSave} />);

    fireEvent.change(select('card-port-select'), { target: { value: 'image' } });
    expect(screen.getByTestId('card-switch-hint')).toHaveTextContent('VisionImage');

    await save();

    const next = onSave.mock.calls[0][0] as BoardComponent;
    expect(next.id).toBe(TABLE.id);
    expect(next.component).toBe('VisionImage');
    expect(next.layout).toEqual(TABLE.layout);
    expect(next.imageUrl).toEqual(bind('/live/nodes/n1/outputs/image/imageUrl'));
    expect(next.status).toEqual(bind('/live/nodes/n1/meta/status'));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('没有可选端口时阻止保存并给出原因', async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    render(<CardEditorModal card={TABLE} manifest={MANIFEST} onClose={vi.fn()} onSave={onSave} />);

    fireEvent.change(select('card-flow-select'), { target: { value: 'f3' } });
    await save();

    expect(onSave).not.toHaveBeenCalled();
    expect(screen.getByTestId('card-editor-error')).toHaveTextContent('请先选择要绑定的节点与端口');
  });

  it('绑定不在节点端口上时只改标题并保留原绑定', async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    const onClose = vi.fn();
    render(<CardEditorModal card={KPI} manifest={MANIFEST} onClose={onClose} onSave={onSave} />);

    expect(screen.getByTestId('card-keep-binding')).toBeInTheDocument();
    expect(screen.getByTestId('card-binding-path')).toHaveTextContent('/live/globals/ProductTotal');

    fireEvent.change(screen.getByTestId('card-title-input'), { target: { value: '产品总数（E2E 验收）' } });
    await save();

    const next = onSave.mock.calls[0][0] as BoardComponent;
    expect(next.component).toBe('KpiValue');
    expect(next.label).toBe('产品总数（E2E 验收）');
    expect(next.value).toEqual(bind('/live/globals/ProductTotal'));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('改动端口后才会重新绑定并按类型换组件', async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    render(<CardEditorModal card={KPI} manifest={MANIFEST} onClose={vi.fn()} onSave={onSave} />);

    fireEvent.change(select('card-port-select'), { target: { value: 'regions' } });
    expect(screen.queryByTestId('card-keep-binding')).toBeNull();
    expect(screen.getByTestId('card-switch-hint')).toHaveTextContent('RegionTable');

    await save();

    const next = onSave.mock.calls[0][0] as BoardComponent;
    expect(next.id).toBe(KPI.id);
    expect(next.component).toBe('RegionTable');
    expect(next.layout).toEqual(KPI.layout);
    expect(next.rows).toEqual(bind('/live/nodes/n1/outputs/regions'));
  });

  it('标题清空时回落到卡片 id，保存失败时弹窗不关闭', async () => {
    const onSave = vi.fn().mockResolvedValue(false);
    const onClose = vi.fn();
    render(<CardEditorModal card={TABLE} manifest={MANIFEST} onClose={onClose} onSave={onSave} />);

    fireEvent.change(screen.getByTestId('card-title-input'), { target: { value: '   ' } });
    await save();

    expect((onSave.mock.calls[0][0] as BoardComponent).title).toBe('regions_1');
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByTestId('card-editor-error')).toHaveTextContent('保存未通过看板校验');
  });

  it('动作按钮不显示绑定区域，标题写入 label', async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    render(<CardEditorModal card={BUTTON} manifest={MANIFEST} onClose={vi.fn()} onSave={onSave} />);

    expect(screen.queryByTestId('card-flow-select')).toBeNull();
    expect(screen.queryByTestId('card-binding-path')).toBeNull();
    expect(screen.getByText('动作按钮不绑定数据，只执行动作。')).toBeInTheDocument();

    fireEvent.change(screen.getByTestId('card-title-input'), { target: { value: '执行焊接面' } });
    await save();

    const next = onSave.mock.calls[0][0] as BoardComponent;
    expect(next.label).toBe('执行焊接面');
    expect(next.action).toEqual(BUTTON.action);
  });
});
