import { useEffect, useRef, useState } from "react";
import type { AgentAuditOverview, AgentNote, AgentTaskSummary, ChatMode, Message, TaskAction } from "../lib/types";
import MessageBubble from "./MessageBubble";
import TaskHistory from "./TaskHistory";

type Props = {
  brandName: string;
  messages: Message[];
  streaming: boolean;
  liveLlm: boolean;
  mode: ChatMode;
  onModeChange: (mode: ChatMode) => void;
  onSend: (text: string) => void;
  onStop: () => void;
  onTaskAction: (messageId: string, taskId: string, action: TaskAction, comment?: string, approver?: string) => void;
  onVerifyTaskAudit: (messageId: string, taskId: string) => Promise<void>;
  onFeedback: (message: Message, verdict: "up" | "down", note: string) => Promise<void>;
  taskHistory: AgentTaskSummary[];
  taskTotal: number;
  taskCounts: Record<string, number>;
  taskLoadingMore: boolean;
  taskQuery: string;
  taskStatus: string;
  onTaskQueryChange: (value: string) => void;
  onTaskStatusChange: (value: string) => void;
  noteQuery: string;
  noteTotal: number;
  noteLoadingMore: boolean;
  onNoteQueryChange: (value: string) => void;
  onNoteLoadMore: () => void;
  exportHref: string;
  noteExportHref: string;
  notes: AgentNote[];
  onOpenTask: (taskId: string) => void;
  onDeleteTask: (taskId: string) => void;
  onEditNote: (noteId: string, content: string) => void;
  onDeleteNote: (noteId: string) => void;
  onRefreshTasks: () => void;
  onCleanupFinished: () => void;
  onAuditCheck: () => void;
  auditOverview: AgentAuditOverview | null;
  auditLoading: boolean;
  auditError: boolean;
  auditReportHref: string;
  onLoadMoreTasks: () => void;
  // 空库时不摆示例问题：那三条是讲 RAG 技术的，客户点了只会得到拒答，
  // 看起来像系统坏了。先等人上传东西。
  hasDocuments?: boolean;
};

const EXAMPLES: Record<ChatMode, string[]> = {
  fast: [
    "RAG 的文档切分按固定字数还是按语义切？",
    "向量检索之外为什么还要加关键词检索？",
    "Agent 怎么防止陷入死循环？",
  ],
  agent: [
    "知识库里有多少文档和片段？",
    "12*8+3 等于多少",
    "Agent 怎么防止陷入死循环？",
  ],
  team: [
    "混合检索的权重怎么定",
    "文档切分为什么要按结构切",
    "Kubernetes 的 Pod 怎么调度",
  ],
  task: [
    "知识库里有多少文档和片段？",
    "记一条笔记：验证人工审批与断点续跑",
    "查看已保存的笔记",
  ],
};

const MODE_HINT: Record<ChatMode, string> = {
  fast: "单轮检索：召回 → 重排 → 生成",
  agent: "先规划，再调工具，最后生成",
  team: "四角色：检索 → 分析 → 写作 → 校验",
  task: "持久任务：步骤落库，写操作需审批，中断可恢复",
};

const MODE_LABEL: Record<ChatMode, string> = {
  fast: "快速问答",
  agent: "Agent 模式",
  team: "多角色",
  task: "任务模式",
};

