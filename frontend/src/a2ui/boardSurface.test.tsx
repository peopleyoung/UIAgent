import { useSyncExternalStore } from 'react';
import { act, render, screen } from '@testing-library/react';
import { A2uiSurface } from '@a2ui/react';
import { describe, expect, it, vi } from 'vitest';
import type { A2uiMessage, BoardComponent, LiveModel } from '../api/types';
import { BoardSurface, LIVE_SINGLE_UPDATE_LIMIT } from './boardSurface';
import { CATALOG_COMPONENT_NAMES, CATALOG_ID, CATALOG_PROTOCOL_VERSION, boardCatalog } from './catalog';
import { REGISTRY } from './registry';
import { BoardEditContext, BoardSurfaceContext, type BoardEditApi } from './context';

function boardMessages(components: BoardComponent[], live: LiveModel): A2uiMessage[] {
  return [
    { version: '1.0', createSurface: { surfaceId: 'board', catalogId: CATALOG_ID, components } },
    { version: '1.0', updateDataModel: { surfaceId: 'board', path: '/live', value: live } },
  ];
}

function Host({ surface }: { surface: BoardSurface }) {
  const model = useSyncExternalStore(surface.subscribe, surface.getSnapshot);
  return model ? <A2uiSurface surface={model} /> : <div data-testid="empty">empty</div>;
}

const COMPONENTS: BoardComponent[] = [
  { id: 'root', component: 'BoardGrid', columns: 12, rowHeight: 96, children: ['kpi_total', 'img_1', 'btn_run'] },
  {
    id: 'kpi_total',
    component: 'KpiValue',
    label: '产品总数',
    value: { '@path': '/live/globals/ProductTotal' },
    unit: '件',
    tone: 'good',
    layout: { x: 0, y: 0, w: 6, h: 2 },
  },
  {
    id: 'img_1',
    component: 'VisionImage',
    title: '检测图',
    imageId: { '@path': '/live/nodes/n1/outputs/image/imageId' },
    imageUrl: { '@path': '/live/nodes/n1/outputs/image/imageUrl' },
    overlays: { '@path': '/live/nodes/n1/outputs/image/overlays' },
    layout: { x: 6, y: 0, w: 6, h: 6 },
  },
  {
    id: 'btn_run',
    component: 'ActionButton',
    label: '执行焊接面',
    action: { event: { name: 'flow.run', context: { flowId: 'f1' } } },
    layout: { x: 0, y: 2, w: 6, h: 2 },
  },
];

const LIVE: LiveModel = {
  globals: { ProductTotal: 12 },
  nodes: {
    n1: {
      meta: { status: 'ok' },
      outputs: {
        image: {
          kind: 'image',
          imageId: 'frame-1',
          imageUrl: '/api/v1/frames/frame-1',
          width: 100,
          height: 50,
          overlays: [{ kind: 'rect', x: 1, y: 2, w: 10, h: 20, tone: 'ok' }],
        },
      },
    },
  },
};

describe('catalog 与 registry', () => {
  it('注册表组件名与后端 catalog JSON 完全一致', () => {
    expect(Object.keys(REGISTRY).sort()).toEqual([...CATALOG_COMPONENT_NAMES].sort());
  });

  it('catalog id 与协议版本取自后端 JSON', () => {
    expect(CATALOG_ID).toBe('https://uiagent.local/catalogs/vision/v1');
    expect(CATALOG_PROTOCOL_VERSION).toBe('1.0');
    expect(boardCatalog().id).toBe(CATALOG_ID);
    expect([...boardCatalog().components.keys()].sort()).toEqual([...CATALOG_COMPONENT_NAMES].sort());
  });
});

