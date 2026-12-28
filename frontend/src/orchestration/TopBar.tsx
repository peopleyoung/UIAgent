import { useRef } from 'react';

export interface TopBarProps {
  schemeName: string;
  flowCount: number;
  nodeCount: number;
  busy: boolean;
  onImport: (file: File) => void;
  onRestore: () => void;
  onRunOnce: () => void;
  onStartContinuous: () => void;
  onStop: () => void;
  onResetStats: () => void;
  onPublish: () => void;
  onProduction: () => void;
}

/** 顶栏：品牌、配方概览与 8 个全局动作，不放任何实时数据。 */
export function TopBar({
  schemeName,
  flowCount,
  nodeCount,
  busy,
  onImport,
  onRestore,
  onRunOnce,
  onStartContinuous,
  onStop,
  onResetStats,
  onPublish,
  onProduction,
}: TopBarProps) {
  const fileRef = useRef<HTMLInputElement | null>(null);

  return (
    <header className="topbar" data-testid="topbar">
      <div className="brand">
        <span className="brand-badge">UIAgent</span>
        <span className="brand-title">视觉编排</span>
        <span className="brand-recipe" data-testid="recipe-name">
          {schemeName}
        </span>
        <span className="brand-counts" data-testid="recipe-counts">
          {flowCount} Flow · {nodeCount} 节点
        </span>
      </div>

      <div className="topbar-actions">
        <button type="button" onClick={() => fileRef.current?.click()} disabled={busy}>
          导入配方
        </button>
        <input
          ref={fileRef}
          type="file"
          accept=".improject,application/octet-stream"
          className="is-hidden"
          data-testid="scheme-import-input"
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) onImport(file);
            event.target.value = '';
          }}
        />
        <button type="button" onClick={onRestore} disabled={busy}>
          恢复示例配方
        </button>
        <button type="button" onClick={onRunOnce} disabled={busy} data-testid="run-once">
          单次执行
        </button>
        <button type="button" onClick={onStartContinuous} disabled={busy}>
          连续运行
        </button>
        <button type="button" onClick={onStop} disabled={busy}>
          停止
        </button>
        <button type="button" onClick={onResetStats} disabled={busy}>
          统计清零
        </button>
        <button type="button" className="is-publish" onClick={onPublish} disabled={busy} data-testid="publish-button">
          一键发布
        </button>
        <button type="button" onClick={onProduction} data-testid="production-button">
          生产监控
        </button>
      </div>
    </header>
  );
}
