import type { AgentTask, TaskAction } from "../lib/types";

type Props = {
  task: AgentTask;
  busy?: boolean;
  onAction: (action: TaskAction) => void;
};

const STATUS_LABEL: Record<string, string> = {
  running: "执行中",
  awaiting_approval: "等待审批",
  completed: "已完成",
  cancelled: "已取消",
  failed: "失败",
};

const STATUS_STYLE: Record<string, string> = {
  running: "bg-accent-50 text-accent-600",
  awaiting_approval: "bg-amber-50 text-amber-700",
  completed: "bg-emerald-50 text-emerald-700",
  cancelled: "bg-slate-100 text-ink-500",
  failed: "bg-red-50 text-red-600",
};

const STEP_LABEL: Record<string, string> = {
  pending: "待执行",
  running: "执行中",
  retrying: "重试中",
  done: "完成",
  failed: "失败",
  awaiting_approval: "待审批",
  rejected: "已拒绝",
};

function stepTone(status: string): string {
  if (status === "done") return "border-emerald-500 bg-emerald-500 text-white";
  if (status === "failed" || status === "rejected") return "border-red-400 bg-red-50 text-red-500";
  if (status === "awaiting_approval") return "border-amber-400 bg-amber-50 text-amber-700";
  if (status === "running" || status === "retrying") return "border-accent-500 bg-accent-50 text-accent-600";
  return "border-slate-300 bg-white text-slate-400";
}

function stepMark(status: string, index: number): string {
  if (status === "done") return "✓";
  if (status === "failed" || status === "rejected") return "!";
  if (status === "awaiting_approval") return "?";
  if (status === "running" || status === "retrying") return "…";
  return String(index + 1);
}

export default function TaskTrail({ task, busy, onAction }: Props) {
  const pendingContent =
    task.pending && typeof task.pending.args.content === "string"
      ? task.pending.args.content
      : "";
  const doneCount = task.steps.filter((step) => step.status === "done").length;

  return (
    <div className="mb-2.5 rounded-xl border border-slate-200/80 bg-slate-50/60 px-3 py-2.5">
      <div className="flex flex-wrap items-center gap-2 text-[10px] text-ink-400">
        <span className="font-medium tracking-wide text-ink-600">持久任务</span>
        <span className="rounded bg-white px-1.5 py-px font-mono text-[9px] text-ink-400 ring-1 ring-slate-200">
          {task.planner === "llm" ? "模型规划" : "规则规划"}
        </span>
        <span className="rounded bg-white px-1.5 py-px font-mono text-[9px] text-ink-400 ring-1 ring-slate-200">
          {doneCount}/{task.steps.length} 步
        </span>
        <span
          className={[
            "rounded px-1.5 py-px font-medium",
            STATUS_STYLE[task.status] ?? "bg-slate-100 text-ink-500",
          ].join(" ")}
        >
          {STATUS_LABEL[task.status] ?? task.status}
        </span>
        <span className="ml-auto font-mono text-[9px] text-ink-300">
          {task.task_id}
        </span>
      </div>

      <div className="mt-2 flex flex-col gap-1.5">
        {task.steps.map((step) => (
          <div key={step.index} className="flex items-start gap-2">
            <span
              className={[
                "mt-px flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full border text-[8px] font-semibold",
                stepTone(step.status),
              ].join(" ")}
            >
              {stepMark(step.status, step.index)}
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-baseline gap-x-2">
                <span className="font-mono text-[11px] text-ink-800">{step.tool}</span>
                {step.attempts > 1 && (
                  <span className="font-mono text-[9px] text-amber-600">
                    第 {step.attempts} 次尝试
                  </span>
                )}
                {step.summary && (
                  <span
                    className={[
                      "truncate text-[10px]",
                      step.status === "failed" || step.status === "rejected"
                        ? "text-red-500"
                        : "text-ink-400",
                    ].join(" ")}
                  >
                    {step.summary}
                  </span>
                )}
                {step.elapsed_ms > 0 && (
                  <span className="ml-auto shrink-0 font-mono text-[9px] text-ink-300">
                    {step.elapsed_ms}ms
                  </span>
                )}
              </div>
              <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[10px] text-ink-300">
                {step.why && <span className="truncate">{step.why}</span>}
                <span className="text-ink-300">
                  {STEP_LABEL[step.status] ?? step.status}
                </span>
              </div>
            </div>
          </div>
        ))}
      </div>

      {task.status === "awaiting_approval" && task.pending && (
        <div className="mt-2.5 rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2">
          <p className="text-[11px] font-medium text-amber-800">
            写操作需要人工确认：<span className="font-mono">{task.pending.tool}</span>
          </p>
          {pendingContent && (
            <p className="mt-1 whitespace-pre-wrap rounded bg-white/70 px-2 py-1 text-[11px] leading-relaxed text-ink-600">
              {pendingContent}
            </p>
          )}
          <div className="mt-2 flex flex-wrap gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => onAction("approve")}
              className="rounded-lg bg-accent-500 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-accent-600 disabled:opacity-50"
            >
              批准并继续
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onAction("reject")}
              className="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-ink-600 hover:bg-slate-50 disabled:opacity-50"
            >
              拒绝
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onAction("cancel")}
              className="rounded-lg px-2.5 py-1 text-[11px] text-ink-400 hover:text-ink-600 disabled:opacity-50"
            >
              取消任务
            </button>
          </div>
        </div>
      )}

      {task.status === "failed" && (
        <div className="mt-2 flex items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => onAction("retry")}
            className="rounded-lg bg-accent-500 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-accent-600 disabled:opacity-50"
          >
            重试任务
          </button>
        </div>
      )}

      {task.status === "running" && (
        <div className="mt-2 flex items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => onAction("resume")}
            className="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-ink-600 hover:bg-slate-50 disabled:opacity-50"
          >
            恢复任务
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => onAction("cancel")}
            className="rounded-lg px-2.5 py-1 text-[11px] text-ink-400 hover:text-ink-600 disabled:opacity-50"
          >
            取消任务
          </button>
        </div>
      )}

      {task.error && (
        <p className="mt-2 text-[11px] leading-relaxed text-red-600">{task.error}</p>
      )}
    </div>
  );
}