describe('BoardSurface', () => {
  it('官方处理器渲染根网格、绑定值与子卡片', () => {
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, LIVE));
    render(<Host surface={surface} />);

    expect(screen.getByText('产品总数')).toBeInTheDocument();
    expect(screen.getByText('12')).toBeInTheDocument();
    expect(screen.getByText('件')).toBeInTheDocument();
    const image = screen.getByAltText('检测图') as HTMLImageElement;
    expect(image.getAttribute('src')).toBe('/api/v1/frames/frame-1');
    expect(image.getAttribute('data-image-id')).toBe('frame-1');
    expect(document.querySelectorAll('[data-card-id]').length).toBe(3);
  });

  it('卡片按 layout 落到 12 列网格上', () => {
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, LIVE));
    render(<Host surface={surface} />);

    const grid = document.querySelector('.board-grid') as HTMLElement;
    expect(grid.style.gridTemplateColumns).toContain('repeat(12');
    expect(grid.style.gridAutoRows).toBe('96px');
    const kpi = document.querySelector('[data-card-id="kpi_total"]') as HTMLElement;
    expect(kpi.style.gridColumn).toBe('1 / span 6');
    expect(kpi.style.gridRow).toBe('1 / span 2');
    const image = document.querySelector('[data-card-id="img_1"]') as HTMLElement;
    expect(image.style.gridColumn).toBe('7 / span 6');
    expect(image.style.gridRow).toBe('1 / span 6');
  });

  it('applyLive 更新绑定值且卡片节点不重建', () => {
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, LIVE));
    render(<Host surface={surface} />);
    const before = document.querySelector('[data-card-id="kpi_total"]');

    act(() => surface.applyLive({ ...LIVE, globals: { ProductTotal: 37 } }));

    expect(screen.getByText('37')).toBeInTheDocument();
    expect(document.querySelector('[data-card-id="kpi_total"]')).toBe(before);
  });

  it('applyComponents 只发送变化组件并原地更新布局', () => {
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, LIVE));
    render(<Host surface={surface} />);
    const before = document.querySelector('[data-card-id="kpi_total"]');

    const moved = COMPONENTS.map((component) =>
      component.id === 'kpi_total' ? { ...component, layout: { x: 6, y: 4, w: 6, h: 2 } } : component,
    );
    act(() => surface.applyComponents(moved));

    const after = document.querySelector('[data-card-id="kpi_total"]') as HTMLElement;
    expect(after).toBe(before);
    expect(after.style.gridColumn).toBe('7 / span 6');
    expect(after.style.gridRow).toBe('5 / span 2');
  });

  it('超过体积阈值时按节点子树分片写入 /live', () => {
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, LIVE));
    render(<Host surface={surface} />);

    const padding = 'x'.repeat(LIVE_SINGLE_UPDATE_LIMIT);
    act(() => surface.applyLive({
      ...LIVE,
      globals: { ProductTotal: 99 },
      nodes: {
        ...(LIVE.nodes as Record<string, unknown>),
        n1: {
          meta: { status: 'ok', note: padding },
          outputs: {
            image: {
              kind: 'image',
              imageId: 'frame-2',
              imageUrl: '/api/v1/frames/frame-2',
              width: 100,
              height: 50,
            },
          },
        },
      },
    }));

    expect(screen.getByText('99')).toBeInTheDocument();
    expect((screen.getByAltText('检测图') as HTMLImageElement).getAttribute('src')).toBe('/api/v1/frames/frame-2');
  });

  it('动作按钮把官方 action 闭包 dispatch 到 ActionListener', async () => {
    const onAction = vi.fn();
    const surface = new BoardSurface({ surfaceId: 'board', onAction });
    surface.load(boardMessages(COMPONENTS, LIVE));
    render(<Host surface={surface} />);

    await act(async () => {
      screen.getByRole('button', { name: '执行焊接面' }).click();
    });

    expect(onAction).toHaveBeenCalledTimes(1);
    const payload = onAction.mock.calls[0][0];
    expect(payload.name).toBe('flow.run');
    expect(payload.surfaceId).toBe('board');
    expect(payload.sourceComponentId).toBe('btn_run');
    expect(payload.context).toEqual({ flowId: 'f1' });
  });

  it('非法消息不会抛穿，只报告错误', () => {
    const onError = vi.fn();
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn(), onError });
    surface.load([
      {
        version: '1.0',
        createSurface: {
          surfaceId: 'board',
          catalogId: CATALOG_ID,
          components: [
            { id: 'root', component: 'BoardGrid', children: ['ghost'] },
            { id: 'ghost', component: 'NotInCatalog', layout: { x: 0, y: 0, w: 6, h: 2 } },
          ],
        },
      },
    ]);
    expect(onError).toHaveBeenCalled();
    expect(surface.surface).toBeUndefined();
  });

  it('编辑态才渲染编辑 chrome，生产模式没有', () => {
    const editApi: BoardEditApi = {
      editMode: true,
      layoutOf: () => null,
      placeholder: null,
      previewLayout: vi.fn(),
      commitLayout: vi.fn(),
      openEditor: vi.fn(),
      jumpToNodeOfCard: vi.fn(),
      removeCard: vi.fn(),
    };
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, LIVE));
    const { unmount } = render(
      <BoardEditContext.Provider value={editApi}>
        <Host surface={surface} />
      </BoardEditContext.Provider>,
    );
    expect(screen.getAllByRole('button', { name: '编辑卡片' }).length).toBe(3);
    expect(screen.getAllByRole('button', { name: '节点参数' }).length).toBe(3);
    expect(screen.getAllByRole('button', { name: '移除卡片' }).length).toBe(3);
    unmount();

    render(<Host surface={surface} />);
    expect(screen.queryByRole('button', { name: '编辑卡片' })).toBeNull();
    expect(screen.queryByRole('button', { name: '节点参数' })).toBeNull();
    expect(screen.queryByRole('button', { name: '移除卡片' })).toBeNull();
  });

  it('编辑态拖拽阈值 4px：移动不足不提交，达到阈值才提交新布局', () => {
    const commitLayout = vi.fn();
    const previewLayout = vi.fn();
    const editApi: BoardEditApi = {
      editMode: true,
      layoutOf: () => null,
      placeholder: null,
      previewLayout,
      commitLayout,
      openEditor: vi.fn(),
      jumpToNodeOfCard: vi.fn(),
      removeCard: vi.fn(),
    };
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, LIVE));
    render(
      <BoardEditContext.Provider value={editApi}>
        <Host surface={surface} />
      </BoardEditContext.Provider>,
    );

    const head = document.querySelector('[data-card-id="kpi_total"] .card-head') as HTMLElement;
    act(() => {
      head.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, button: 0, clientX: 10, clientY: 10 }));
      window.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: 11, clientY: 11 }));
      window.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }));
    });
    expect(commitLayout).not.toHaveBeenCalled();

    act(() => {
      head.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, button: 0, clientX: 10, clientY: 10 }));
      window.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: 400, clientY: 300 }));
      window.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }));
    });
    expect(commitLayout).toHaveBeenCalledTimes(1);
    expect(commitLayout.mock.calls[0][0]).toBe('kpi_total');
    expect(previewLayout).toHaveBeenCalled();
  });

  it('replaceComponents 重建 surface 后仍保留 /live 绑定值', () => {
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, LIVE));
    render(<Host surface={surface} />);

    const next = COMPONENTS.map((component) =>
      component.id === 'root' ? { ...component, children: ['kpi_total', 'img_1'] } : component,
    ).filter((component) => component.id !== 'btn_run');
    act(() => surface.replaceComponents(next));

    expect(screen.getByText('12')).toBeInTheDocument();
    expect((screen.getByAltText('检测图') as HTMLImageElement).getAttribute('src')).toBe('/api/v1/frames/frame-1');
    expect(document.querySelectorAll('[data-card-id]').length).toBe(2);
    expect(screen.queryByRole('button', { name: '执行焊接面' })).toBeNull();
  });

  it('applyComponents 遇到被删掉的卡片时整份重建，官方组件模型与 DOM 都不再残留', () => {
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, LIVE));
    render(<Host surface={surface} />);
    expect(document.querySelectorAll('[data-card-id]').length).toBe(3);
    expect(surface.surface?.componentsModel.has('btn_run')).toBe(true);

    const next: BoardComponent[] = [
      { ...COMPONENTS[0], children: ['kpi_total', 'lamp_1'] },
      COMPONENTS[1],
      {
        id: 'lamp_1',
        component: 'OkNgLamp',
        label: '判定灯',
        value: { '@path': '/live/nodes/n1/outputs/ok_ng' },
        layout: { x: 6, y: 0, w: 6, h: 2 },
      },
    ];
    act(() => surface.applyComponents(next));

    const model = surface.surface?.componentsModel;
    expect(model?.has('img_1')).toBe(false);
    expect(model?.has('btn_run')).toBe(false);
    expect(model?.has('lamp_1')).toBe(true);
    expect(model?.has('kpi_total')).toBe(true);
    expect(document.querySelector('[data-card-id="img_1"]')).toBeNull();
    expect(document.querySelector('[data-card-id="btn_run"]')).toBeNull();
    expect(document.querySelector('[data-card-id="lamp_1"]')).not.toBeNull();
    expect(document.querySelectorAll('[data-card-id]').length).toBe(2);
    // 未被改动的卡片与 /live 绑定值原样保留。
    expect(screen.getByText('产品总数')).toBeInTheDocument();
    expect(screen.getByText('12')).toBeInTheDocument();
    const kpi = document.querySelector('[data-card-id="kpi_total"]') as HTMLElement;
    expect(kpi.style.gridColumn).toBe('1 / span 6');
    expect(kpi.style.gridRow).toBe('1 / span 2');
  });

  it('整份重建之后继续增删卡片仍然与官方组件模型一致', () => {
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, LIVE));
    render(<Host surface={surface} />);

    const first: BoardComponent[] = [
      { ...COMPONENTS[0], children: ['kpi_total', 'img_1'] },
      COMPONENTS[1],
      COMPONENTS[2],
    ];
    act(() => surface.applyComponents(first));
    expect([...surface.surface!.componentsModel.keys].sort()).toEqual(['img_1', 'kpi_total', 'root']);

    const second: BoardComponent[] = [
      { ...COMPONENTS[0], children: ['kpi_total', 'btn_run', 'text_1'] },
      COMPONENTS[1],
      COMPONENTS[3],
      {
        id: 'text_1',
        component: 'TextValue',
        label: '说明',
        text: { '@path': '/live/globals/ProductTotal' },
        layout: { x: 0, y: 4, w: 6, h: 2 },
      },
    ];
    act(() => surface.applyComponents(second));

    expect([...surface.surface!.componentsModel.keys].sort()).toEqual(['btn_run', 'kpi_total', 'root', 'text_1']);
    expect(document.querySelector('[data-card-id="img_1"]')).toBeNull();
    expect(document.querySelector('[data-card-id="btn_run"]')).not.toBeNull();
    expect(document.querySelector('[data-card-id="text_1"]')).not.toBeNull();
    expect(document.querySelectorAll('[data-card-id]').length).toBe(3);
  });

  it('编辑态 ✕ 把卡片 id 交给 removeCard', () => {
    const removeCard = vi.fn();
    const editApi: BoardEditApi = {
      editMode: true,
      layoutOf: () => null,
      placeholder: null,
      previewLayout: vi.fn(),
      commitLayout: vi.fn(),
      openEditor: vi.fn(),
      jumpToNodeOfCard: vi.fn(),
      removeCard,
    };
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, LIVE));
    render(
      <BoardEditContext.Provider value={editApi}>
        <Host surface={surface} />
      </BoardEditContext.Provider>,
    );

    const card = document.querySelector('[data-card-id="img_1"]') as HTMLElement;
    act(() => {
      (card.querySelector('[data-testid="card-remove"]') as HTMLElement).click();
    });

    expect(removeCard).toHaveBeenCalledTimes(1);
    expect(removeCard).toHaveBeenCalledWith('img_1');
  });

  it('未支持算子节点在卡片上给出提示', () => {
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    const live: LiveModel = {
      globals: { ProductTotal: 1 },
      nodes: {
        n1: {
          meta: {
            nodeId: 'n1',
            flowId: 'f1',
            flowName: '焊接面',
            opId: 'indusmind.binarize',
            displayName: '二值化',
            status: 'unsupported',
            okNg: 'ng',
            durationMs: 0,
            updatedAt: '2026-01-01T00:00:00Z',
            warnings: [],
            error: { message: 'UNSUPPORTED_OPERATOR: 未注册算子' },
            errorCode: 'UNSUPPORTED_OPERATOR',
            runId: 'run-1',
          },
          outputs: {
            image: { kind: 'image', imageId: 'frame-9', imageUrl: '/api/v1/frames/frame-9', width: 10, height: 10 },
          },
        },
      },
    };
    surface.load(boardMessages(COMPONENTS, live));
    render(
      <BoardSurfaceContext.Provider value={surface}>
        <Host surface={surface} />
      </BoardSurfaceContext.Provider>,
    );

    const alert = screen.getByTestId('card-unsupported');
    expect(alert.textContent).toContain('未支持算子');
    expect(alert.textContent).toContain('indusmind.binarize');
    expect(alert.textContent).toContain('UNSUPPORTED_OPERATOR');
    expect(document.querySelector('[data-card-id="img_1"]')?.className).toContain('is-unsupported');
    expect(screen.queryAllByTestId('card-unsupported').length).toBe(1);
  });

  it('清单声明未支持的节点未运行也提前提示', () => {
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, { globals: { ProductTotal: 3 }, nodes: {} }));
    render(
      <BoardSurfaceContext.Provider value={surface}>
        <Host surface={surface} />
      </BoardSurfaceContext.Provider>,
    );
    expect(screen.queryByTestId('card-unsupported')).toBeNull();

    act(() => surface.setUnsupportedNodes(['n1']));

    expect(surface.nodeAlert('n1')?.errorCode).toBe('UNSUPPORTED_OPERATOR');
    expect(screen.getByTestId('card-unsupported').textContent).toContain('未注册算子');
  });

  it('方案代次落后的 /live 整批丢弃，绝不回写已失效的帧 URL', () => {
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, { ...LIVE, scheme: { epoch: 500 } }));
    render(<Host surface={surface} />);

    act(() => surface.applyLive({ ...LIVE, scheme: { epoch: 499 }, globals: { ProductTotal: 7 } }));

    expect(screen.getByText('12')).toBeInTheDocument();
    expect((screen.getByAltText('检测图') as HTMLImageElement).getAttribute('src')).toBe('/api/v1/frames/frame-1');
  });

  it('整块 /live 消息里的旧代次数据在 load 时就被过滤', () => {
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, { ...LIVE, scheme: { epoch: 600 } }));
    render(<Host surface={surface} />);

    act(() => surface.load(boardMessages(COMPONENTS, { ...LIVE, scheme: { epoch: 599 }, globals: { ProductTotal: 8 } })));

    expect(screen.queryByAltText('检测图')).toBeNull();
    expect(screen.queryByText('8')).toBeNull();
    expect(document.querySelectorAll('[data-card-id]').length).toBe(3);
  });

  it('expireLiveImages 把已渲染的帧 URL 置为失效，不再发起 <img> 请求', () => {
    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(COMPONENTS, { ...LIVE, scheme: { epoch: 700 } }));
    render(<Host surface={surface} />);

    act(() => surface.expireLiveImages());

    expect(screen.queryByAltText('检测图')).toBeNull();
    expect(screen.getByText('图像帧已失效，请重新执行')).toBeInTheDocument();
  });

  it('图像角标显示真实判定：verdict 出 OK/NG，执行异常优先，旧 status 绑定不再外露裸 ok', () => {
    const image = (id: string, nodeId: string, x: number, extra: Record<string, unknown>): BoardComponent => ({
      id,
      component: 'VisionImage',
      title: id,
      imageId: { '@path': `/live/nodes/${nodeId}/outputs/image/imageId` },
      imageUrl: { '@path': `/live/nodes/${nodeId}/outputs/image/imageUrl` },
      status: { '@path': `/live/nodes/${nodeId}/meta/status` },
      layout: { x, y: 0, w: 3, h: 6 },
      ...extra,
    });
    const components: BoardComponent[] = [
      { id: 'root', component: 'BoardGrid', columns: 12, rowHeight: 96, children: ['img_ok', 'img_ng', 'img_legacy', 'img_error'] },
      image('img_ok', 'n1', 0, { verdict: { '@path': '/live/nodes/n1/outputs/ok_ng' } }),
      image('img_ng', 'n2', 3, { verdict: { '@path': '/live/nodes/n2/outputs/ok_ng' } }),
      image('img_legacy', 'n3', 6, {}),
      image('img_error', 'n4', 9, { verdict: { '@path': '/live/nodes/n4/outputs/ok_ng' } }),
    ];
    const node = (status: string, okNg: boolean | null) => ({
      meta: { status, okNg },
      outputs: {
        image: { kind: 'image', imageId: `f-${status}`, imageUrl: `/api/v1/frames/f-${status}`, width: 10, height: 10 },
        ok_ng: okNg,
      },
    });
    const live: LiveModel = {
      nodes: {
        n1: node('ok', true),
        n2: node('ng', false),
        n3: node('ok', null),
        n4: node('error', true),
      },
    };

    const surface = new BoardSurface({ surfaceId: 'board', onAction: vi.fn() });
    surface.load(boardMessages(components, live));
    render(<Host surface={surface} />);

    const badgeOf = (cardId: string) =>
      document.querySelector(`[data-card-id="${cardId}"] .vision-status`) as HTMLElement | null;
    expect(badgeOf('img_ok')?.textContent).toBe('OK');
    expect(badgeOf('img_ok')?.className).toContain('is-ok');
    expect(badgeOf('img_ng')?.textContent).toBe('NG');
    expect(badgeOf('img_ng')?.className).toContain('is-ng');
    expect(badgeOf('img_legacy')).toBeNull();
    expect(badgeOf('img_error')?.textContent).toBe('执行异常');
    expect(badgeOf('img_error')?.className).toContain('is-error');
    const texts = [...document.querySelectorAll('.vision-status')].map((item) => item.textContent);
    expect(texts).not.toContain('ok');
    expect(texts).not.toContain('ng');
  });
});
