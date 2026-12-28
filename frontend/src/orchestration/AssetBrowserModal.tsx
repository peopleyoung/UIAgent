import { useEffect, useState } from 'react';
import { api, errorMessage } from '../api/client';
import type { AssetBrowse, AssetRoot } from '../api/types';
import { useToast } from '../ui/toast';

export interface AssetBrowserModalProps {
  nodeId: string;
  currentPath: string | null;
  onClose: () => void;
  onSelected: (path: string | null) => void;
}

function parentOf(path: string): string | null {
  const trimmed = path.replace(/\/+$/, '');
  const index = trimmed.lastIndexOf('/');
  if (index <= 0) return null;
  return trimmed.slice(0, index);
}

export function AssetBrowserModal({ nodeId, currentPath, onClose, onSelected }: AssetBrowserModalProps) {
  const toast = useToast();
  const [roots, setRoots] = useState<AssetRoot[]>([]);
  const [browse, setBrowse] = useState<AssetBrowse | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const result = await api.assetRoots();
        if (!cancelled) setRoots(result.roots);
      } catch (error) {
        if (!cancelled) toast.push(`读取图像根目录失败：${errorMessage(error)}`, 'error');
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [toast]);

  const open = async (path: string) => {
    setBusy(true);
    try {
      const result = await api.browseAssets(path);
      setBrowse(result);
    } catch (error) {
      toast.push(`浏览目录失败：${errorMessage(error)}`, 'error');
    } finally {
      setBusy(false);
    }
  };

  const choose = async (path: string | null) => {
    setBusy(true);
    try {
      if (path === null) {
        await api.clearNodeSource(nodeId);
        toast.push('已恢复配方默认图像目录', 'ok');
      } else {
        await api.setNodeSource(nodeId, path);
        toast.push(`已设置图像目录：${path}`, 'ok');
      }
      onSelected(path);
      onClose();
    } catch (error) {
      toast.push(`设置图像目录失败：${errorMessage(error)}`, 'error');
    } finally {
      setBusy(false);
    }
  };

  const parent = browse ? parentOf(browse.path) : null;

  return (
    <div className="modal-backdrop" role="dialog" aria-label="选择图像目录">
      <div className="modal is-wide">
        <header className="modal-head">
          <h3>选择图像目录</h3>
          <button type="button" className="modal-close" onClick={onClose}>
            关闭
          </button>
        </header>

        <div className="modal-body">
          <div className="asset-roots">
            <div className="asset-section-title">可用根目录</div>
            {roots.length === 0 ? <div className="muted">没有可用的图像根目录</div> : null}
            {roots.map((root) => (
              <button
                key={root.path}
                type="button"
                className="asset-row"
                data-testid="asset-root"
                onClick={() => void open(root.path)}
                disabled={!root.exists || busy}
              >
                <span className="asset-path">{root.path}</span>
                <span className="asset-meta">
                  {root.exists ? `${root.imageCount} 张图像 · ${root.subdirCount} 个子目录` : '不存在'}
                </span>
              </button>
            ))}
          </div>

          {browse ? (
            <div className="asset-browse">
              <div className="asset-section-title">当前目录：{browse.path}</div>
              <div className="asset-meta">本目录 {browse.imageCount} 张图像</div>
              <div className="asset-actions">
                <button type="button" onClick={() => void choose(browse.path)} disabled={busy}>
                  选择此目录
                </button>
                <button type="button" onClick={() => parent && void open(parent)} disabled={busy || !parent}>
                  上一级
                </button>
              </div>
              <div className="asset-dirs">
                {browse.directories.length === 0 ? <div className="muted">没有子目录</div> : null}
                {browse.directories.map((directory) => (
                  <button
                    key={directory.path}
                    type="button"
                    className="asset-row"
                    data-testid="asset-dir"
                    onClick={() => void open(directory.path)}
                    disabled={busy}
                  >
                    <span className="asset-path">{directory.name}</span>
                    <span className="asset-meta">{directory.imageCount} 张图像</span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="muted">先从上面选择一个根目录</div>
          )}
        </div>

        <footer className="modal-foot">
          <span className="muted">当前：{currentPath ?? '配方默认'}</span>
          <button type="button" onClick={() => void choose(null)} disabled={busy}>
            恢复配方默认
          </button>
        </footer>
      </div>
    </div>
  );
}