export default function Chat({
  brandName,
  messages,
  streaming,
  liveLlm,
  mode,
  onModeChange,
  onSend,
  onStop,
  onTaskAction,
  onVerifyTaskAudit,
  onFeedback,
  taskHistory,
  taskTotal,
  taskCounts,
  taskLoadingMore,
  taskQuery,
  taskStatus,
  onTaskQueryChange,
  onTaskStatusChange,
  noteQuery,
  noteTotal,
  noteLoadingMore,
  onNoteQueryChange,
  onNoteLoadMore,
  exportHref,
  noteExportHref,
  notes,
  onOpenTask,
  onDeleteTask,
  onEditNote,
  onDeleteNote,
  onRefreshTasks,
  onCleanupFinished,
  onAuditCheck,
  auditOverview,
  auditLoading,
  auditError,
  auditReportHref,
  onLoadMoreTasks,
  hasDocuments,
}: Props) {
  const [draft, setDraft] = useState("");
  const bottomRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages]);

  function submit() {
    const text = draft.trim();
    if (!text || streaming) return;
    setDraft("");
    if (textareaRef.current) textareaRef.current.style.height = "auto";
    onSend(text);
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex-1 overflow-y-auto px-6 py-5">
        <div className="mx-auto flex max-w-4xl flex-col gap-4">
          {mode === "task" && (
            <TaskHistory
              items={taskHistory}
              total={taskTotal}
              counts={taskCounts}
              loadingMore={taskLoadingMore}
              query={taskQuery}
              statusFilter={taskStatus}
              onQueryChange={onTaskQueryChange}
              onStatusChange={onTaskStatusChange}
              noteQuery={noteQuery}
              noteTotal={noteTotal}
              noteLoadingMore={noteLoadingMore}
              onNoteQueryChange={onNoteQueryChange}
              onNoteLoadMore={onNoteLoadMore}
              noteExportHref={noteExportHref}
              notes={notes}
              onOpen={onOpenTask}
              onDelete={onDeleteTask}
              onEditNote={onEditNote}
              onDeleteNote={onDeleteNote}
              exportHref={exportHref}
              onRefresh={onRefreshTasks}
              onCleanupFinished={onCleanupFinished}
              onAuditCheck={onAuditCheck}
              auditOverview={auditOverview}
              auditLoading={auditLoading}
              auditError={auditError}
              auditReportHref={auditReportHref}
              onLoadMore={onLoadMoreTasks}
            />
          )}

          {messages.length === 0 && (
            <div className="mt-6 text-center">
              <h1 className="text-[20px] font-semibold text-ink-900">
                {brandName}
              </h1>
              <p className="mt-2 text-[12px] leading-relaxed text-ink-500">
                上传文档，直接问它
              </p>

              <div className="mx-auto mt-6 grid w-full max-w-xl grid-cols-3 gap-2">
                {[
                  { title: "混合检索", detail: "向量 + 词法 0.6/0.4" },
                  { title: "二阶段重排", detail: "召回 6 → 精排 3" },
                  { title: "流式引用", detail: "逐字输出 · 编号可回查" },
                ].map((card) => (
                  <div
                    key={card.title}
                    className="rounded-xl border border-slate-200/80 bg-white px-2.5 py-3"
                  >
                    <p className="text-[11px] font-medium text-ink-700">{card.title}</p>
                    <p className="mt-1 font-mono text-[10px] leading-relaxed text-ink-300">
                      {card.detail}
                    </p>
                  </div>
                ))}
              </div>

              <div className="mx-auto mt-6 flex w-full max-w-xl flex-col items-center gap-2">
                {hasDocuments === false && (
                  <p className="rounded-xl border border-dashed border-slate-200 bg-white px-4 py-3 text-center text-[12px] leading-5 text-ink-400">
                    这个知识库还是空的。先在左侧上传一份文档，再回这里提问。
                    <br />
                    问得越具体越好，比如「保证金怎么算」「审批要几个工作日」。
                  </p>
                )}
                {(hasDocuments === false ? [] : EXAMPLES[mode]).map((example) => (
                  <button
                    key={example}
                    type="button"
                    onClick={() => onSend(example)}
                    className="w-full rounded-xl border border-slate-200 bg-white px-4 py-2.5 text-left text-[12px] text-ink-700 transition-colors hover:border-accent-500 hover:text-accent-600"
                  >
                    {example}
                  </button>
                ))}
              </div>
            </div>
          )}

          {messages.map((message) => (
            <MessageBubble
              key={message.id}
              message={message}
              onTaskAction={onTaskAction}
              onVerifyTaskAudit={onVerifyTaskAudit}
              onOpenTask={onOpenTask}
              onFeedback={onFeedback}
            />
          ))}
          <div ref={bottomRef} />
        </div>
      </div>

      <div className="border-t border-slate-200/70 bg-white/80 px-6 py-3 backdrop-blur">
        <div className="mx-auto max-w-4xl">
          <div className="mb-1.5 flex items-center gap-1.5">
            {(["fast", "agent", "team", "task"] as ChatMode[]).map((item) => (
              <button
                key={item}
                type="button"
                onClick={() => onModeChange(item)}
                disabled={streaming}
                className={[
                  "rounded-full px-2.5 py-0.5 text-[10px] font-medium transition-colors disabled:cursor-not-allowed",
                  mode === item
                    ? "bg-ink-900 text-white"
                    : "text-ink-400 hover:text-ink-700",
                ].join(" ")}
              >
                {MODE_LABEL[item]}
              </button>
            ))}
            <span className="ml-1 font-mono text-[10px] text-ink-300">{MODE_HINT[mode]}</span>
          </div>

          <div className="flex items-end gap-2 rounded-2xl border border-slate-200 bg-white px-3 py-2 focus-within:border-accent-500">
            <textarea
              ref={textareaRef}
              value={draft}
              rows={1}
              placeholder="问点什么，Enter 发送 / Shift+Enter 换行"
              onChange={(event) => {
                setDraft(event.target.value);
                const el = event.currentTarget;
                el.style.height = "auto";
                el.style.height = `${Math.min(el.scrollHeight, 140)}px`;
              }}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  submit();
                }
              }}
              className="max-h-[140px] flex-1 resize-none bg-transparent text-[13px] leading-relaxed text-ink-900 outline-none placeholder:text-ink-300"
            />
            {streaming ? (
              <button
                type="button"
                onClick={onStop}
                className="shrink-0 rounded-xl bg-slate-100 px-3 py-1.5 text-[12px] font-medium text-ink-700 hover:bg-slate-200"
              >
                停止
              </button>
            ) : (
              <button
                type="button"
                onClick={submit}
                disabled={!draft.trim()}
                className="shrink-0 rounded-xl bg-accent-500 px-3 py-1.5 text-[12px] font-medium text-white transition-colors hover:bg-accent-600 disabled:cursor-not-allowed disabled:bg-slate-200 disabled:text-ink-300"
              >
                发送
              </button>
            )}
          </div>
          <p className="mt-1.5 text-center font-mono text-[10px] text-ink-300">
            {liveLlm ? "live model · streaming" : "offline extractive mode · 配置 RAG_API_KEY 接入真实模型"}
          </p>
        </div>
      </div>
    </div>
  );
}
