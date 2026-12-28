import { useEffect, useState } from 'react';
import { api, errorMessage } from '../api/client';
import type { CommunicationStatus } from '../api/types';
import { useToast } from '../ui/toast';

export interface CommDrawerProps {
  open: boolean;
  onClose: () => void;
  status: CommunicationStatus | null;
  onRefresh: () => void;
}

const SIMULATE_TEXTS = ['weld_surface,trigger', 'crown_surface,trigger', 'outer_surface,trigger', 'all,trigger'];

function timeOf(at?: number): string {
  if (!at) return '';
  return new Date(at * 1000).toLocaleTimeString('zh-CN', { hour12: false });
}

/** 队列与通信抽屉：只在打开期间每秒轮询一次通信状态。 */
export function CommDrawer({ open, onClose, status, onRefresh }: CommDrawerProps) {
  const toast = useToast();
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) return;
    onRefresh();
    const timer = window.setInterval(onRefresh, 1000);
    return () => window.clearInterval(timer);
  }, [open, onRefresh]);

  if (!open) return null;

  const simulate = async (value: string) => {
    setBusy(true);
    try {
      const result = await api.commSimulate(value);
      toast.push(result.accepted ? `已模拟接收：${value}` : `未匹配触发：${value}`, result.accepted ? 'ok' : 'info');
      onRefresh();
    } catch (error) {
      toast.push(`模拟接收失败：${errorMessage(error)}`, 'error');
    } finally {
      setBusy(false);
    }
  };

  const send = async () => {
    if (!text.trim()) return;
    setBusy(true);
    try {
      const result = await api.commSend(text);
      toast.push(`已发送 ${result.bytes} 字节到 ${result.recipients} 个连接`, 'ok');
      setText('');
      onRefresh();
    } catch (error) {
      toast.push(`发送失败：${errorMessage(error)}`, 'error');
    } finally {
      setBusy(false);
    }
  };

  const tcp = status?.tcp;
  const lanHost = window.location.hostname;

  return (
    <aside className="drawer" data-testid="comm-drawer" aria-label="队列与通信">
      <header className="drawer-head">
        <h3>队列与通信</h3>
        <button type="button" className="modal-close" onClick={onClose}>
          关闭
        </button>
      </header>

      <div className="drawer-body">
        <section className="drawer-section">
          <h4>数据队列</h4>
          {(status?.queues ?? []).length === 0 ? <div className="muted">没有队列</div> : null}
          {(status?.queues ?? []).map((queue) => (
            <div key={queue.id} className="queue-card" data-queue-id={queue.id}>
              <div className="queue-name">{queue.name || queue.id}</div>
              <div className="queue-meta">
                深度 {queue.depth} / 缓存 {queue.cacheRows} · 入 {queue.pushed} 出 {queue.taken} 丢 {queue.dropped}
              </div>
              <div className="queue-meta">
                {queue.asyncTrigger ? '异步触发' : '同步'} · 触发流程 {queue.triggerFlowIds.join('、') || '无'}
              </div>
            </div>
          ))}
        </section>

        <section className="drawer-section">
          <h4>TCP 通信</h4>
          {tcp ? (
            <div className="tcp-card" data-testid="tcp-card">
              <div className="tcp-state">
                <span className={`dot ${tcp.running ? 'is-ok' : 'is-off'}`} />
                {tcp.running ? '监听中' : '未启动'}
              </div>
              <div className="tcp-line">
                容器内 {tcp.host}:{tcp.port}
              </div>
              <div className="tcp-line" data-testid="tcp-lan">
                局域网 {lanHost}:{tcp.hostPort}
              </div>
              <div className="tcp-line">
                连接 {tcp.connections}/{tcp.maxConnections} · 拒绝 {tcp.rejected} · 错误 {tcp.errors}
              </div>
              <div className="tcp-line">最近接收：{tcp.lastReceived || '—'}</div>
            </div>
          ) : (
            <div className="muted">正在读取通信状态…</div>
          )}

          <div className="tcp-simulate">
            {SIMULATE_TEXTS.map((value) => (
              <button
                key={value}
                type="button"
                onClick={() => void simulate(value)}
                disabled={busy}
                data-simulate={value}
              >
                模拟 {value}
              </button>
            ))}
          </div>

          <div className="tcp-send">
            <input
              type="text"
              value={text}
              placeholder="向所有连接发送文本"
              onChange={(event) => setText(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter') {
                  event.preventDefault();
                  void send();
                }
              }}
            />
            <button type="button" onClick={() => void send()} disabled={busy || !text.trim()}>
              发送
            </button>
          </div>
        </section>

        <section className="drawer-section">
          <h4>接收记录</h4>
          <div className="comm-log" data-testid="tcp-rx">
            {(tcp?.rx ?? []).length === 0 ? <div className="muted">暂无</div> : null}
            {(tcp?.rx ?? []).slice(-12).reverse().map((record, index) => (
              <div key={index} className="comm-row">
                <span className="comm-time">{timeOf(record.at)}</span>
                <span className="comm-peer">{record.peer ?? ''}</span>
                <span className="comm-text">{record.text ?? ''}</span>
              </div>
            ))}
          </div>
        </section>

        <section className="drawer-section">
          <h4>发送记录</h4>
          <div className="comm-log" data-testid="tcp-tx">
            {(tcp?.tx ?? []).length === 0 ? <div className="muted">暂无</div> : null}
            {(tcp?.tx ?? []).slice(-12).reverse().map((record, index) => (
              <div key={index} className="comm-row">
                <span className="comm-time">{timeOf(record.at)}</span>
                <span className="comm-peer">{record.peer ?? ''}</span>
                <span className="comm-text">{record.text ?? ''}</span>
              </div>
            ))}
          </div>
        </section>
      </div>
    </aside>
  );
}
