import { useState } from "react";
import type { AgentAuditIssue, AgentAuditOverview, AgentNote, AgentTaskSummary } from "../lib/types";

type Props = {
  items: AgentTaskSummary[];
  total: number;
  counts: Record<string, number>;
  loadingMore?: boolean;
  query: string;
  statusFilter: string;
  onQueryChange: (value: string) => void;
  onStatusChange: (value: string) => void;
  noteQuery: string;
  noteTotal: number;
  noteLoadingMore?: boolean;
  onNoteQueryChange: (value: string) => void;
  onNoteLoadMore: () => void;
  noteExportHref: string;
  notes: AgentNote[];
  onOpen: (taskId: string) => void;
  onDelete: (taskId: string) => void;
  onEditNote: (noteId: string, content: string) => void;
  onDeleteNote: (noteId: string) => void;
  exportHref: string;
  onRefresh: () => void;
  onCleanupFinished: () => void;
  onAuditCheck: () => void;
  auditOverview: AgentAuditOverview | null;
  auditLoading: boolean;
  auditError: boolean;
  auditReportHref: string;
  onLoadMore: () => void;
};

const STATUS_LABEL: Record<string, string> = {
  running: "执行中",
  awaiting_approval: "待审批",
  completed: "已完成",
  cancelled: "已取消",
  failed: "失败",
};

const STATUS_TONE: Record<string, string> = {
  running: "bg-accent-50 text-accent-600",
  awaiting_approval: "bg-amber-50 text-amber-700",
  completed: "bg-emerald-50 text-emerald-700",
  cancelled: "bg-slate-100 text-ink-500",
  failed: "bg-red-50 text-red-600",
};

function auditIssueLabel(issue: AgentAuditIssue): string {
  if (issue.kind === "anchor") {
    return issue.reason === "anchor missing" ? "未锚定" : "锚定不匹配";
  }
  return issue.broken_at === null
    ? "哈希链异常"
    : `哈希链断点 #${issue.broken_at + 1}`;
}

