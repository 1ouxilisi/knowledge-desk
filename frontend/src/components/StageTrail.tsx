import type { Stage } from "../lib/types";

const STEPS: { key: Stage; label: string }[] = [
  { key: "retrieve", label: "检索" },
  { key: "rerank", label: "重排" },
  { key: "generate", label: "生成" },
];

const ORDER: Record<Stage, number> = { retrieve: 0, rerank: 1, generate: 2 };

type Props = {
  stage?: Stage | null;
  done?: boolean;
};

export default function StageTrail({ stage, done = false }: Props) {
  if (!stage && !done) return null;
  const activeIndex = stage ? ORDER[stage] : STEPS.length;

  return (
    <div className="mb-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px]">
      {STEPS.map((step, index) => {
        const complete = done || index < activeIndex;
        const current = !done && index === activeIndex;
        return (
          <div key={step.key} className="flex items-center gap-2">
            <span
              className={[
                "flex h-4 w-4 items-center justify-center rounded-full border text-[9px] font-semibold transition-colors",
                complete
                  ? "border-accent-500 bg-accent-500 text-white"
                  : current
                  ? "border-accent-500 bg-accent-50 text-accent-600 animate-pulse"
                  : "border-slate-300 bg-white text-slate-400",
              ].join(" ")}
            >
              {complete ? "✓" : index + 1}
            </span>
            <span
              className={[
                "tracking-wide",
                complete || current ? "text-ink-700" : "text-ink-300",
              ].join(" ")}
            >
              {step.label}
            </span>
            {index < STEPS.length - 1 && (
              <span className="h-px w-4 bg-slate-300" aria-hidden />
            )}
          </div>
        );
      })}
    </div>
  );
}
