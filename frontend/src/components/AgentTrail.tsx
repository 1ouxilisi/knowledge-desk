import type { PlanStep, ToolTrace } from "../lib/types";

type Props = {
  steps?: PlanStep[];
  tools?: ToolTrace[];
  planner?: string;
  running?: boolean;
};

/**
 * The agent's visible scratchpad: which plan it picked, which tools it ran,
 * what each returned, and how long it took. Hidden entirely in fast mode.
 */
export default function AgentTrail({ steps, tools, planner, running }: Props) {
  if (!steps || steps.length === 0) return null;

  const byIndex = new Map<number, ToolTrace>();
  (tools ?? []).forEach((trace) => byIndex.set(trace.index, trace));

  return (
    <div className="mb-2.5 rounded-xl border border-slate-200/80 bg-slate-50/60 px-3 py-2">
      <div className="flex items-center gap-2 text-[10px] text-ink-400">
        <span className="font-medium tracking-wide text-ink-600">执行计划</span>
        <span className="rounded bg-white px-1.5 py-px font-mono text-[9px] text-ink-400 ring-1 ring-slate-200">
          {planner === "llm" ? "模型规划" : "规则规划"}
        </span>
        <span>{steps.length} 步</span>
        {running && (
          <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent-500" />
        )}
      </div>

      <div className="mt-1.5 flex flex-col gap-1">
        {steps.map((step, index) => {
          const trace = byIndex.get(index + 1);
          const done = Boolean(trace);
          const failed = trace ? !trace.ok : false;
          return (
            <div key={`${step.tool}-${index}`} className="flex items-start gap-2">
              <span
                className={[
                  "mt-px flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full border text-[8px] font-semibold",
                  failed
                    ? "border-red-400 bg-red-50 text-red-500"
                    : done
                    ? "border-accent-500 bg-accent-500 text-white"
                    : "border-slate-300 bg-white text-slate-400",
                ].join(" ")}
              >
                {failed ? "!" : done ? "✓" : index + 1}
              </span>

              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-baseline gap-x-2">
                  <span className="font-mono text-[11px] text-ink-800">{step.tool}</span>
                  {trace && (
                    <span
                      className={[
                        "truncate text-[10px]",
                        failed ? "text-red-500" : "text-ink-400",
                      ].join(" ")}
                    >
                      {trace.summary}
                    </span>
                  )}
                  {trace && (
                    <span className="ml-auto shrink-0 font-mono text-[9px] text-ink-300">
                      {trace.elapsed_ms}ms
                    </span>
                  )}
                </div>
                {step.why && (
                  <p className="mt-0.5 truncate text-[10px] text-ink-300">{step.why}</p>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