function formatTime(seconds: number): string {
  return new Date(seconds * 1000).toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export default function TaskHistory({
  items,
  total,
  counts,
  loadingMore,
  query,
  statusFilter,
  onQueryChange,
  onStatusChange,
  noteQuery,
  noteTotal,
  noteLoadingMore,
  onNoteQueryChange,
  onNoteLoadMore,
  noteExportHref,
  notes,
  onOpen,
  onDelete,
  onEditNote,
  onDeleteNote,
  exportHref,
  onRefresh,
  onCleanupFinished,
  onAuditCheck,
  auditOverview,
  auditLoading,
  auditError,
  auditReportHref,
  onLoadMore,
}: Props) {
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState("");
  const hasActiveFilter = Boolean(query.trim()) || statusFilter !== "all";
  const hasActiveNoteFilter = Boolean(noteQuery.trim());
  if (items.length === 0 && notes.length === 0 && !hasActiveFilter && !hasActiveNoteFilter) return null;

  const totalCount = Math.max(total, items.length);
  const terminalStatuses = ["completed", "cancelled", "failed"];
  const cleanupCount = terminalStatuses.includes(statusFilter)
    ? totalCount
    : terminalStatuses.reduce((sum, key) => sum + (counts[key] ?? 0), 0);
  const noteTotalCount = Math.max(noteTotal, notes.length);
  const auditAnomalies = auditOverview
    ? [
        auditOverview.broken - auditOverview.anchor.broken > 0
          ? `${auditOverview.broken - auditOverview.anchor.broken} 个哈希链异常`
          : "",
        auditOverview.anchor.broken > 0
          ? `${auditOverview.anchor.broken} 个锚定异常`
          : "",
        auditOverview.anchor.missing > 0
          ? `${auditOverview.anchor.missing} 个未锚定`
          : "",
      ].filter(Boolean)
    : [];
  const showTaskPanel = items.length > 0 || hasActiveFilter || totalCount > 0;
  const showNotesPanel = notes.length > 0 || hasActiveNoteFilter || noteTotalCount > 0;

  return (
    <div className="mb-4 grid gap-3 md:grid-cols-2">
      {showTaskPanel && (
      <div className="rounded-xl border border-slate-200/80 bg-white px-3 py-2.5">
      <div className="flex items-center gap-2">
        <span className="text-[11px] font-medium text-ink-600">最近任务</span>
        <span className="font-mono text-[9px] text-ink-300">
          {items.length < totalCount ? `${items.length}/${totalCount} 条` : `${totalCount} 条`}
        </span>
        <div className="ml-auto flex items-center gap-1.5">
          <button
            type="button"
            disabled={auditLoading}
            onClick={onAuditCheck}
            title="重新计算当前工作区全部任务的审计哈希链与锚定状态"
            className="text-[10px] text-accent-600 hover:text-accent-500 disabled:opacity-50"
          >
            {auditLoading ? "体检中…" : auditOverview ? "重新体检" : "审计体检"}
          </button>
          {cleanupCount > 0 && (
            <button
              type="button"
              onClick={onCleanupFinished}
              title="清理当前筛选下已结束的任务，已保存笔记会保留"
              className="text-[10px] text-ink-400 hover:text-red-500"
            >
              清理已结束 ({cleanupCount})
            </button>
          )}
          <a
            href={exportHref}
            download="knowledge-desk-tasks.csv"
            title="导出当前筛选结果（CSV）"
            className="text-[10px] text-accent-600 hover:text-accent-500"
          >
            导出 CSV
          </a>
          <button
            type="button"
            onClick={onRefresh}
            className="text-[10px] text-ink-400 hover:text-ink-600"
          >
            刷新
          </button>
        </div>
      </div>
      <div className="mt-2 flex items-center gap-1.5">
        <input
          value={query}
          onChange={(event) => onQueryChange(event.target.value)}
          placeholder="搜索任务…"
          className="min-w-0 flex-1 rounded-lg border border-slate-200 px-2 py-1 text-[10px] text-ink-700 outline-none placeholder:text-ink-300 focus:border-accent-500"
        />
        <select
          value={statusFilter}
          onChange={(event) => onStatusChange(event.target.value)}
          className="shrink-0 rounded-lg border border-slate-200 bg-white px-1.5 py-1 text-[10px] text-ink-600 outline-none focus:border-accent-500"
        >
          <option value="all">全部状态 ({counts.all ?? totalCount})</option>
          <option value="awaiting_approval">待审批 ({counts.awaiting_approval ?? 0})</option>
          <option value="completed">已完成 ({counts.completed ?? 0})</option>
          <option value="failed">失败 ({counts.failed ?? 0})</option>
          <option value="cancelled">已取消 ({counts.cancelled ?? 0})</option>
          <option value="running">执行中 ({counts.running ?? 0})</option>
        </select>
      </div>
      {auditOverview && (
        <div
          className={[
            "mt-2 rounded-lg border px-2 py-1.5 text-[10px]",
            auditOverview.healthy
              ? "border-emerald-100 bg-emerald-50/60 text-emerald-700"
              : "border-red-100 bg-red-50/60 text-red-700",
          ].join(" ")}
        >
          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
            <span className="font-medium">
              审计体检：{auditAnomalies.length > 0 ? auditAnomalies.join(" · ") : "全部通过"}
            </span>
            <span className="font-mono text-[9px] opacity-70">
              {auditOverview.tasks} 个任务 · {auditOverview.events} 条事件
              {auditOverview.anchor.enabled
                ? ` · 锚定 ${auditOverview.anchor.anchored}/${auditOverview.tasks}`
                : ""}
            </span>
            <a
              href={auditReportHref}
              download="knowledge-desk-audit-health.md"
              title="导出当前工作区的审计体检报告（Markdown）"
              className="ml-auto shrink-0 text-[9px] underline opacity-80 hover:opacity-100"
            >
              导出体检报告
            </a>
          </div>
          {auditOverview.issues.length > 0 && (
            <div className="mt-1 flex flex-wrap items-center gap-1">
              {auditOverview.issues.slice(0, 4).map((issue) => (
                <button
                  key={issue.task_id}
                  type="button"
                  title={`${issue.question}（${issue.reason}）`}
                  onClick={() => onOpen(issue.task_id)}
                  className="rounded bg-white/80 px-1.5 py-px font-mono text-[9px] text-red-600 ring-1 ring-red-200 hover:bg-white"
                >
                  {issue.task_id.slice(0, 6)} · {auditIssueLabel(issue)}
                </button>
              ))}
              {auditOverview.issues.length > 4 && (
                <span className="text-[9px] opacity-70">
                  另有 {auditOverview.issues.length - 4} 条
                </span>
              )}
            </div>
          )}
        </div>
      )}
      {auditError && (
        <p className="mt-1.5 text-[10px] text-red-500">审计体检请求失败，请稍后重试</p>
      )}
      <div className="mt-2 flex max-h-[320px] flex-col divide-y divide-slate-100 overflow-y-auto">
        {items.map((item) => (
          <div key={item.task_id} className="flex items-center gap-2 py-1.5">
            <button
              type="button"
              onClick={() => onOpen(item.task_id)}
              className="flex min-w-0 flex-1 items-center gap-2 text-left transition-colors hover:bg-slate-50"
            >
              <span
                className={[
                  "shrink-0 rounded px-1.5 py-px text-[9px] font-medium",
                  STATUS_TONE[item.status] ?? "bg-slate-100 text-ink-500",
                ].join(" ")}
              >
                {STATUS_LABEL[item.status] ?? item.status}
              </span>
              <span className="min-w-0 flex-1 truncate text-[11px] text-ink-700">
                {item.question}
              </span>
              <span className="hidden shrink-0 font-mono text-[9px] text-ink-300 sm:inline">
                {item.done_steps}/{item.total_steps} 步
              </span>
              <span className="shrink-0 font-mono text-[9px] text-ink-300">
                {formatTime(item.updated_at)}
              </span>
              <span className="shrink-0 text-[10px] text-accent-600">打开</span>
            </button>
            {["completed", "cancelled", "failed"].includes(item.status) && (
              <button
                type="button"
                onClick={() => onDelete(item.task_id)}
                className="shrink-0 text-[10px] text-ink-300 hover:text-red-500"
              >
                删除
              </button>
            )}
          </div>
        ))}
        {items.length === 0 && (
          <p className="py-2 text-center text-[10px] text-ink-300">没有匹配的任务</p>
        )}
      </div>
      {totalCount > items.length && (
        <div className="mt-1.5 flex justify-center">
          <button
            type="button"
            disabled={loadingMore}
            onClick={onLoadMore}
            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[10px] text-ink-500 hover:bg-slate-50 disabled:opacity-50"
          >
            {loadingMore ? "加载中…" : `加载更多（还有 ${totalCount - items.length} 条）`}
          </button>
        </div>
      )}
      </div>
      )}

      {showNotesPanel && (
        <div className="rounded-xl border border-slate-200/80 bg-white px-3 py-2.5">
          <div className="flex items-center gap-2">
            <span className="text-[11px] font-medium text-ink-600">已保存笔记</span>
            <span className="font-mono text-[9px] text-ink-300">
              {notes.length < noteTotalCount ? `${notes.length}/${noteTotalCount} 条` : `${noteTotalCount} 条`}
            </span>
            <a
              href={noteExportHref}
              download="knowledge-desk-notes.csv"
              title="导出当前筛选笔记（CSV）"
              className="ml-auto text-[10px] text-accent-600 hover:text-accent-500"
            >
              导出 CSV
            </a>
          </div>
          <input
            value={noteQuery}
            onChange={(event) => onNoteQueryChange(event.target.value)}
            placeholder="搜索笔记…"
            className="mt-2 w-full rounded-lg border border-slate-200 px-2 py-1 text-[10px] text-ink-700 outline-none placeholder:text-ink-300 focus:border-accent-500"
          />
          <div className="mt-2 flex max-h-[220px] flex-col gap-1.5 overflow-y-auto">
            {notes.map((note) => (
              <div
                key={note.id}
                className="rounded-lg border border-slate-100 bg-slate-50/60 px-2.5 py-1.5"
              >
                {editingId === note.id ? (
                  <>
                    <textarea
                      value={editDraft}
                      onChange={(event) => setEditDraft(event.target.value)}
                      maxLength={1000}
                      rows={3}
                      aria-label={`编辑笔记内容 ${note.id}`}
                      className="w-full resize-y rounded-lg border border-accent-500 bg-white px-2 py-1 text-[11px] leading-relaxed text-ink-700 outline-none"
                    />
                    <div className="mt-1 flex items-center gap-2">
                      <button
                        type="button"
                        disabled={!editDraft.trim()}
                        onClick={() => {
                          const content = editDraft.trim();
                          if (!content) return;
                          onEditNote(note.id, content);
                          setEditingId(null);
                        }}
                        className="rounded bg-accent-500 px-2 py-0.5 text-[10px] font-medium text-white hover:bg-accent-600 disabled:opacity-50"
                      >
                        保存
                      </button>
                      <button
                        type="button"
                        onClick={() => setEditingId(null)}
                        className="rounded border border-slate-300 bg-white px-2 py-0.5 text-[10px] text-ink-500 hover:bg-slate-50"
                      >
                        取消
                      </button>
                      <span className="ml-auto font-mono text-[9px] text-ink-300">
                        {editDraft.trim().length}/1000
                      </span>
                    </div>
                  </>
                ) : (
                  <>
                    <p className="whitespace-pre-wrap text-[11px] leading-relaxed text-ink-700">
                      {note.content}
                    </p>
                    {note.task_id && (
                      <div className="mt-0.5 flex min-w-0 items-center text-[9px] text-ink-300">
                        {note.source_question ? (
                          <button
                            type="button"
                            title={`打开来源任务 ${note.task_id}`}
                            onClick={() => onOpen(note.task_id)}
                            className="flex min-w-0 items-center gap-1 text-left text-accent-600 transition-colors hover:text-accent-500"
                          >
                            <span className="shrink-0">来源任务：</span>
                            <span className="min-w-0 truncate">{note.source_question}</span>
                            <span className="shrink-0 text-ink-300">
                              · {STATUS_LABEL[note.source_status ?? ""] ?? note.source_status}
                            </span>
                          </button>
                        ) : (
                          <span>来源任务已删除</span>
                        )}
                      </div>
                    )}
                    <div className="mt-1 flex items-center gap-2 font-mono text-[9px] text-ink-300">
                      <span>{note.id}</span>
                      {typeof note.updated_at === "number" &&
                        note.updated_at > note.created_at + 0.001 && (
                          <span className="text-amber-600">已编辑</span>
                        )}
                      <span className="ml-auto">
                        {formatTime(note.updated_at || note.created_at)}
                      </span>
                      <button
                        type="button"
                        aria-label={`编辑笔记 ${note.id}`}
                        onClick={() => {
                          setEditingId(note.id);
                          setEditDraft(note.content);
                        }}
                        className="text-[10px] text-ink-300 transition-colors hover:text-accent-600"
                      >
                        编辑
                      </button>
                      <button
                        type="button"
                        aria-label={`删除笔记 ${note.id}`}
                        onClick={() => onDeleteNote(note.id)}
                        className="text-[10px] text-ink-300 transition-colors hover:text-red-500"
                      >
                        删除
                      </button>
                    </div>
                  </>
                )}
              </div>
            ))}
            {notes.length === 0 && (
              <p className="py-2 text-center text-[10px] text-ink-300">没有匹配的笔记</p>
            )}
          </div>
          {noteTotalCount > notes.length && (
            <div className="mt-1.5 flex justify-center">
              <button
                type="button"
                disabled={noteLoadingMore}
                onClick={onNoteLoadMore}
                className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[10px] text-ink-500 hover:bg-slate-50 disabled:opacity-50"
              >
                {noteLoadingMore
                  ? "加载中…"
                  : `加载更多笔记（还有 ${noteTotalCount - notes.length} 条）`}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
