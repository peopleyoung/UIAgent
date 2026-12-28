import { useEffect, useMemo, useRef, useState } from 'react';
import { api, describeAiError } from '../api/client';
import type { AiBoardResult, BoardDocument, BoardVersion } from '../api/types';
import { CATALOG_ID, CATALOG_PROTOCOL_VERSION } from '../a2ui/catalog';
import { useToast } from '../ui/toast';

export interface AiReceipt {
  source: 'rule' | 'llm';
  attempts: number;
  latencyMs: number;
  appliedCount: number;
}

export interface ChatMessage {
  id: number;
  role: 'user' | 'assistant';
  text: string;
  receipt?: AiReceipt;
}

export interface AiPanelProps {
  draft: BoardDocument | null;
  versions: BoardVersion[];
  onBoardReplaced: (board: BoardDocument) => void;
  onUndo: () => void;
  onRollback: (version: number) => void;
  onImported: (board: BoardDocument) => void;
  onRefreshVersions: () => void;
}

const QUICK_CHIPS = [
  '把焊接面和皇冠面的检测图并排对比',
  '显示二值化 1 的中间结果',
  '加一张产品总数 KPI',
  '删除第 3 张卡片',
  '清空画布',
];

/** 与后端 `MAX_HISTORY_TURNS` 对齐：只带最近几轮，多了既费 token 也让模型跑偏。 */
const MAX_HISTORY_TURNS = 6;

function sourceLabel(source: 'rule' | 'llm'): string {
  return source === 'rule' ? '规则编排' : '大模型编排';
}

