import type { AgentTaskSummary } from "../lib/types";

type Props = {
  items: AgentTaskSummary[];
  onOpen: (taskId: string) => void;
  onRefresh: () => void;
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

function formatTime(seconds: number): string {
  return new Date(seconds * 1000).toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export default function TaskHistory({ items, onOpen, onRefresh }: Props) {
  if (items.length === 0) return null;
  return (
    <div className="mb-4 rounded-xl border border-slate-200/80 bg-white px-3 py-2.5">
      <div className="flex items-center gap-2">
        <span className="text-[11px] font-medium text-ink-600">最近任务</span>
        <span className="font-mono text-[9px] text-ink-300">{items.length} 条</span>
        <button
          type="button"
          onClick={onRefresh}
          className="ml-auto text-[10px] text-ink-400 hover:text-ink-600"
        >
          刷新
        </button>
      </div>
      <div className="mt-2 flex flex-col divide-y divide-slate-100">
        {items.slice(0, 8).map((item) => (
          <button
            key={item.task_id}
            type="button"
            onClick={() => onOpen(item.task_id)}
            className="flex w-full items-center gap-2 py-1.5 text-left transition-colors hover:bg-slate-50"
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
        ))}
      </div>
    </div>
  );
}
