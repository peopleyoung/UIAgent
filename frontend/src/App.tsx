import { useState } from 'react';
import type { BoardDocument } from './api/types';
import { OrchestrationPage } from './orchestration/OrchestrationPage';
import { ProductionPage } from './production/ProductionPage';
import { ToastProvider } from './ui/toast';

type Mode = 'orchestration' | 'production';
export type CenterTab = 'board' | 'topology';
export type RightTab = 'params' | 'ai';

/** 刚发布的快照：进入生产页时直接用它显示版本号，避免闪旧版。 */
export interface ProductionSeed {
  version: number;
  board: BoardDocument;
}

export function App() {
  const [mode, setMode] = useState<Mode>('orchestration');
  // 中央 Tab、右侧 Tab 与选中节点提升到根组件：生产页只渲染 ProductionPage，返回编排后上下文仍在。
  const [tab, setTab] = useState<CenterTab>('topology');
  const [rightTab, setRightTab] = useState<RightTab>('params');
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [seed, setSeed] = useState<ProductionSeed | null>(null);

  return (
    <ToastProvider>
      {mode === 'production' ? (
        <ProductionPage seed={seed} onBack={() => setMode('orchestration')} />
      ) : (
        <OrchestrationPage
          tab={tab}
          onTabChange={setTab}
          rightTab={rightTab}
          onRightTabChange={setRightTab}
          selectedNodeId={selectedNodeId}
          onSelectedNodeChange={setSelectedNodeId}
          onEnterProduction={(next) => {
            setSeed(next);
            setMode('production');
          }}
        />
      )}
    </ToastProvider>
  );
}
