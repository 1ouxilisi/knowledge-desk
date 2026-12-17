import type { Message, TaskAction } from "../lib/types";
import AgentTrail from "./AgentTrail";
import TaskTrail from "./TaskTrail";
import TeamTrail from "./TeamTrail";
import SourceList from "./SourceList";
import StageTrail from "./StageTrail";

type Props = {
  message: Message;
  onTaskAction?: (messageId: string, taskId: string, action: TaskAction, comment?: string, approver?: string) => void;
  onVerifyTaskAudit?: (messageId: string, taskId: string) => Promise<void>;
  onOpenTask?: (taskId: string) => void;
};

export default function MessageBubble({ message, onTaskAction, onVerifyTaskAudit, onOpenTask }: Props) {
  if (message.role === "user") {
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-md bg-ink-900 px-4 py-2.5 text-[13px] leading-relaxed text-white">
          {message.content}
        </div>
      </div>
    );
  }

  return (
    <div className="flex justify-start">
      <div className="w-full max-w-[92%] rounded-2xl rounded-bl-md border border-slate-200/80 bg-white px-4 py-3 shadow-[0_1px_2px_rgba(15,17,21,0.04)]">
        {message.task ? (
          <TaskTrail
            task={message.task}
            busy={message.taskBusy}
            onAction={(action, comment, approver) =>
              onTaskAction?.(message.id, message.task!.task_id, action, comment, approver)
            }
            onOpenTask={onOpenTask}
            onVerifyAudit={
              onVerifyTaskAudit && message.task
                ? () => onVerifyTaskAudit(message.id, message.task!.task_id)
                : undefined
            }
          />
        ) : message.team ? (
          <TeamTrail
            roles={message.roles}
            guard={message.guard}
            verifier={message.verifier}
            refused={message.refused}
            running={Boolean(message.streaming)}
          />
        ) : message.agent ? (
          <AgentTrail
            steps={message.steps}
            tools={message.tools}
            planner={message.planner}
            running={Boolean(message.streaming)}
          />
        ) : (
          <StageTrail stage={message.stage} done={!message.streaming} />
        )}

        {message.error ? (
          <p className="text-[13px] leading-relaxed text-red-600">{message.error}</p>
        ) : message.content || !message.task ? (
          <div className="whitespace-pre-wrap text-[13px] leading-relaxed text-ink-700">
            {message.content}
            {message.streaming && (
              <span className="ml-0.5 inline-block h-[1em] w-[2px] animate-caret bg-accent-500 align-[-2px]" />
            )}
          </div>
        ) : null}

        {typeof message.retrieved === "number" && (
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-ink-300">
            <span>召回 {message.retrieved} 段</span>
            {typeof message.elapsed === "number" && (
              <span>耗时 {(message.elapsed / 1000).toFixed(2)}s</span>
            )}
            {message.mode && <span>模式 {message.mode}</span>}
          </div>
        )}

        {/* A refusal has no citations: listing sources under "没有找到相关内容"
            reads as a contradiction. Team sets refused from the API; the two
            streaming paths are recognised by their fixed refusal sentence. */}
        {message.sources &&
          message.sources.length > 0 &&
          !message.refused &&
          !message.content.startsWith("知识库里没有找到") && (
            <SourceList items={message.sources} method={message.method} />
          )}
      </div>
    </div>
  );
}
