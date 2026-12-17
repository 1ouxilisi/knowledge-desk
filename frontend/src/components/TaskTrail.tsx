import { useState } from "react";
import type { AgentTask, TaskAction } from "../lib/types";

type Props = {
  task: AgentTask;
  busy?: boolean;
  onAction: (action: TaskAction, comment?: string, approver?: string) => void;
  onOpenTask?: (taskId: string) => void;
  onVerifyAudit?: () => Promise<void>;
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

const EVENT_LABEL: Record<string, string> = {
  created: "创建",
  awaiting_approval: "等待审批",
  approved: "人工批准",
  rejected: "人工拒绝",
  cancelled: "取消",
  retry: "重试",
  resumed: "恢复",
  completed: "完成",
  failed: "失败",
};

function eventTime(seconds: number): string {
  return new Date(seconds * 1000).toLocaleTimeString("zh-CN", {
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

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

export default function TaskTrail({ task, busy, onAction, onOpenTask, onVerifyAudit }: Props) {
  const pendingContent =
    task.pending && typeof task.pending.args.content === "string"
      ? task.pending.args.content
      : "";
  const [note, setNote] = useState("");
  const [approver, setApprover] = useState("");
  const [verifying, setVerifying] = useState(false);
  const [verifyError, setVerifyError] = useState(false);
  const doneCount = task.steps.filter((step) => step.status === "done").length;
  const events = task.events ?? [];
  const chain = task.audit_chain;

  return (
    <div className="mb-2.5 rounded-xl border border-slate-200/80 bg-slate-50/60 px-3 py-2.5">
      <div className="flex flex-wrap items-center gap-2 text-[10px] text-ink-400">
        <span className="font-medium tracking-wide text-ink-600">持久任务</span>
        <span className="rounded bg-white px-1.5 py-px font-mono text-[9px] text-ink-400 ring-1 ring-slate-200">
          {task.planner === "llm" ? "模型规划" : "规则规划"}
        </span>
        {task.rerun_of && (
          onOpenTask ? (
            <button
              type="button"
              title={`打开来源任务 ${task.rerun_of}`}
              onClick={() => onOpenTask(task.rerun_of!)}
              className="rounded bg-white px-1.5 py-px font-mono text-[9px] text-accent-600 ring-1 ring-slate-200 transition-colors hover:bg-accent-50"
            >
              重跑自 {task.rerun_of.slice(0, 6)}
            </button>
          ) : (
            <span
              title={`重跑自 ${task.rerun_of}`}
              className="rounded bg-white px-1.5 py-px font-mono text-[9px] text-ink-400 ring-1 ring-slate-200"
            >
              重跑自 {task.rerun_of.slice(0, 6)}
            </span>
          )
        )}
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
        <a
          href={`/api/agent/tasks/${task.task_id}/report`}
          download={`knowledge-desk-task-${task.task_id}.md`}
          className="shrink-0 rounded bg-white px-1.5 py-px text-[9px] text-accent-600 ring-1 ring-slate-200 transition-colors hover:bg-accent-50"
        >
          导出报告
        </a>
      </div>

      {task.rerun_children && task.rerun_children.length > 0 && (
        <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[9px] text-ink-400">
          <span>后续重跑</span>
          {task.rerun_children.map((child) => (
            <button
              key={child.task_id}
              type="button"
              disabled={!onOpenTask}
              title={`打开重跑任务 ${child.task_id}`}
              onClick={() => onOpenTask?.(child.task_id)}
              className="rounded bg-white px-1.5 py-px font-mono text-[9px] text-accent-600 ring-1 ring-slate-200 transition-colors hover:bg-accent-50 disabled:text-ink-300"
            >
              {child.task_id.slice(0, 6)} · {STATUS_LABEL[child.status] ?? child.status}
            </button>
          ))}
        </div>
      )}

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
              {(step.approver || step.approval_note) && (
                <p className="mt-1 flex flex-wrap gap-x-2 rounded bg-white/70 px-2 py-0.5 text-[10px] text-ink-500 ring-1 ring-slate-100">
                  {step.approver && <span>审批人：{step.approver}</span>}
                  {step.approval_note && (
                    <span>审批意见：{step.approval_note}</span>
                  )}
                </p>
              )}
            </div>
          </div>
        ))}
      </div>

      {events.length > 0 && (
        <details className="mt-2 rounded-lg border border-slate-100 bg-white/70 px-2.5 py-1.5">
          <summary className="flex cursor-pointer flex-wrap items-center gap-2 text-[10px] text-ink-400">
            <span>
              执行审计 <span className="font-mono">{events.length}</span> 条
            </span>
            {chain && (
              <span
                className={[
                  "rounded px-1.5 py-px text-[9px]",
                  chain.valid
                    ? "bg-emerald-50 text-emerald-700"
                    : "bg-red-50 text-red-600",
                ].join(" ")}
              >
                {chain.valid
                  ? "哈希链校验通过"
                  : `哈希链异常（第 ${chain.broken_at ?? "?"} 条）`}
              </span>
            )}
            {chain?.anchor?.enabled && (
              <span
                title={chain.anchor.reason || "基于独立密钥的 HMAC 锚定"}
                className={[
                  "rounded px-1.5 py-px text-[9px]",
                  chain.anchor.valid === true
                    ? "bg-emerald-50 text-emerald-700"
                    : chain.anchor.valid === false
                    ? "bg-red-50 text-red-600"
                    : "bg-amber-50 text-amber-700",
                ].join(" ")}
              >
                {chain.anchor.valid === true
                  ? "已锚定"
                  : chain.anchor.valid === false
                  ? "锚定异常"
                  : "未锚定"}
              </span>
            )}
          </summary>
          <div className="mt-1.5 flex items-center justify-between gap-2">
            <span className="text-[9px] text-ink-300">
              重新计算事件哈希并核对链条断点
            </span>
            <button
              type="button"
              disabled={verifying || !onVerifyAudit}
              onClick={async () => {
                if (!onVerifyAudit || verifying) return;
                setVerifying(true);
                setVerifyError(false);
                try {
                  await onVerifyAudit();
                } catch {
                  setVerifyError(true);
                } finally {
                  setVerifying(false);
                }
              }}
              className="shrink-0 rounded border border-slate-200 bg-white px-2 py-0.5 text-[9px] font-medium text-accent-600 hover:bg-accent-50 disabled:opacity-50"
            >
              {verifying ? "校验中…" : "重新校验"}
            </button>
          </div>
          {verifyError && (
            <p className="mt-1 text-[9px] text-red-500">校验请求失败，请稍后重试</p>
          )}
          <div className="mt-1.5 flex flex-col gap-1">
            {events.map((event, index) => (
              <div
                key={`${event.at}-${index}`}
                className="flex items-baseline gap-2 text-[10px] text-ink-500"
              >
                <span className="shrink-0 font-mono text-[9px] text-ink-300">
                  {eventTime(event.at)}
                </span>
                <span className="shrink-0 text-ink-600">
                  {EVENT_LABEL[event.event] ?? event.event}
                </span>
                {event.detail && (
                  <span className="truncate font-mono text-[9px] text-ink-300">
                    {event.detail}
                  </span>
                )}
                {event.hash && (
                  <span
                    title={event.hash}
                    className="ml-auto shrink-0 font-mono text-[8px] text-ink-200"
                  >
                    {event.hash.slice(0, 10)}
                  </span>
                )}
              </div>
            ))}
          </div>
        </details>
      )}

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
          <input
            value={approver}
            onChange={(event) => setApprover(event.target.value)}
            maxLength={80}
            disabled={busy}
            placeholder="审批人（可选，留档到步骤与审计）"
            className="mt-2 w-full rounded-lg border border-amber-200 bg-white px-2 py-1 text-[11px] text-ink-700 outline-none placeholder:text-ink-300 focus:border-amber-400 disabled:opacity-50"
          />
          <input
            value={note}
            onChange={(event) => setNote(event.target.value)}
            maxLength={500}
            disabled={busy}
            placeholder="审批意见（可选，会留档到步骤与审计事件）"
            className="mt-1.5 w-full rounded-lg border border-amber-200 bg-white px-2 py-1 text-[11px] text-ink-700 outline-none placeholder:text-ink-300 focus:border-amber-400 disabled:opacity-50"
          />
          <div className="mt-2 flex flex-wrap gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => onAction("approve", note.trim(), approver.trim())}
              className="rounded-lg bg-accent-500 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-accent-600 disabled:opacity-50"
            >
              批准并继续
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onAction("reject", note.trim(), approver.trim())}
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

      {(task.status === "completed" || task.status === "cancelled") && (
        <div className="mt-2 flex items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => onAction("rerun")}
            className="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-ink-600 hover:bg-slate-50 disabled:opacity-50"
          >
            再次运行
          </button>
        </div>
      )}

      {task.error && (
        <p className="mt-2 text-[11px] leading-relaxed text-red-600">{task.error}</p>
      )}
    </div>
  );
}