export function AiPanel({
  draft,
  versions,
  onBoardReplaced,
  onUndo,
  onRollback,
  onImported,
  onRefreshVersions,
}: AiPanelProps) {
  const toast = useToast();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [instruction, setInstruction] = useState('');
  const [sending, setSending] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [showVersions, setShowVersions] = useState(false);
  const nextId = useRef(1);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!sending) {
      setElapsed(0);
      return;
    }
    const started = Date.now();
    const timer = window.setInterval(() => setElapsed(Math.floor((Date.now() - started) / 1000)), 500);
    return () => window.clearInterval(timer);
  }, [sending]);

  useEffect(() => {
    const node = listRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [messages, sending]);

  const canSend = instruction.trim().length > 0 && !sending;

  const send = async (text: string) => {
    const trimmed = text.trim();
    if (!trimmed || sending) return;
    const previousBoard = draft;
    const history = messages
      .filter((message) => message.text.trim().length > 0)
      .slice(-MAX_HISTORY_TURNS)
      .map((message) => ({ role: message.role, content: message.text }));
    const userMessage: ChatMessage = { id: nextId.current++, role: 'user', text: trimmed };
    setMessages((current) => [...current, userMessage]);
    setInstruction('');
    setSending(true);
    try {
      const result: AiBoardResult = await api.aiBoard({
        instruction: trimmed,
        currentBoard: previousBoard,
        save: true,
        history,
      });
      if (!result.unchanged) onBoardReplaced(result.board);
      const receipt: AiReceipt = {
        source: result.source,
        attempts: result.attempts,
        latencyMs: result.llm?.latencyMs ?? 0,
        appliedCount: result.appliedCount,
      };
      setMessages((current) => [
        ...current,
        { id: nextId.current++, role: 'assistant', text: result.reply || '看板已更新。', receipt },
      ]);
    } catch (error) {
      const reason = describeAiError(error);
      toast.push(reason, 'error');
      setMessages((current) => [...current, { id: nextId.current++, role: 'assistant', text: reason }]);
    } finally {
      setSending(false);
    }
  };

  const exportTemplate = async () => {
    try {
      const document = await api.exportBoard();
      const payload: BoardDocument = {
        ...document,
        formatVersion: document.formatVersion ?? 1,
        protocolVersion: document.protocolVersion || CATALOG_PROTOCOL_VERSION,
        catalogId: document.catalogId || CATALOG_ID,
      };
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const anchor = window.document.createElement('a');
      anchor.href = url;
      anchor.download = 'uiagent-board.imui.json';
      anchor.click();
      URL.revokeObjectURL(url);
      toast.push('已导出看板模板 uiagent-board.imui.json', 'ok');
    } catch (error) {
      toast.push(`导出失败：${describeAiError(error)}`, 'error');
    }
  };

  const importTemplate = async (file: File) => {
    try {
      const text = await file.text();
      const document = JSON.parse(text) as BoardDocument;
      const result = await api.importBoard(document);
      onImported(result.board);
      toast.push('已导入看板模板', 'ok');
    } catch (error) {
      toast.push(`导入失败：${describeAiError(error)}`, 'error');
    }
  };

  const versionList = useMemo(
    () => [...versions].sort((a, b) => b.version - a.version),
    [versions],
  );

  /** 只有最新一条回执可以撤销：走服务端撤销栈，避免旧快照直接覆盖当前草稿。 */
  const lastReceiptId = useMemo(() => {
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      if (messages[index].receipt) return messages[index].id;
    }
    return null;
  }, [messages]);

  return (
    <div className="ai-panel">
      <div className="ai-toolbar">
        <button type="button" onClick={onUndo}>
          撤销上次修改
        </button>
        <button
          type="button"
          onClick={() => {
            setShowVersions((current) => !current);
            onRefreshVersions();
          }}
        >
          历史版本
        </button>
        <button type="button" onClick={() => void exportTemplate()}>
          导出模板
        </button>
        <button type="button" onClick={() => fileRef.current?.click()}>
          导入模板
        </button>
        <input
          ref={fileRef}
          type="file"
          accept="application/json,.json,.imui.json"
          className="is-hidden"
          data-testid="board-import-input"
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) void importTemplate(file);
            event.target.value = '';
          }}
        />
      </div>

      {showVersions ? (
        <div className="ai-versions" data-testid="board-versions">
          {versionList.length === 0 ? <div className="muted">还没有发布版本</div> : null}
          {versionList.map((version) => (
            <div key={version.version} className="version-row">
              <span>v{version.version}</span>
              <span className="muted">{version.note || '无备注'}</span>
              <button type="button" onClick={() => onRollback(version.version)}>
                恢复
              </button>
            </div>
          ))}
        </div>
      ) : null}

      <div className="ai-messages" ref={listRef}>
        <div className="ai-welcome">
          <div className="ai-welcome-title">看板编排助手</div>
          <div className="ai-welcome-text">
            用一句话描述你想看的卡片，例如「把焊接面和皇冠面的检测图并排对比」。规则能直接命中的指令会立刻生效，其余交给大模型。
          </div>
          <div className="ai-chips">
            {QUICK_CHIPS.map((chip) => (
              <button key={chip} type="button" className="ai-chip" onClick={() => void send(chip)} disabled={sending}>
                {chip}
              </button>
            ))}
          </div>
        </div>

        {messages.map((message) => (
          <div key={message.id} className={`ai-message is-${message.role}`}>
            <div className="ai-text">{message.text}</div>
            {message.receipt ? (
              <div className="ai-receipt" data-testid="ai-receipt">
                <span className={`receipt-source is-${message.receipt.source}`}>{sourceLabel(message.receipt.source)}</span>
                <span>尝试 {message.receipt.attempts} 次</span>
                <span>耗时 {Math.round(message.receipt.latencyMs)} ms</span>
                <span>改动 {message.receipt.appliedCount} 处</span>
                {message.id === lastReceiptId ? (
                  <button type="button" className="receipt-undo" data-testid="receipt-undo" onClick={onUndo}>
                    撤销
                  </button>
                ) : null}
              </div>
            ) : null}
          </div>
        ))}

        {sending ? (
          <div className="ai-message is-assistant is-pending" data-testid="ai-pending">
            正在编排… {elapsed}s
          </div>
        ) : null}
      </div>

      <div className="ai-composer">
        <textarea
          value={instruction}
          placeholder="描述你想要的看板改动，Enter 发送，Shift+Enter 换行"
          onChange={(event) => setInstruction(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.shiftKey) {
              event.preventDefault();
              void send(instruction);
            }
          }}
        />
        <button type="button" className="is-primary" onClick={() => void send(instruction)} disabled={!canSend}>
          发送
        </button>
      </div>
    </div>
  );
}
