import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { TopBar, type TopBarProps } from './TopBar';

const BUTTONS = ['导入配方', '恢复示例配方', '单次执行', '连续运行', '停止', '统计清零', '一键发布', '生产监控'];

type HandlerKey =
  | 'onRestore'
  | 'onRunOnce'
  | 'onStartContinuous'
  | 'onStop'
  | 'onResetStats'
  | 'onPublish'
  | 'onProduction';

function setup(overrides: Partial<TopBarProps> = {}): TopBarProps {
  const props: TopBarProps = {
    schemeName: '示例配方',
    flowCount: 4,
    nodeCount: 51,
    busy: false,
    onImport: vi.fn(),
    onRestore: vi.fn(),
    onRunOnce: vi.fn(),
    onStartContinuous: vi.fn(),
    onStop: vi.fn(),
    onResetStats: vi.fn(),
    onPublish: vi.fn(),
    onProduction: vi.fn(),
    ...overrides,
  };
  render(<TopBar {...props} />);
  return props;
}

describe('TopBar', () => {
  it('渲染品牌、配方名与 Flow/节点计数', () => {
    setup();
    expect(screen.getByText('UIAgent')).toBeInTheDocument();
    expect(screen.getByText('视觉编排')).toBeInTheDocument();
    expect(screen.getByTestId('recipe-name')).toHaveTextContent('示例配方');
    expect(screen.getByTestId('recipe-counts')).toHaveTextContent('4 Flow · 51 节点');
  });

  it('只有 8 个动作按钮，顺序固定，发布按钮带绿色样式', () => {
    setup();
    const buttons = screen.getAllByRole('button');
    expect(buttons.map((button) => button.textContent)).toEqual(BUTTONS);
    expect(screen.getByRole('button', { name: '一键发布' }).className).toContain('is-publish');
  });

  it('顶栏不放任何实时数据文案', () => {
    setup();
    const bar = screen.getByTestId('topbar');
    for (const forbidden of ['三面总判定', 'ProductTotal', '合格率', '帧号', '样本 OK', '样本 NG']) {
      expect(bar.textContent).not.toContain(forbidden);
    }
  });

  it('busy 时除生产监控外全部禁用', () => {
    setup({ busy: true });
    for (const name of BUTTONS.slice(0, 7)) {
      expect(screen.getByRole('button', { name })).toBeDisabled();
    }
    expect(screen.getByRole('button', { name: '生产监控' })).toBeEnabled();
  });

  it('导入配方触发隐藏文件框，选择文件后回调 onImport', () => {
    const props = setup();
    const input = screen.getByTestId('scheme-import-input') as HTMLInputElement;
    const click = vi.spyOn(input, 'click');
    fireEvent.click(screen.getByRole('button', { name: '导入配方' }));
    expect(click).toHaveBeenCalledTimes(1);

    const file = new File(['x'], 'sample.improject', { type: 'application/octet-stream' });
    Object.defineProperty(input, 'files', { value: [file], configurable: true });
    fireEvent.change(input);
    expect(props.onImport).toHaveBeenCalledWith(file);
  });

  it('每个动作按钮回调各自的处理函数', () => {
    const props = setup();
    const pairs: Array<[string, HandlerKey]> = [
      ['恢复示例配方', 'onRestore'],
      ['单次执行', 'onRunOnce'],
      ['连续运行', 'onStartContinuous'],
      ['停止', 'onStop'],
      ['统计清零', 'onResetStats'],
      ['一键发布', 'onPublish'],
      ['生产监控', 'onProduction'],
    ];
    for (const [name, handler] of pairs) {
      fireEvent.click(screen.getByRole('button', { name }));
      expect(props[handler]).toHaveBeenCalledTimes(1);
    }
  });
});
